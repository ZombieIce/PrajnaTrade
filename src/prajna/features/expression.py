"""Evaluate raw, already-authorized, daily columns without a registry or data access."""

import ast

from prajna.contracts.schema import canonical_json, number, session
from prajna.market.pit import available_by, observed_signal_clock, observed_signal_cutoff

from .operators import CALL_ARITY, ROLLING, apply_row, infer

_UNITS = {
    **{k: "CNY/share" for k in ("open", "high", "low", "close", "previous_close")},
    **{"etf_"+k: "CNY/unit" for k in ("open", "high", "low", "close", "previous_close")},
    "volume": "shares", "etf_volume": "units", "amount": "CNY", "etf_amount": "CNY", "turnover": "ratio",
    "suspended": "flag", "st": "flag", "delisting_period": "flag",
}
_BINARY = {ast.Div: "div", ast.Sub: "sub", ast.Add: "add", ast.Mult: "mul"}
_COMPARISONS = {ast.Gt: "gt", ast.GtE: "ge", ast.Eq: "eq", ast.NotEq: "ne", ast.Lt: "lt", ast.LtE: "le"}
_UNARY = {ast.Not: "not", ast.UAdd: "pos", ast.USub: "neg"}


def _kind(value):
    if type(value) is not bool:
        number(value, "numeric expression input")
    return {int: "integer", bool: "boolean", float: "number"}[type(value)]


class _Plan:
    def __init__(self, formula, parameters):
        if not isinstance(formula, str) or not formula.isascii() or "#" in formula or len(formula) > 2048:
            raise ValueError("Expected at most 2048 ASCII characters without comments")
        try:
            tree = ast.parse(formula.strip(), mode="eval")
        except SyntaxError:
            raise ValueError("Invalid expression") from None
        if sum(1 for _ in ast.walk(tree)) > 192:
            raise ValueError("Expression complexity limit exceeded")
        self.parameters = {} if parameters is None else parameters
        if not isinstance(self.parameters, dict) or self.parameters.keys() & _UNITS.keys():
            raise ValueError("Parameters cannot shadow fields")
        if self.parameters.keys() - {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}:
            raise ValueError("Unexpected expression parameters")
        self.nodes, self.indices, self.fields = [], {}, set()
        self.root = self.build(tree.body)
        if not self.fields:
            raise ValueError("Expression must reference a market field")

    def build(self, expr):
        node = self.translate(expr)
        # Match calculation identity, not Python equality (1 == 1.0).
        key = canonical_json(node)
        if key not in self.indices:
            self.indices[key] = len(self.nodes)
            self.nodes.append(node)
        return self.indices[key]

    def operation(self, op, operands, window=None):
        args = [self.build(child) for child in operands]
        history = max(self.nodes[i]["history"] for i in args)
        kind, unit = infer(op, [self.nodes[i] for i in args])
        node = {"op": op, "args": args, "history": history, "type": kind, "unit": unit}
        if window is not None:
            node["window"] = window
            node["history"] += window if op == "lag" else window - 1
        return node

    def translate(self, expr):
        if isinstance(expr, ast.Name) and expr.id in _UNITS:
            self.fields.add(expr.id)
            unit = _UNITS[expr.id]
            return dict(op="field", name=expr.id, history=1, type="boolean" if unit == "flag" else "number", unit=unit)
        if isinstance(expr, ast.Name) and expr.id in self.parameters:
            value = self.parameters[expr.id]
            return dict(op="literal", value=value, history=1, type=_kind(value), unit=None)
        if isinstance(expr, ast.Constant) and type(expr.value) in (bool, int, float):
            return dict(op="literal", value=expr.value, history=1, type=_kind(expr.value), unit=None)
        if isinstance(expr, ast.BinOp) and type(expr.op) in _BINARY:
            return self.operation(_BINARY[type(expr.op)], [expr.left, expr.right])
        if isinstance(expr, ast.Compare) and len(expr.ops) == 1 and type(expr.ops[0]) in _COMPARISONS:
            return self.operation(_COMPARISONS[type(expr.ops[0])], [expr.left, *expr.comparators])
        if isinstance(expr, ast.UnaryOp) and type(expr.op) in _UNARY:
            return self.operation(_UNARY[type(expr.op)], [expr.operand])
        if isinstance(expr, ast.BoolOp):
            return self.operation("and" if isinstance(expr.op, ast.And) else "or", expr.values)
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and not expr.keywords:
            op = expr.func.id
            if (op == "lag" or op in ROLLING) and len(expr.args) == 2:
                operand, size = expr.args
                if isinstance(size, ast.Constant):
                    window = size.value
                elif isinstance(size, ast.Name) and size.id in self.parameters:
                    window = self.parameters.get(size.id)
                else:
                    raise ValueError("Window must be a positive integer literal or parameter")
                if type(window) is not int or window < 1:
                    raise ValueError("Expected positive window")
                return self.operation(op, [operand], window)
            if CALL_ARITY.get(op) == len(expr.args):
                return self.operation(op, expr.args)
        raise ValueError("Illegal expression or reference")


def required_history(formula, parameters=None):
    """Minimum number of sessions including the signal session."""
    plan = _Plan(formula, parameters)
    return plan.nodes[plan.root]["history"]


def _column(name, values, status, visibility, cutoffs):
    result = []
    for value, state, stamp, cutoff in zip(values, status, visibility, cutoffs, strict=True):
        if not available_by(stamp, cutoff):
            result.append((None, "no_visible_observation"))
        elif state != "observed" and _UNITS[name] != "flag" and not name.endswith("previous_close"):
            result.append((None, state))
        elif value is None:
            result.append((None, "missing_input:" + name))
        elif _UNITS[name] == "flag":
            if type(value) is not bool:
                raise ValueError("Expected a boolean flag")
            result.append((value, None))
        else:
            number(value, name)
            result.append((value, None))
    return result


def evaluate(formula, sessions, fields, *, available_at, parameters=None, quote_status=None, schedule=None):
    """Project one exact-session observation per field and date. Never backfill delayed quotes."""
    return _evaluate(_Plan(formula, parameters), sessions, fields, available_at=available_at,
                     quote_status=quote_status, schedule=schedule)


def _evaluate(plan, sessions, fields, *, available_at, quote_status=None, schedule=None):
    if fields.keys() != plan.fields or available_at.keys() != plan.fields:
        raise ValueError("Expected exactly the formula inputs and their visibility times")
    inputs = _project(sessions, fields, available_at, quote_status, schedule)
    return _calculate(plan, sessions, inputs)


def _project(sessions, fields, available_at, quote_status=None, schedule=None):
    size = len(sessions)
    if not 1 <= size <= 4096 or list(sessions) != sorted(set(sessions)):
        raise ValueError("Expected 1..4096 strictly ordered sessions")
    clock = observed_signal_clock(schedule)
    cutoffs = [observed_signal_cutoff(session(day, "session"), clock) for day in sessions]
    status = ["observed"] * size if quote_status is None else list(quote_status)
    if len(status) != size or any(s not in ("observed", "missing", "stale", "suspended") for s in status):
        raise ValueError("Expected one valid quote status per session")
    if "suspended" in fields:
        flags = _column("suspended", fields["suspended"], status, available_at["suspended"], cutoffs)
        for i, (halt, reason) in enumerate(flags):
            if reason:
                status[i] = "missing"
            elif quote_status is None and halt:
                status[i] = "suspended"
            elif (halt and status[i] == "observed") or (not halt and status[i] == "suspended"):
                raise ValueError("Contradictory suspension status")
    return {name: flags if name == "suspended" else _column(name, values, status, available_at[name], cutoffs)
            for name, values in fields.items()}


def _calculate(plan, sessions, projected):
    size = len(sessions)
    work = sum(max(0, size + 1 - n["history"]) * n["window"] for n in plan.nodes if n["op"] in ROLLING)
    if work > 5_000_000:
        raise ValueError("Rolling calculation budget exceeded")
    columns = []
    for node in plan.nodes:
        if node["op"] == "field":
            column = projected[node["name"]]
        elif node["op"] == "literal":
            column = [(node["value"], None)] * size
        else:
            inputs = [columns[i] for i in node["args"]]
            column = [apply_row(node, inputs, i) for i in range(size)]
        columns.append(column)
    return [{"session": day, "value": value, "reason": reason}
            for day, (value, reason) in zip(sessions, columns[plan.root], strict=True)]


def evaluate_context(context, symbol, formula, parameters=None):
    """Evaluate raw ETF closes in an injected decision. Never substitute valuation marks."""
    if symbol not in context.shares:
        raise ValueError("Symbol outside the current pool")
    history = context.warmup_windows.get("bars", ())
    today = context.calendar_cursors["observed_inputs"]["same_session_bars"]
    days, panel = _close_panel(history, today, context.signal_date, symbol)
    return evaluate(formula, days, **panel, parameters=parameters)


def _close_panel(history, today, day, symbol):
    rows = []
    days = []
    for group in history:
        matches = [row for row in group["rows"] if row["symbol"] == symbol]
        if len(matches) > 1:
            raise ValueError("Duplicate ETF bar")
        days.append(group["session"])
        rows.append(matches[0] if matches else {})
    days.append(day)
    rows.append(today.get(symbol, {}))
    return days, dict(fields={"etf_close": [r.get("close") for r in rows]},
                      available_at={"etf_close": [r.get("available_at") for r in rows]})
