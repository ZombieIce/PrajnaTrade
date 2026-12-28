"""Local presentation of isolated, dated ledgers. Only an explicit sample publication can advance the synthetic journal."""

import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from sqlite3 import Error as DatabaseError
from threading import Lock

from prajna_core.data.dashboard_quotes import ReceiptInventoryChanged
from prajna_core.data.dashboard_replay_quotes import dated_quotes

_NAMES = ("基本盘 V1.0", "均衡配置", "稳健组合", "红利再平衡", "黄金增强", "低波动组合",
          "核心资产", "动态再平衡", "中小盘增强", "多元配置")


def catalog(replay):
    rows = []
    for index, name in enumerate(_NAMES):
        identity = {"name": name, "id": f"s{index+1:02d}", "initial": 1_000_000}
        try:
            item = replay(index)
            if item.get("data_kind") != "synthetic" or not item["curve"]:
                raise ValueError("Expected a dated sample ledger")
            json.dumps(item, allow_nan=False)
            rows.append({**item, **identity})
        except (ValueError, ArithmeticError, LookupError, TypeError, RuntimeError, OSError):
            rows.append({**identity, "error": "样例不可用"})
    return rows


def snapshot():
    from .dashboard_replay import replay

    return catalog(replay)


def requested_symbols(rows, ids):
    """Only server-owned universes can be observed, regardless of submitted values."""
    universe = {row["id"]: row.get("symbols", []) for row in rows}
    if (not isinstance(ids, list) or not 0 < len(ids) <= len(rows)
            or any(not isinstance(k, str) or k not in universe for k in ids)):
        raise ValueError("Unknown strategy selection")
    return sorted({s for key in ids for s in universe[key]})


def render(rows, *, token="", archive=None, exercise=None, switch=None, recorded=None):
    if recorded is not None and (token or exercise or len(rows) != 1 or not rows[0].get("paired")
                                 or recorded["pair"].get("data_kind") != "synthetic"):
        raise ValueError("Only a fixed artificial example can be embedded")
    directory = Path(__file__).with_name("board")
    data = {"rows": rows, "snapshots": {} if exercise else dated_quotes(rows), "token": token, "archive": archive,
            "exercise": exercise, "switch": switch, "recorded": recorded}
    html = (directory/"index.html").read_text(encoding="utf-8")
    for key, file in (("STYLE", "board.css"), ("MODEL_JS", "model.js"), ("BOARD_JS", "board.js")):
        html = html.replace(f"__{key}__", (directory/file).read_text(encoding="utf-8"))
    return html.replace("__MODEL__", json.dumps(data, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).replace("<", r"\u003c"))


def _serve(rows, book=None, *, open_browser=False, port=0, session=None, observation=None):
    request_lock = Lock()
    token = secrets.token_urlsafe(32) if book else ""
    publish_key = secrets.token_urlsafe(32)
    page = render(rows, token=token).encode() if session is None else None

    def sample_state():
        state = session.read()
        state["rows"] = [{**row, "name": name} for row, name in zip(state["rows"], _NAMES, strict=True)]
        return state

    def sample_page():
        state = sample_state()
        samples = state.pop("rows")
        return render(samples, exercise={**state, "token": publish_key},
                      switch="/observe" if observation else None).encode()

    def observation_page():
        nonlocal book, token, rows
        if book is None:
            rows, book = observation()
            token = secrets.token_urlsafe(32)
        return render(rows, token=token, switch="/").encode()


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
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Host") != address:
                return self.send_error(404)
            with request_lock:
                if self.path == "/":
                    body = page if session is None else sample_page()
                elif self.path == "/observe" and observation is not None:
                    try:
                        body = observation_page()
                    except (OSError, ValueError, RuntimeError):
                        body = '<meta charset=utf-8>归档核验未通过，无法估值。<a href="/">返回合成模拟</a>'.encode()
                else:
                    return self.send_error(404)
            self.reply(body, "text/html")

        def do_POST(self):
            publication = self.path in ("/publish-example", "/manage-example") and session is not None
            key = publish_key if publication else token if book and self.path == "/quotes" else None
            if (not key or self.headers.get("Host") != address or self.headers.get("Origin") != "http://"+address
                    or self.headers.get("X-Board") != key):
                return self.send_error(403)
            try:
                count = int(self.headers["Content-Length"])
                if not 0 < count <= 1024:
                    raise ValueError("Invalid size")
                request = json.loads(self.rfile.read(count))
                if publication:
                    fields = {"head", "selection"} if self.path == "/manage-example" else {"stage", "active"}
                    if not isinstance(request, dict) or set(request) != fields:
                        raise ValueError("Invalid sample command")
                else:
                    symbols = requested_symbols(rows, request)
            except (LookupError, TypeError, ValueError):
                return self.send_error(400)
            try:
                with request_lock:
                    if publication:
                        if self.path == "/manage-example":
                            session.manage(request["head"], request["selection"])
                            payload = {"head": session.head}
                        else:
                            session.publish(request["stage"], request["active"])
                            payload = sample_state()
                    else:
                        payload = book.refresh(symbols)
            except ReceiptInventoryChanged:
                return self.send_error(503)
            except (OSError, ValueError, RuntimeError, DatabaseError, ArithmeticError, LookupError, TypeError):
                return self.send_error(409)
            self.reply(json.dumps(payload, allow_nan=False).encode(), "application/json")

    if port and not 1024 <= port <= 65535:
        raise ValueError("Expected an unprivileged local port")
    with ThreadingHTTPServer(("127.0.0.1", port), Board) as server:
        address = f"127.0.0.1:{server.server_port}"
        print(f"本机样例看板 http://{address}/  ·  Ctrl+C 关闭", flush=True)
        if open_browser:
            import webbrowser
            webbrowser.open("http://"+address+"/")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def _tracking(args):
    from prajna_core.data.dashboard_quotes import MemberSamplePrices, SessionPrices
    from prajna_core.workspace.roots import resolve_workspace
    from prajna_core.workspace.setup import owner_workspace_reference

    from .dashboard_replay import observation_allocations

    roots = resolve_workspace(args.workspace)
    owner = owner_workspace_reference(roots)

    def current():
        if owner_workspace_reference(roots) != owner:
            raise ValueError("Observation workspace changed")

    rows = [{**weights, "id": f"s{i+1:02d}", "name": _NAMES[i], "initial": 1_000_000}
            for i, weights in enumerate(observation_allocations())]
    version, receipt = args.version, args.receipt
    if getattr(args, "dataset", None):
        from prajna_core.data.etf_personal_dataset import open_sample_history

        with open_sample_history(roots, args.dataset, rows[0]["symbols"]) as sample:
            version, receipt = sample[:2]
        prices = MemberSamplePrices(roots, args.dataset, version, receipt, rows[0]["symbols"], current)
    else:
        prices = SessionPrices(roots, args.version, args.receipt, expected_data_kind="real",
                                archive_reference=args.archive_reference, symbols=rows[0]["symbols"], before_read=current,
                                follow_updates=args.follow_published, defer_closes=bool(args.price_sample),
                                first_month_only=bool(args.price_sample))
    if args.price_sample:
        from .dashboard_paired import PairedAccount

        paired = PairedAccount(Path(args.price_sample), prices, version=version, receipt=receipt, kind="real")
        return [{**rows[0], "paired": True}], paired
    return rows, prices


def open_board(args):
    binding = (args.workspace, args.version, args.receipt, args.archive_reference)
    if getattr(args, "dataset", None):
        if not args.tracking or not args.price_sample or not args.workspace or any(binding[1:]):
            raise ValueError("Use a named personal dataset only with its ordinary tracking price sample")
        binding = (args.workspace, args.dataset)
    if args.follow_published and not args.tracking:
        raise ValueError("Following receipts requires a dedicated tracking source")
    if args.price_sample and (args.exercise or (args.tracking and not args.follow_published)):
        raise ValueError("The price example requires an independent ordinary tracking archive")
    sample_export = args.demo and args.price_sample and args.export and not args.open_browser
    if args.exercise or args.price_sample:
        if (not args.serve and not sample_export) or (args.tracking and not all(binding)) or (not args.tracking and any(binding)):
            raise ValueError("Use a dedicated local exercise directory with complete or no observation binding")
        root = Path(args.price_sample or args.exercise).absolute()
        namespace = "shadow_price_samples" if args.price_sample else "shadow_rehearsals"
        if args.tracking:
            from prajna_core.workspace.roots import contains_root, resolve_workspace

            workspace = resolve_workspace(args.workspace)
            for path in (workspace.root, workspace.data, workspace.platform, workspace.environment, workspace.strategies):
                if contains_root(path, root) or contains_root(root, path):
                    raise ValueError("Exercise directory must be independent of the ordinary archive")
        if (not root.is_dir() or root.is_symlink() or root.stat().st_mode & 0o077
                or any(item.name != namespace for item in root.iterdir())):
            raise ValueError("Expected an existing private example-only directory")
    if args.demo and args.price_sample:
        from .dashboard_paired import PairedAccount
        from .dashboard_replay import observation_allocations

        row = {**observation_allocations()[0], "id": "s01", "name": _NAMES[0], "paired": True, "initial": 1_000_000,
               "data_kind": "synthetic"}
        if sample_export:
            target = Path(args.export)
            if target.exists() or target.resolve().is_relative_to(root.resolve()):
                raise ValueError("Export to a new file outside the example ledger")
            recorded = PairedAccount.dated_example(root).refresh(row["symbols"])
            page = render([row], recorded=recorded)
            with target.open("x", encoding="utf-8") as stream:
                stream.write(page)
            print(json.dumps({"data_kind": "synthetic", "status": "exported", "actual_forward": False}))
        else:
            _serve([row], PairedAccount.dated_example(root), open_browser=args.open_browser, port=args.port)
        return 0
    if args.exercise:
        from .dashboard_session import BoardSession

        _serve([], session=BoardSession(root), observation=(lambda: _tracking(args)) if args.tracking else None,
               open_browser=args.open_browser, port=args.port)
        return 0
    if args.tracking:
        if not args.serve or not all(binding):
            raise ValueError("Tracking requires a local server and the selected ordinary archive")
        rows, prices = _tracking(args)
        _serve(rows, prices, open_browser=args.open_browser, port=args.port)
        return 0
    if any(binding) or (args.open_browser and not args.serve):
        raise ValueError("Demo accepts no archive, browser launch requires a local server")
    rows = snapshot()
    if not any("curve" in row for row in rows):
        raise ValueError("No replay ledger available")
    if args.serve:
        _serve(rows, open_browser=args.open_browser, port=args.port)
    else:
        page = render(rows)
        with Path(args.export).open("x", encoding="utf-8") as output:
            output.write(page)
        print(json.dumps({"data_kind": "synthetic", "status": "exported", "actual_forward": False}))
    return 0
