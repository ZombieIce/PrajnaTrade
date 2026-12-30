"""On-demand loopback presentation; reuse the sole owner-local collection interface."""

import json
import re
import secrets
from argparse import Namespace
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

from prajna_core.contracts.schema import digest
from prajna_core.factor import etf_multi_collection, etf_multi_study
from prajna_core.factor.storage import checked_file

_VIEW_KEYS = ("factor", "parameters", "selection", "coverage", "horizons", "version_id", "frozen_id", "receipt_id")
_VIEW_OPTIONAL = ("in_sample", "evaluation_mode", "factor_namespace", "factor_formula", "factor_display_name",
                  "factor_version", "history", "signal_rule", "event_policy", "score_window",
                  "name", "build_id", "dev_snapshot_id")
_TOKEN = "__PRAJNA_COLLECTION_TOKEN__"



def _source_identity(report):
    # A freeze identifies calendar/version, not necessarily the named Build.
    identity = {key: report.get(key) for key in ("data_kind", "version_id", "frozen_id",
                                                "build_id", "dev_snapshot_id")}
    if report.get("in_sample"):
        identity["in_sample"] = True
    return identity


def render_reports(reports, comparisons=()):
    """A single view of immutable owner-local receipts, no data projection."""
    if not reports or len({r["receipt_id"] for r in reports}) != len(reports):
        raise ValueError("Expected distinct saved ETF receipts")
    first = reports[0]
    if any(_source_identity(r) != _source_identity(first) for r in reports):
        raise ValueError("A factor board must share the same frozen source; each report keeps its own selected basket")
    data = [{key: r[key] for key in (*_VIEW_KEYS, *_VIEW_OPTIONAL) if key in r} for r in reports]
    html = Path(__file__).with_name("etf_multi_board.html").read_text(encoding="utf-8")
    if first.get("in_sample"):
        html = html.replace("冻结开发期", "自由探索 · 样本内")
    if first["data_kind"] == "synthetic":
        html = html.replace("真实原始收盘价", "合成测试样例（非真实行情）")
    if html.count("DATA_PLACEHOLDER") != 1 or html.count(_TOKEN) != 1:
        raise ValueError("ETF board template is damaged")
    serialized = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", chr(92) + "u003c")
    compared = json.dumps([{"reports": c["reports"], "results": c["results"],
                            **({"in_sample": True} if c.get("in_sample") else {})}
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


def _score_window(report):
    if report.get("score_window"):
        return report["score_window"]
    coverage = report.get("coverage", {})
    if not coverage:
        return report["selection"]
    symbols = report["selection"]["symbols"]
    bounds = {(coverage[symbol]["first_session"], coverage[symbol]["last_session"]) for symbol in symbols}
    if len(bounds) != 1:
        raise ValueError("Saved report has inconsistent scoring intervals")
    (first, last), = bounds
    return {"start": first, "end": last}


def dataset_groups(reports):
    """Group by exact source identity, using saved receipt metadata only."""
    groups = {}
    for report in reports:
        identity = _source_identity(report)
        path = "/dataset/" + digest(identity)
        group = groups.setdefault(path, {**identity, "receipts": [], "names": set(),
                                         "symbols": set(), "windows": set()})
        selection = report["selection"]
        window = _score_window(report)
        group["receipts"].append(report["receipt_id"])
        group["names"].add(report.get("name", "ETF 研究"))
        group["symbols"].update(selection["symbols"])
        group["windows"].add((window["start"], window["end"]))
    return groups


def dataset_chooser(groups, *, prefix=""):
    """No source is selected implicitly when multiple frozen datasets exist."""
    cards = []
    for path, group in groups.items():
        kind = "合成测试" if group["data_kind"] == "synthetic" else "真实研究"
        if group.get("in_sample"):
            kind += " · 自由探索 · 样本内"
        names = " / ".join(sorted(group["names"]))
        symbols = " / ".join(sorted(group["symbols"]))
        windows = "；".join(f"{first} 至 {last}" for first, last in sorted(group["windows"]))
        label = f"{names} · {kind} · {symbols} · {windows}"
        fields = [("版本", group["version_id"]), ("冻结", group["frozen_id"]),
                  ("构建", group["build_id"]), ("开发快照", group["dev_snapshot_id"])]
        fields = [(name, value) for name, value in fields if value]
        detail = " · ".join(f"{name} {value[:12]}" for name, value in fields)
        identifiers = " · ".join(f"{name} {value}" for name, value in fields)
        cards.append(f'<article><a href="{escape(prefix + path)}">{escape(label)}</a>'
                     f'<p>{escape(detail)} · {len(group["receipts"])} 份报告</p>'
                     f'<details><summary>查看完整版本标识</summary><p>{escape(identifiers)}</p></details></article>')
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>选择 ETF 数据集</title>'
            '<style>body{font:16px system-ui;max-width:960px;margin:3em auto;color:#162d31;background:#f5f7f3}'
            'article{padding:20px;background:white;margin:12px 0;border-radius:12px;overflow-wrap:anywhere}'
            'a{color:#126c68;font-weight:bold}</style><h1>选择 ETF 数据集</h1>'
            '<p>选择已有冻结数据及其报告；不会重新取数。相同名称的版本不会混合。</p>'
            + "".join(cards) + '</html>')


def _strategy_choices(roots):
    """Offer existing checked ETF packages, never execute their plugins."""
    from prajna_core.factor.registry import checked_strategy_package
    from prajna_core.registry.packages import strategies_root
    from prajna_core.workspace.storage import validate_private_directory
    from prajna_core.workspace.upgrade import safe_directory

    safe_directory(roots.strategies)
    validate_private_directory(roots.strategies)
    choices = []
    for folder in sorted(strategies_root(roots.strategies).iterdir()):
        if folder.is_symlink() or not folder.is_dir() or not (folder / "manifest.yaml").is_file():
            continue
        try:
            package = checked_strategy_package(roots, folder.name)
        except (OSError, ValueError, KeyError):
            continue
        if package.manifest.market == "cn_etf":
            choices.append({"name": package.manifest.strategy_id,
                            "symbols": sorted({symbol for req in package.manifest.data_requirements
                                               for symbol in req.universe})})
    return choices


def local_server(roots, page, receipts, *, port=0, groups=None):
    """Bind only loopback, expose only the selected receipt IDs, and require a CSRF token."""
    if port and not 1024 <= port <= 65535:
        raise ValueError("Expected an unprivileged local port")
    token = secrets.token_urlsafe(32)
    capability = "/session/" + secrets.token_urlsafe(24)
    response_page = (dataset_chooser(groups, prefix=capability) if groups is not None
                     else page.replace(_TOKEN, token)).encode()
    lock = Lock()
    routes = {"/": (response_page, set(receipts))} if groups is None else {
        path: (render(roots, group["receipts"]).replace(_TOKEN, token).encode(), set(group["receipts"]))
        for path, group in groups.items()
    }

    def state(allowed):
        result = etf_multi_collection.operate(roots, Namespace(collection_action="list"))
        return {"status": "ok", "entries": [entry for entry in result["entries"]
                                           if entry["receipt"]["receipt_id"] in allowed]}

    class Board(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, body, content_type, *, status=200):
            self.send_response(status)
            self.send_header("Content-Type", content_type+"; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def reply_state(self, allowed):
            try:
                with lock:
                    data = state(allowed)
            except (OSError, ValueError, KeyError):
                return self.send_error(409)
            self.reply(json.dumps(data, ensure_ascii=False).encode(), "application/json")

        def session_path(self):
            if self.path.startswith(capability + "/"):
                return self.path[len(capability):]
            return ""

        def do_GET(self):
            path = self.session_path()
            if not path or self.headers.get("Host") != address:
                return self.send_error(404)
            if path in routes:
                return self.reply(routes[path][0], "text/html")
            if path == "/" and groups is not None:
                return self.reply(response_page, "text/html")
            parent, _, endpoint = path.rpartition("/")
            route = routes.get(parent or "/")
            if route and self.headers.get("X-Board") == token:
                if endpoint == "collection":
                    return self.reply_state(route[1])
                if endpoint == "strategies":
                    try:
                        choices = _strategy_choices(roots)
                    except (OSError, ValueError, KeyError):
                        return self.send_error(409)
                    return self.reply(json.dumps(choices, ensure_ascii=False).encode(), "application/json")
            return self.send_error(404)

        def handoff_error(self, reason):
            return self.reply(json.dumps({"status": "blocked", "reason": reason}).encode(),
                              "application/json", status=409)

        def do_POST(self):
            parent, _, endpoint = self.session_path().rpartition("/")
            route = routes.get(parent or "/")
            if (endpoint != "collection" or route is None or self.headers.get("Host") != address
                    or self.headers.get("Origin") != "http://"+address or self.headers.get("X-Board") != token):
                return self.send_error(403)
            allowed = route[1]
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 8192 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Invalid collection request")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict) or body.get("receipt") not in allowed:
                    raise ValueError("Unknown report")
                action = body.get("action")
                if action == "handoff":
                    if set(body) != {"action", "receipt", "horizon", "strategy"} or type(body["horizon"]) is not int:
                        raise ValueError("Invalid handoff")
                    with lock:
                        entry = next((e for e in state(allowed)["entries"]
                                      if e["receipt"]["receipt_id"] == body["receipt"]), None)
                        if not entry or not entry["favorite"] or entry["favorite_horizon"] != body["horizon"]:
                            return self.handoff_error("favorite_unavailable")
                        if body["strategy"] not in {x["name"] for x in _strategy_choices(roots)}:
                            return self.handoff_error("strategy_unavailable")
                        try:
                            result = etf_multi_study.reuse_in_discovery(roots, Namespace(
                                receipt=body["receipt"], for_strategy=body["strategy"]))
                        except (ValueError, KeyError, OSError):
                            return self.handoff_error("pinned_definition_or_dependencies_unavailable")
                    return self.reply(json.dumps(result, ensure_ascii=False).encode(), "application/json")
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
                    result = state(allowed)
                self.reply(json.dumps(result, ensure_ascii=False).encode(), "application/json")
            except (ValueError, TypeError, KeyError, OSError):
                return self.send_error(400)

    server = ThreadingHTTPServer(("127.0.0.1", port), Board)
    address = f"127.0.0.1:{server.server_port}"
    server.entry_path = capability + "/"
    return server, address


def serve(roots, args):
    receipts = args.receipts
    grouped = None
    if not receipts:
        reports = etf_multi_study.list_reports(roots)
        if not reports:
            raise ValueError("No saved ETF research reports")
        groups = dataset_groups(reports)
        if len(groups) > 1:
            grouped = groups
    if grouped:
        page = dataset_chooser(grouped)
    else:
        receipts = receipts or [r["receipt_id"] for r in reports]
        page = render(roots, receipts)
    server, address = local_server(roots, page, receipts, port=args.port, groups=grouped)
    with server:
        url = "http://" + address + server.entry_path
        print(f"本机因子看板 {url} · Ctrl+C 关闭", flush=True)
        if args.open_browser:
            import webbrowser
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return {"status": "closed"}
