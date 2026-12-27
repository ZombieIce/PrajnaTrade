"""On-demand loopback presentation; reuse the sole owner-local collection interface."""

import json
import re
import secrets
from argparse import Namespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

from prajna_core.factor import etf_multi_collection, etf_multi_study
from prajna_core.factor.storage import checked_file

_VIEW_KEYS = ("factor", "parameters", "selection", "coverage", "horizons", "version_id", "frozen_id", "receipt_id")
_VIEW_OPTIONAL = ("evaluation_mode", "factor_namespace", "factor_formula", "factor_display_name",
                  "factor_version", "history", "signal_rule", "event_policy", "score_window")
_TOKEN = "__PRAJNA_COLLECTION_TOKEN__"



def render_reports(reports, comparisons=()):
    """A single view of immutable owner-local receipts, no data projection."""
    if not reports or len({r["receipt_id"] for r in reports}) != len(reports):
        raise ValueError("Expected distinct saved ETF receipts")
    first = reports[0]
    if any(r["data_kind"] != first["data_kind"]
           or r["frozen_id"] != first["frozen_id"] or r["version_id"] != first["version_id"] for r in reports):
        raise ValueError("A factor board must share the same frozen source; each report keeps its own selected basket")
    data = [{key: r[key] for key in (*_VIEW_KEYS, *_VIEW_OPTIONAL) if key in r} for r in reports]
    html = Path(__file__).with_name("etf_multi_board.html").read_text(encoding="utf-8")
    if first["data_kind"] == "synthetic":
        html = html.replace("真实原始收盘价", "合成测试样例（非真实行情）")
    if html.count("DATA_PLACEHOLDER") != 1 or html.count(_TOKEN) != 1:
        raise ValueError("ETF board template is damaged")
    serialized = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", chr(92) + "u003c")
    compared = json.dumps([{"reports": c["reports"], "results": c["results"]}
                           for c in comparisons], ensure_ascii=False, allow_nan=False).replace("<", chr(92) + "u003c")
    return html.replace("DATA_PLACEHOLDER", serialized).replace("COMPARISON_PLACEHOLDER", compared)


def render(roots, receipts):
    return render_reports([etf_multi_study.read(roots, Namespace(receipt=key)) for key in receipts],
                          etf_multi_study.list_comparisons(roots, receipts))


def checked_page(roots, path, receipts):
    """Open only an explicitly selected locally generated page and matching immutable reports."""
    if not receipts or len(set(receipts)) != len(receipts):
        raise ValueError("Expected distinct saved ETF receipts")
    reports = [etf_multi_study.read(roots, Namespace(receipt=key)) for key in receipts]
    html = checked_file(Path(path)).read_text(encoding="utf-8")
    if len(html) > 16_000_000 or html.count(_TOKEN) != 1:
        raise ValueError("Expected one local ETF collection token placeholder")
    match = re.search(r'<script id="report" type="application/json">(.*?)</script>', html, re.DOTALL)
    expected = [{key: report[key] for key in (*_VIEW_KEYS, *_VIEW_OPTIONAL) if key in report} for report in reports]
    if not match or json.loads(match[1]) != expected:
        raise ValueError("Page does not match the selected owner-local reports")
    return html


def local_server(roots, page, receipts, *, port=0):
    """Bind only loopback, expose only the selected receipt IDs, and require a CSRF token."""
    if port and not 1024 <= port <= 65535:
        raise ValueError("Expected an unprivileged local port")
    token = secrets.token_urlsafe(32)
    response_page = page.replace(_TOKEN, token).encode()
    lock = Lock()
    allowed = set(receipts)

    def state():
        result = etf_multi_collection.operate(roots, Namespace(collection_action="list"))
        return {"status": "ok", "entries": [entry for entry in result["entries"]
                                           if entry["receipt"]["receipt_id"] in allowed]}

    class Board(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, body, content_type):
            self.send_response(200)
            self.send_header("Content-Type", content_type+"; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def reply_state(self):
            try:
                with lock:
                    data = state()
            except (OSError, ValueError, KeyError):
                return self.send_error(409)
            self.reply(json.dumps(data, ensure_ascii=False).encode(), "application/json")

        def do_GET(self):
            if self.headers.get("Host") != address:
                return self.send_error(404)
            if self.path == "/":
                return self.reply(response_page, "text/html")
            if self.path == "/collection" and self.headers.get("X-Board") == token:
                return self.reply_state()
            return self.send_error(404)

        def do_POST(self):
            if (self.path != "/collection" or self.headers.get("Host") != address
                    or self.headers.get("Origin") != "http://"+address or self.headers.get("X-Board") != token):
                return self.send_error(403)
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 8192 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Invalid collection request")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict) or body.get("receipt") not in allowed:
                    raise ValueError("Unknown report")
                action = body.get("action")
                required = {"action", "receipt"} | ({"horizon"} if action == "save" else
                           {"evaluation", "reason"} if action == "rate" else set())
                if action not in {"save", "remove", "rate"} or set(body) != required:
                    raise ValueError("Unknown collection action")
                if action == "save" and type(body["horizon"]) is not int:
                    raise ValueError("Invalid horizon")
                if action == "rate" and (not isinstance(body["evaluation"], str)
                                         or not isinstance(body["reason"], str)):
                    raise ValueError("Invalid manual evaluation")
                with lock:
                    etf_multi_collection.operate(roots, Namespace(collection_action=action,
                        receipt=body["receipt"], horizon=body.get("horizon"),
                        evaluation=body.get("evaluation"), reason=body.get("reason")))
                    result = state()
                self.reply(json.dumps(result, ensure_ascii=False).encode(), "application/json")
            except (ValueError, TypeError, KeyError, OSError):
                return self.send_error(400)

    server = ThreadingHTTPServer(("127.0.0.1", port), Board)
    address = f"127.0.0.1:{server.server_port}"
    return server, address


def serve(roots, args):
    receipts = args.receipts
    if not receipts:
        reports = etf_multi_study.list_reports(roots)
        if not reports:
            raise ValueError("No saved ETF research reports")
        groups = {(r["data_kind"], r["version_id"], r["frozen_id"]) for r in reports}
        if len(groups) != 1:
            raise ValueError("Multiple frozen datasets: select saved reports from one dataset")
        receipts = [r["receipt_id"] for r in reports]
    page = render(roots, receipts)
    server, address = local_server(roots, page, receipts, port=args.port)
    with server:
        print(f"本机因子看板 http://{address}/ · Ctrl+C 关闭", flush=True)
        if args.open_browser:
            import webbrowser
            webbrowser.open("http://"+address+"/")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return {"status": "closed"}
