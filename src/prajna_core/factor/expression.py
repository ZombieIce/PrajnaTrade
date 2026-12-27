"""Closed expression grammar for resolved declarations. Never eval submitted source."""

import ast

from prajna_core.contracts.schema import canonical_json, digest, number
from prajna_core.data.field_catalog import FIELDS
from prajna_core.factor.definitions import BUILTINS, instance
from prajna_core.factor.operators import CALL_ARITY, ROLLING, apply_row, infer
from prajna_core.factor.pair import PAIR_OPERATOR, pair_preview
from prajna_core.factor.registry import checked_upstream
from prajna_core.factor.sample import expression_column, expression_status
from prajna_core.factor.shapes import CROSS_SECTION

_BINARY = {ast.Div: "div", ast.Sub: "sub", ast.Add: "add", ast.Mult: "mul"}
_COMPARISONS = {ast.Gt: "gt", ast.GtE: "ge", ast.Eq: "eq", ast.NotEq: "ne", ast.Lt: "lt", ast.LtE: "le"}
_UNARY = {ast.Not: "not", ast.UAdd: "pos", ast.USub: "neg"}


def preview_coverage():
    """Inventory of synthetic previews, not empirical coverage or a data grant."""
    families = {}
    for name, definition in sorted(BUILTINS.items()):
        families.setdefault(definition["family"], []).append(name)
    asset = {*_BINARY.values(), *_COMPARISONS.values(), *_UNARY.values(),
             "and", "or", "lag", *ROLLING, *CALL_ARITY}
    operators = {"asset": sorted(asset), "cross_section": sorted(CROSS_SECTION), "pair": [PAIR_OPERATOR]}
    return {"scope": "synthetic", "data_kind": "synthetic", "status": "inventory",
            "families": families, "operators": operators, "operator_count": len(set().union(*operators.values()))}


class _Plan:
    def __init__(self, resolution, nodes, indices, references):
        self.definition = resolution["definition"]
        self.parameters = resolution["parameters"]
        self.nodes = nodes
        self.indices = indices
        self.references = references
        self.used = set()
        self.has_field = False

    def build(self, expr):
        if isinstance(expr, ast.Name) and expr.id in self.references:
            self.used.add(expr.id)
            return self.references[expr.id]
        node = self.translate(expr)
        # Match calculation identity, not Python equality (1 == 1.0).
        key = canonical_json(node)
        if key not in self.indices:
            if len(self.nodes) >= 512:
                raise ValueError("Composite expression node limit exceeded")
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
        if isinstance(expr, ast.Name) and expr.id in self.definition["inputs"]:
            self.has_field = True
            return {"op": "field", "name": expr.id, "history": 1, **self.definition["inputs"][expr.id]}
        if isinstance(expr, ast.Name) and expr.id in self.parameters:
            kind = self.definition["parameters"][expr.id]["type"]
            return {"op": "parameter", "value": self.parameters[expr.id], "name": expr.id,
                    "history": 1, "type": kind, "unit": None}
        if isinstance(expr, ast.Constant) and type(expr.value) in (bool, int, float):
            kind = {int: "integer", bool: "boolean", float: "number"}[type(expr.value)]
            if kind != "boolean":
                number(expr.value, "literal")
            return {"op": "literal", "value": expr.value, "history": 1, "type": kind, "unit": None}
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
                elif (isinstance(size, ast.Name) and size.id in self.parameters
                      and self.definition["parameters"][size.id]["type"] == "integer"):
                    window = self.parameters.get(size.id)
                else:
                    raise ValueError("Window must be a positive integer literal or parameter")
                if type(window) is not int or window < 1:
                    raise ValueError("Expected positive window")
                return self.operation(op, [operand], window)
            if CALL_ARITY.get(op) == len(expr.args):
                return self.operation(op, expr.args)
        raise ValueError("Illegal expression or reference")


def _parse(definition):
    if (definition["kind"] != "expression" or definition["output"]["shape"] != "Asset"
            or definition["price_basis"] != "raw" or definition["timing"] != "close"
            or definition["quality"] != "missing_with_reason"
            or definition["dependencies"]["compute"] != {"expression": "1"}):
        raise ValueError("Expected raw close Asset expression v1 with missing_with_reason")
    if (definition["parameters"].keys() | definition["dependencies"]["upstream"].keys()) & FIELDS.keys():
        raise ValueError("Parameters and upstream symbols may not shadow field names")
    for name in definition["inputs"]:
        if "decision" not in FIELDS[name].uses:
            raise ValueError(f"Field unavailable at decision: {name}")
    source = definition["formula"]
    if not source.isascii() or "#" in source or len(source) > 2048:
        raise ValueError("Expected at most 2048 ASCII characters without comments")
    tree = ast.parse(source.strip(), mode="eval")
    if sum(1 for _ in ast.walk(tree)) > 192:
        raise ValueError("Expression complexity limit exceeded")
    return tree.body


def _evaluate(plan, sample, status):
    columns = []
    size = len(sample["sessions"])
    work = sum(max(0, size + 1 - n["history"]) * n["window"]
               for n in plan["nodes"] if n["op"] in ROLLING)
    if work > 5_000_000:
        raise ValueError("Synthetic rolling preview budget exceeded; use a smaller sample")
    for node in plan["nodes"]:
        op = node["op"]
        if op == "field":
            name = node["name"]
            column = expression_column(name, sample["fields"][name], status)
        elif op in ("literal", "parameter"):
            column = [(node["value"], None)] * size
        else:
            inputs = [columns[i] for i in node["args"]]
            column = [apply_row(node, inputs, i) for i in range(size)]
        columns.append(column)
    return [{"session": day, "value": value, "reason": reason}
            for day, (value, reason) in zip(sample["sessions"], columns[plan["root"]], strict=True)]


def evaluate_projected_asset(resolution, sessions, fields, status, *, upstream=None):
    """Use the same causal evaluator on exactly the authorized native input columns."""
    plan = expression_preview(resolution, upstream=upstream)["plan"]
    if fields.keys() != plan.get("inputs", resolution["definition"]["inputs"]).keys():
        raise ValueError("Expected exact projected expression inputs")
    return _evaluate(plan, {"sessions": sessions, "fields": fields}, status)


def evaluate_projected_closes(resolution, sessions, closes, status):
    return evaluate_projected_asset(resolution, sessions, {"etf_close": closes}, status)


def _compile(resolution, nodes, indices, roots, inputs):
    definition = resolution["definition"]
    for field, spec in definition["inputs"].items():
        if inputs.setdefault(field, spec) != spec:
            raise ValueError(f"Conflicting input types for {field}")
    references = {name: roots[resolution["strategy_id"], name, pin]
                  for name, pin in definition["dependencies"]["upstream"].items()}
    builder = _Plan(resolution, nodes, indices, references)
    root = builder.build(_parse(definition))
    if builder.used != references.keys():
        raise ValueError("Unused upstream binding")
    if not (builder.has_field or builder.used):
        raise ValueError("Expression must reference an input field")
    computed, output = nodes[root], builder.definition["output"]
    widening = computed["type"] == "integer" and output["type"] == "number"
    if (computed["type"] != output["type"] and not widening) or computed["unit"] != output["unit"]:
        raise ValueError("Expression type or unit does not match the declared output")
    history = builder.definition["history"]
    if history != "infer" and history < computed["history"]:
        raise ValueError("Declared history shorter than inferred window")
    return root


def expression_preview(resolution, sample=None, *, upstream=None):
    """Consume a trusted registry resolution, never an externally supplied execution plan."""
    definition = resolution["definition"]
    bound = instance(definition, resolution["parameters"])
    if (digest(definition) != resolution["version"] or bound["calculation_id"] != resolution["calculation_id"]
            or bound["parameters"] != resolution["parameters"]):
        raise ValueError("Factor expression identity mismatch")
    graph = {}
    if upstream or definition["dependencies"]["upstream"]:
        graph = checked_upstream(resolution, upstream)
    if definition["output"]["shape"] == "Pair":
        return pair_preview(resolution, sample)
    nodes, indices, roots, inputs = [], {}, {}, {}
    for key, child in graph.items():
        roots[key] = _compile(child, nodes, indices, roots, inputs)
    root = _compile(resolution, nodes, indices, roots, inputs)
    plan = {"nodes": nodes, "root": root, "history": nodes[root]["history"]}
    if graph:
        plan["inputs"] = inputs
        plan["upstream"] = [{"owner": key[0], "symbol": key[1], "version": key[2], "root": roots[key],
                             "calculation_id": child["calculation_id"]} for key, child in graph.items()]
    result = {"resolution": resolution, "scope": "synthetic", "data_kind": "synthetic",
              "plan": plan, "status": "planned"}
    if sample is not None:
        status = expression_status({"inputs": inputs}, sample)
        result.update(status="preview", rows=_evaluate(plan, sample, status))
    return result
