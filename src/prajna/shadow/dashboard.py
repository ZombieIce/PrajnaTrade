"""Loopback-only read model of settled named Shadow accounts."""

import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from prajna.app import _identity_code, execute

from .update import check_pair, run_each


def snapshot(root, names, *, paired=False, quote=None, workspace=None, etf_workspace=None, estimates=True):
    names = tuple(names)
    if not names or len(set(names)) != len(names) or (paired and len(names) % 2):
        raise ValueError("Expected distinct accounts")
    source = workspace or etf_workspace
    if source and (quote or (workspace and etf_workspace)):
        raise ValueError("Expected independent named Shadow windows")
    options = dict(workspace=workspace, etf_workspace=etf_workspace)
    references = dict(zip(names[::2], names[1::2], strict=True)) if paired else {}
    observed = {}
    as_of = datetime.now(UTC)

    def read(name):
        pair = (name, references[name]) if paired else None
        if pair:
            check_pair(root, *pair, **options)
        reports = [execute(root, account, mode="shadow", show=True, pair=pair if source else None, **options)
                   for account in (pair or (name,))]
        report, other = reports[0], reports[-1]
        curve, trades, fills = [], [], []
        for row, reference in zip(report["rows"], other["rows"], strict=False):
            if (row["day"], row["phase"]) != (reference["day"], reference["phase"]):
                raise ValueError("Unaligned Shadow accounts")
            state = row["state"]
            if row["phase"] == "open":
                fills = state["fills"]
                continue
            trades.extend(dict(date=row["day"], **fill) for fill in fills)
            compared = reference["state" if paired else "benchmark"]
            curve.append(dict(date=row["day"], tracking=float(state["nav"]), backtest=float(compared["nav"]),
                              cash=state["cash"], positions=state["positions"], pending=state["pending"],
                              missed=state.get("no_decision", False)))
        item = dict(name=report["name"], strategy=report["strategy"], initial=float(report["account"]["cash"]),
                    curve=curve, trades=trades, waiting=not curve or report["phases"] != other["phases"]
                    or report["phases"] % 2 != 0)
        if paired:
            item["comparison"] = references[name]
        if estimates and (quote or source):
            item["data_kind"] = report.get("data_kind")
        if estimates and (quote or source) and report["rows"] and report["rows"][-1]["phase"] == "open":
            latest = report["rows"][-1]
            item["estimate_day"] = latest["day"]
            book = latest["state"]
            if source:
                from .feed import marks

                try:
                    codes = [_identity_code(s) for s in book["positions"]]
                    latest_marks = marks(source, report["name"], bool(etf_workspace), codes, latest["day"], as_of, observed)
                except (KeyError, OSError, ValueError, RuntimeError, TypeError):
                    return item
            estimate = Decimal(book["cash"]) + sum(Decimal(c["amount"]) for c in book["receivables"])
            marks_used = []
            for symbol, quantity in book["positions"].items():
                code = _identity_code(symbol)
                if not source and code not in observed:
                    try:
                        observed[code] = quote(code)
                    except (KeyError, OSError, ValueError, RuntimeError):
                        observed[code] = None
                mark = latest_marks[code] if source else observed[code]
                if not mark or mark[0].date().isoformat() != latest["day"]:
                    break
                marks_used.append(mark[0])
                estimate += Decimal(mark[1]) * quantity / 10000
            else:
                item["estimate"] = str(estimate)
                item["oldest_mark"] = min(marks_used).isoformat() if marks_used else None
        return item

    results = run_each(references if paired else names, read, False)
    unavailable = [n for n, r in results.items() if r.get("status") == "unavailable"]
    rows = [r for n, r in results.items() if n not in unavailable]
    return dict(rows=rows, unavailable=unavailable, comparison=names[1] if paired and len(names) == 2
                else "同期回测" if paired else "基准", paired=paired)


def valuation(root, names, *, paired=False, workspace=None, etf_workspace=None):
    """Explicit observation of already approved local marks, never a settlement."""
    if (workspace is None) == (etf_workspace is None):
        raise ValueError("Expected one named Shadow workspace")
    names = tuple(names)
    view = snapshot(root, names, paired=paired, workspace=workspace, etf_workspace=etf_workspace)
    rows = {item["name"]: item for item in view["rows"]}
    results = []
    for name in (names[::2] if paired else names):
        if name not in rows:
            results.append(dict(name=name, status="unavailable"))
            continue
        item = rows[name]
        status = ("estimated" if "estimate" in item else
                  "awaiting_approved_marks" if "estimate_day" in item else "not_open")
        results.append(dict(name=name, status=status, data_kind=item["data_kind"],
                            day=item.get("estimate_day"), amount=item.get("estimate"),
                            oldest_mark=item.get("oldest_mark")))
    return dict(operation="local_minute_estimate", settlement=False, rows=results)


def render(model):
    directory = Path(__file__).with_name("board")
    html = (directory / "index.html").read_text(encoding="utf-8")
    for key, file in (("STYLE", "board.css"), ("MODEL_JS", "model.js"), ("BOARD_JS", "board.js")):
        html = html.replace(f"__{key}__", (directory / file).read_text(encoding="utf-8"))
    return html.replace("__MODEL__", json.dumps(model, ensure_ascii=False, allow_nan=False).replace("<", r"\u003c"))


def open_board(root, names, *, paired=False, port=0, open_browser=False, workspace=None, etf_workspace=None):
    """Every refresh rechecks authority. No mutating requests, external assets or quote fetches."""
    names = tuple(names)

    class Board(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path != "/" or self.headers.get("Host") != address:
                return self.send_error(404)
            try:
                body = render(snapshot(root, names, paired=paired, workspace=workspace,
                                       etf_workspace=etf_workspace, estimates=False)).encode()
            except (OSError, ValueError, sqlite3.Error):
                return self.send_error(403)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", port), Board) as server:
        address = f"127.0.0.1:{server.server_port}"
        print(f"本机跟踪看板 http://{address}/  ·  Ctrl+C 关闭", flush=True)
        if open_browser:
            import webbrowser
            webbrowser.open("http://" + address + "/")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
