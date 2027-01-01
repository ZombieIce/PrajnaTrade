"""PrajnaTrade impact plan. No path, ref, or command is taken from PR text."""

import ctypes
import hashlib
import json
import os
import re
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit

# Fail closed on unknown event state. Roll back here after a full-CI review.
MAX_COLLECT_BYTES = 8 * 1024 * 1024
COLLECTION_TIMEOUT_SECONDS = 120
RUN_TIMEOUT_SECONDS = 30 * 60
COLLECTION_TERM_GRACE_SECONDS = 0.2
COLLECTION_REAP_SECONDS = 3

ENABLE_L1 = True
INTEGRATION = "codex/issue-218-v2"
MINIMAL = "refactor/minimal"
QUICK = {"rebuild_clock", "rebuild_engine", "rebuild_factor", "rebuild_stock_account", "rebuild_repository"}
GROUPS = {"always": " ".join(QUICK), "execution": "rebuild_execution rebuild_cost rebuild_weights"}
LEAVES = {"src/prajna/execution.py": "execution", "src/prajna/engine.py": "execution",
          "src/prajna/factor.py": "always", "src/prajna/clock.py": "always"}
# Consumers use the expression plan through comparison and the frozen callback.
EXPRESSION = {"tests/single_features/test_expression.py", "tests/single_features/test_compare.py",
              "tests/test_rebuild_factor.py"}
DATA = "tests/single_data/test_single_daily_lake.py"
QUICK_LEAVES = {"src/prajna/features/expression.py": "expression"}
OPTIONAL = ("tests/test_ml4t_research.py", "tests/test_ml4t_research_extra.py")
ML4T = [*OPTIONAL, "tests/test_ml4t_audit_comparison.py"]
QUICK_CI = {"scripts/ci.py", ".github/workflows/tests.yml", "tests/test_ci_plan.py"}


def git(*args):
    return subprocess.check_output(["git", *args], encoding="utf-8")


def document(path):
    return (path in {"README.md", "README.zh-CN.md", "AGENTS.md", "GLOSSARY.md",
                     "CODING_STANDARDS.md", ".github/pull_request_template.md"}
            or path.startswith(("tests/", "native/", "examples/")) and path.endswith("/README.md")
            or path.startswith("docs/") and path.endswith(".md")
            or re.fullmatch(r"\.(github|agents)/skills/[^/]+/[^/]+\.md", path))


def check_docs(base, paths):
    """Check changed whitespace and local Markdown file links without network I/O."""
    if subprocess.call(["git", "diff", "--check", base, "--"]):
        raise SystemExit("invalid whitespace")
    removed = {Path(name).resolve() for name in paths if not Path(name).exists()}
    pages = git("ls-files", "-z", "--", "*.md").split("\0")[:-1] if removed else paths
    for name in pages:
        page = Path(name)
        if page.is_symlink() or page.parent.resolve() != page.absolute().parent:
            raise SystemExit("unverified Markdown source")
        if not page.exists():
            continue
        for link in re.findall(r"\]\(<?([^\s)>]+)", page.read_text(encoding="utf-8")):
            dest = urlsplit(link)
            if dest.scheme or dest.netloc or not dest.path:
                continue
            path = (page.parent / unquote(dest.path)).resolve()
            if name not in paths and path not in removed:
                continue
            if not path.is_relative_to(Path.cwd()) or not path.exists():
                raise SystemExit(f"missing local Markdown target in {name}")


def plan(stage=None):
    base = os.getenv("CI_BASE", "")
    head = os.getenv("CI_HEAD", "")
    tested = os.getenv("GITHUB_SHA", "")
    result = dict(base=base, head=head, tested=tested, eligible=False, mode="full", execute="full",
                  selected=["all"], omitted=[], changes={})
    if os.getenv("CI_FORCE_FULL") != "false" or os.getenv("GITHUB_RUN_ATTEMPT", "1") != "1":
        return dict(result, reason="forced, rerun or unconfirmed event")
    event = os.getenv("GITHUB_EVENT_NAME")
    push = event == "push"
    target = os.getenv("GITHUB_BASE_REF")
    ref = os.getenv("GITHUB_REF")
    if push:
        if ref not in {"refs/heads/main", f"refs/heads/{MINIMAL}"}:
            return dict(result, reason="not a routed branch push")
        target = ref.removeprefix("refs/heads/")
    elif (event != "pull_request" or not target or stage not in {None, "draft", "ready"}
          or stage is None and target != INTEGRATION):
        return dict(result, reason="unknown or ineligible PR state")
    quick = target == MINIMAL
    if (quick or push) and os.getenv("GITHUB_RUN_ATTEMPT") != "1":
        return dict(result, reason="not a verified first attempt")
    try:
        if not all(re.fullmatch("[a-f0-9]{40}", sha) for sha in (base, head, tested)):
            return dict(result, reason="missing candidate identity")
        if push:
            if (head != tested or git("rev-parse", "HEAD").strip() != tested
                    or git("rev-parse", "--is-shallow-repository").strip() != "false"):
                return dict(result, reason="incomplete push identity or history")
            git("merge-base", "--is-ancestor", base, tested)
        elif git("rev-list", "--parents", "-1", "HEAD").split() != [tested, base, head]:
            return dict(result, reason="checkout is not the exact merge pair")
        elif stage is None:
            git("merge-base", "--is-ancestor", base, head)
            if git("rev-parse", f"{tested}^{{tree}}") != git("rev-parse", f"{head}^{{tree}}"):
                return dict(result, reason="candidate differs from tested tree")
        flags = ["--raw", "-z", "--no-renames", "--no-ext-diff", "--ignore-submodules=none"]
        raw = git("diff", *flags, base, tested, "--")
        if push and raw:
            # Include side commits and intermediate code that vanished from the net diff.
            history = git("log", "--format=", "--diff-merges=first-parent", *flags, f"{base}..{tested}", "--")
            if not history:
                return dict(result, reason="missing push history")
            raw += history
        parts = raw.split("\0")
        if not raw or parts.pop() or len(parts) % 2:
            return dict(result, reason="empty or incomplete diff")
        changes = {}
        quick_groups = set()
        quick_tests = set()
        unknown_impact = False
        docs_only = True
        for status, name in zip(parts[::2], parts[1::2], strict=True):
            regular = status.startswith(":100644 100644 ") and status.endswith(" M")
            plain = regular or status.startswith((":000000 100644 ", ":100644 000000 "))
            changes[name] = LEAVES.get(name, "full") if regular else "full"
            if "/skills/" in name and not regular and (push or stage is not None):
                return dict(result, reason="skill inventory changed")
            if not document(name) or not plain:
                docs_only = False
            if quick:
                # Accumulate per occurrence: a subsequent deletion must not erase
                # the consumer obligations from an earlier commit in the range.
                mapped = QUICK_LEAVES.get(name, LEAVES.get(name))
                if not plain:
                    unknown_impact = True
                elif mapped:
                    quick_groups.update(mapped.split())
                elif name in QUICK_CI:
                    unknown_impact = True
                elif name in {f"tests/test_{m}.py" for m in QUICK}:
                    quick_tests.add(name)
                elif not document(name):
                    unknown_impact = True
        result["changes"] = changes
        if not quick and (push or stage is not None) and docs_only:
            mode = "skills" if any("/skills/" in path for path in changes) else "docs"
            return dict(result, mode=mode, execute=mode, selected=[], reason="documentation only")
        if QUICK_CI.intersection(changes) or (stage == "draft" and not quick and "full" in changes.values()):
            return dict(result, reason="workflow or unmapped draft impact")
        if not quick and (push or stage == "ready" or stage is None and "full" in changes.values()):
            return dict(result, reason="ready or unmapped change")
        if quick and unknown_impact:
            return dict(result, reason="unmapped short-branch impact")
        groups = quick_groups if quick else {"always", *" ".join(changes.values()).split()} - {"full"}
        selected = {f"tests/test_{m}.py" for group in groups - {"expression"} for m in GROUPS[group].split()}
        if "expression" in groups:
            selected.update(EXPRESSION)
        tests = set(git("ls-tree", "-rz", "--name-only", tested, "--", "tests").split("\0"))
        inventory = {p for p in tests if Path(p).match("test_*.py")}
        if quick:
            selected.update(f"tests/test_{module}.py" for module in QUICK)
            selected.add(DATA)
            selected.update(quick_tests)
        if not selected or not selected <= inventory:
            return dict(result, reason="missing test mapping")
        if stage == "draft" or quick:
            return dict(result, mode="quick" if quick else "draft", execute="selected", reason="branch or draft feedback only",
                        selected=sorted(selected), omitted=sorted(inventory - selected))
        return dict(result, eligible=True, execute="selected" if ENABLE_L1 else "full",
                    reason="mapped leaf" if ENABLE_L1 else "shadow only",
                    selected=sorted(selected), omitted=sorted(inventory - selected))
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError):
        return dict(result, reason="incomplete baseline, graph, mapping or diff")


def verify_checkout(tested, *, after=False):
    """Bind an exact receipt to actual source and index, not just a ref."""
    root = Path.cwd().resolve()
    try:
        if (not re.fullmatch("[a-f0-9]{40}", tested)
                or Path(git("rev-parse", "--show-toplevel").strip()).resolve() != root
                or Path(__file__).resolve() != root / "scripts/ci.py"
                or git("rev-parse", "HEAD").strip() != tested):
            raise ValueError
        git("diff-index", "--cached", "--quiet", "--no-ext-diff", "--ignore-submodules=none", tested, "--")
        tracked = set()
        for entry in git("ls-tree", "-rz", "--full-tree", tested).split("\0")[:-1]:
            metadata, name = entry.split("\t", 1)
            mode, kind, oid = metadata.split()
            path = root / name
            if path.parent.resolve() != path.parent or kind != "blob":
                raise ValueError
            actual = path.lstat().st_mode
            if mode == "120000" and stat.S_ISLNK(actual):
                raw = os.fsencode(path.readlink())
            elif (mode in ("100644", "100755") and stat.S_ISREG(actual)
                  and (mode == "100755") == bool(actual & stat.S_IXUSR)):
                raw = path.read_bytes()
            else:
                raise ValueError
            blob = b"blob " + str(len(raw)).encode() + b"\0" + raw
            if hashlib.sha1(blob, usedforsecurity=False).hexdigest() != oid:
                raise ValueError
            tracked.add(name)
        # Do not depend on repository, global or local ignore rules. These
        # exact build/cache roots are outputs, never alternative source roots.
        for name in git("ls-files", "--others", "-z", "--exclude=/.venv/", "--exclude=/build/",
                        "--exclude=/.pytest_cache/", "--exclude=/.ruff_cache/").split("\0")[:-1]:
            path = Path(name)
            if (path.parent == Path("src/prajnatrade.egg-info") and path.name in {
                "PKG-INFO", "SOURCES.txt", "dependency_links.txt", "entry_points.txt",
                "requires.txt", "top_level.txt",
            } and (root / path).is_file() and not (root / path).is_symlink()):
                continue
            if after and path.parent.name == "__pycache__" and path.suffix == ".pyc":
                original = path.parent.parent / (path.name.partition(".")[0] + ".py")
                if original.as_posix() in tracked and not (root / path).is_symlink():
                    continue
            raise ValueError
    except (OSError, ValueError, subprocess.CalledProcessError):
        raise SystemExit("unverified checkout, index or test inputs; no exact CI evidence") from None



def check_skills():
    """Registered instructions remain repository artifacts; the retired installer is not run."""
    from yaml import safe_load

    expected = {"prajna-" + s for s in ("define", "data", "factor", "universe", "discovery",
                                          "validation", "shadow", "retro")} | {"prajnatrade-research"}
    for parent, names in ((".github/skills", expected), (".agents/skills", {"prajna-deliver"})):
        files = list(Path(parent).glob("*/SKILL.md"))
        if {p.parent.name for p in files} != names:
            raise SystemExit("missing or unexpected repository skill")
        for p in files:
            start, front, body = p.read_text().split("---", 2)
            meta = safe_load(front)
            if (p.resolve() != p.absolute() or not p.is_file() or start or not body.strip()
                    or meta.get("name") != p.parent.name or not isinstance(meta.get("description"), str)
                    or not meta["description"].strip()):
                raise SystemExit("invalid repository skill")


def receipt(expected, report):
    """No missing, duplicate, skipped, failed or unassigned test passes an exact check."""
    cases = ET.parse(report).findall(".//testcase")
    passed = [f"{c.get('classname')}::{c.get('name')}" for c in cases
              if not any(c.find(state) is not None for state in ("skipped", "failure", "error"))]
    if not passed or len(passed) != len(cases) or sorted(passed) != sorted(expected) or len(set(passed)) != len(passed):
        raise SystemExit("incomplete or ambiguous pytest evidence")
    return set(passed)


def stop_group(process, label):
    # This PID is the leader of our new session and has not been reaped.
    # Keep it reserved until both group signals have been sent.
    def signal_group(sig):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass

    try:
        try:
            signal_group(signal.SIGTERM)
        except PermissionError:
            pass  # Still attempt the hard stop and verify the outcome.
        time.sleep(COLLECTION_TERM_GRACE_SECONDS)
    finally:
        kill_denied = False
        try:
            signal_group(signal.SIGKILL)
        except PermissionError:
            # Darwin can deny signaling a group containing only an unreaped
            # exited leader. Treat the denial as benign only if it is gone.
            kill_denied = True
        finally:
            try:
                process.wait(timeout=COLLECTION_REAP_SECONDS)
            except subprocess.TimeoutExpired:
                raise SystemExit(f"could not reap {label}; no coverage receipt") from None
        if kill_denied:
            error = f"could not verify {label} stopped; no coverage receipt"
            try:
                os.killpg(process.pid, 0)  # Existence check only; never signal after reaping.
            except ProcessLookupError:
                pass
            except PermissionError:
                raise SystemExit(error) from None
            else:
                raise SystemExit(error)


def darwin_waitid():
    # CPython on macOS does not expose waitid(). Use Apple's public
    # siginfo_t ABI (sys/signal.h) so WNOWAIT leaves our child PID reserved.
    class Siginfo(ctypes.Structure):
        _fields_ = [(name, ctypes.c_int) for name in ("signo", "error", "code", "pid")] + [
            ("uid", ctypes.c_uint), ("status", ctypes.c_int), ("addr", ctypes.c_void_p),
            ("value", ctypes.c_void_p), ("band", ctypes.c_long), ("reserved", ctypes.c_ulong * 7),
        ]

    libc_waitid = ctypes.CDLL(None, use_errno=True).waitid
    libc_waitid.argtypes = (ctypes.c_int, ctypes.c_uint, ctypes.POINTER(Siginfo), ctypes.c_int)
    libc_waitid.restype = ctypes.c_int

    def observe(pid, options):
        info = Siginfo()
        if libc_waitid(os.P_PID, pid, ctypes.byref(info), options) != 0:
            raise OSError(ctypes.get_errno(), "unavailable Darwin waitid")
        return info.pid

    return observe


def wait_for_unreaped_leader(pid, remaining, interval=0.02):
    flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
    mac_observe = darwin_waitid() if sys.platform == "darwin" else None
    while True:
        remaining()
        if mac_observe is not None:
            observed = mac_observe(pid, flags)
        else:
            info = os.waitid(os.P_PID, pid, flags)
            observed = info.si_pid if info else 0
        if observed == pid:
            return
        if observed != 0:
            raise ChildProcessError("unexpected mapped pytest collection leader")
        time.sleep(min(interval, remaining()))


def verify_group(pid, remaining, label):
    # The exited leader is still unreaped, so this PGID cannot be reassigned.
    # Query only its group; never expose or operate on returned foreign PIDs.
    error = f"could not verify {label} group; no coverage receipt"
    survivor = f"{label} left a process in its group; no coverage receipt"
    if sys.platform == "darwin":
        group = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True).proc_listpgrppids
        group.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_int)
        group.restype = ctypes.c_int
        pids = (ctypes.c_int * 2)()  # At most two IDs needed to reject any extra.
        remaining()
        count = group(pid, pids, ctypes.sizeof(pids))
        if count > 1:
            raise SystemExit(survivor)
        if count != 1 or pids[0] != pid:
            raise SystemExit(error)
        return

    def pgrep(option):
        # procps includes the unreaped leader. Limit output to a count or
        # one known member, not a table or arbitrary process text.
        try:
            result = subprocess.run(["/usr/bin/pgrep", option, "-g", str(pid), ".*"],
                                    check=False, env={"LC_ALL": "C"}, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=min(2, remaining()))
        except subprocess.TimeoutExpired:
            raise SystemExit(error) from None
        value = result.stdout.strip()
        if result.returncode or not re.fullmatch(rb"[0-9]{1,10}", value):
            raise SystemExit(error)
        return int(value)

    count = pgrep("-c")
    if count > 1:
        raise SystemExit(survivor)
    if count != 1 or pgrep("-n") != pid:
        raise SystemExit(error)


def supervised_pytest(argv, env, *, phase, timeout, capture=False, quiet=True):
    # A new session does not receive the runner's group termination signal.
    # Defer interruption across spawn, group cleanup and the final reap.
    cancelled = None

    def request_stop(signum, _frame):
        nonlocal cancelled
        cancelled = cancelled or signum

    def check_stop():
        if cancelled:
            print(f"category=cancelled stage={phase}", file=sys.stderr, flush=True)
            raise SystemExit(128 + cancelled)

    previous = {sig: signal.signal(sig, request_stop) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        result = _run_group(argv, env, phase, timeout, capture, quiet, check_stop)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    check_stop()
    return result


def _run_group(argv, env, phase, timeout, capture, quiet, check_stop):
    """Reserve the leader PID through group verification and any necessary cleanup."""
    if sys.platform not in {"linux", "darwin"} or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise SystemExit("cannot supervise pytest; no coverage receipt")
    label = "mapped pytest collection" if capture else f"pytest {phase}"
    started = time.monotonic()
    heartbeat = started + 300
    payload = bytearray()

    def remaining():
        nonlocal heartbeat
        check_stop()
        now = time.monotonic()
        seconds = started + timeout - now
        if seconds <= 0:
            print(f"category=timeout stage={phase} budget_s={timeout}", file=sys.stderr, flush=True)
            raise SystemExit(f"{label} timed out; no coverage receipt")
        if now >= heartbeat:
            print(f"pytest active stage={phase} elapsed_s={int(now-started)}", file=sys.stderr, flush=True)
            heartbeat = now + 300
        return seconds

    sink = subprocess.DEVNULL if quiet else None
    process = subprocess.Popen(argv, env=env, start_new_session=True,
                               stdout=subprocess.PIPE if capture else sink, stderr=sink)
    try:
        if capture:
            with selectors.DefaultSelector() as selector:
                fd = process.stdout.fileno()
                selector.register(fd, selectors.EVENT_READ)
                while True:
                    if not selector.select(min(0.25, remaining())):
                        continue
                    block = os.read(fd, min(65536, MAX_COLLECT_BYTES - len(payload) + 1))
                    if not block:
                        break
                    if len(payload) + len(block) > MAX_COLLECT_BYTES:
                        raise SystemExit("mapped pytest collection exceeded its byte limit; no coverage receipt")
                    payload.extend(block)
        wait_for_unreaped_leader(process.pid, remaining, 0.02 if capture else 0.25)
        verify_group(process.pid, remaining, label)
    except ChildProcessError:
        # Lost wait ownership; do not signal a PID that may have been reaped.
        raise SystemExit(f"lost {label} ownership; no coverage receipt") from None
    except BaseException:
        stop_group(process, label)
        raise
    finally:
        if capture:
            process.stdout.close()
    # The exited child's group has been checked. No cleanup signals are
    # possible past this point, including even an interrupted final reap.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
    try:
        return process.wait(timeout=COLLECTION_REAP_SECONDS), payload
    except subprocess.TimeoutExpired:
        raise SystemExit(f"could not reap verified {label}; no coverage receipt") from None
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def collect_stdout(argv, env):
    return supervised_pytest(argv, env, phase="collect", timeout=COLLECTION_TIMEOUT_SECONDS, capture=True)


def pytest_probe(argv, env, *, phase, report=None):
    # The child transcript is not evidence. It can contain item names,
    # parameter values, arbitrary warnings/tracebacks, and duration rows.
    # Only collect stdout privately because it carries the expected IDs.
    ordered = [("--junitxml=<temporary>" if report is not None and arg == f"--junitxml={report}" else arg)
               for arg in argv]
    command = json.dumps({"argv": ordered, "python": sys.executable}, separators=(",", ":"))
    print(json.dumps({"pytest_phase": phase, "argv_sha256": hashlib.sha256(command.encode()).hexdigest()}),
          flush=True)
    started = time.monotonic()
    collected = None
    try:
        if phase == "collect":
            code, collected = collect_stdout(argv, env)
        else:
            code, _ = supervised_pytest(argv, env, phase=phase, timeout=RUN_TIMEOUT_SECONDS)
            if code < 0 or (code and report is not None and not report.is_file()):
                print(f"category=subprocess_exit stage={phase} code={code}", file=sys.stderr)
    except (AttributeError, OSError):
        print(f"category=environment stage={phase}", file=sys.stderr)
        raise SystemExit(f"could not launch or read pytest {phase}; no coverage receipt") from None
    except KeyboardInterrupt:
        print(f"pytest {phase} interrupted; no coverage receipt", file=sys.stderr)
        raise SystemExit(130) from None
    print(json.dumps({"pytest_phase": phase, "pytest_exit": code,
                      "elapsed_ms": round((time.monotonic() - started) * 1000)}), flush=True)
    if collected is not None and code == 0:
        if not collected.endswith(b"\n"):
            raise SystemExit("incomplete mapped pytest collection; no coverage receipt")
        try:
            return code, collected.decode("utf-8")
        except UnicodeDecodeError:
            raise SystemExit("unreadable mapped pytest collection; no coverage receipt") from None
    return code, ""


def collect_ids(command, flags, paths, env):
    code, listing = pytest_probe([*command, "--collect-only", "--color=no", *flags, *paths], env, phase="collect")
    if code:
        raise SystemExit("pytest inventory failed")
    ids = [line for line in listing.splitlines() if line.startswith("tests/") and "::" in line]
    counts = re.findall(
        r"^(\d+)(?:/\d+)? tests? collected(?: \(\d+ deselected\))? in \d+(?:\.\d+)?s(?: \(\d+:[0-5]\d:[0-5]\d\))?\r?$",
        listing, flags=re.MULTILINE,
    )
    if not ids or len(set(ids)) != len(ids) or counts != [str(len(ids))]:
        raise SystemExit("incomplete or inconsistent pytest inventory")
    return ids


def run_suite(lane, paths, flags):
    # Collect separately with the same environment and selector; do not expose raw test output.
    env = {**os.environ, "PYTEST_ADDOPTS": "", "PYTHONDONTWRITEBYTECODE": "1"}
    command = [sys.executable, "-B", "-m", "pytest", "-q"]
    ids = collect_ids(command, flags, paths, env)
    if paths == ["tests"]:
        ignored = {f.removeprefix("--ignore=") for f in flags if f.startswith("--ignore=")}
        all_modules = {p for p in git("ls-files", "-z", "--", "tests").split("\0")
                       if Path(p).match("test_*.py")} - ignored
        # Native-only modules may contribute zero portable nodes. The
        # unfiltered baseline must still collect every declared module.
        full_ids = collect_ids(command, [f"--ignore={p}" for p in sorted(ignored)], paths, env) if "-m" in flags else ids
        if {i.partition("::")[0] for i in full_ids} != all_modules or not set(ids) <= set(full_ids):
            raise SystemExit("incomplete checkout test inventory")
    expected = []
    modules = set()
    for item in ids:
        path, *parts, name = item.split("::")
        modules.add(path)
        expected.append(".".join([path[:-3].replace("/", "."), *parts]) + "::" + name)
    if any(p.endswith(".py") and p not in modules for p in paths):
        raise SystemExit("mapped module collected no assigned tests")
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "result.xml"
        code, _ = pytest_probe([*command, "-n", "auto", "--maxprocesses=4", f"--junitxml={report}",
                               *flags, *paths], env, phase="run", report=report)
        if code:
            # Only public, checked-in module and function names. Never emit streams or parameter values.
            if report.is_file():
                for c in ET.parse(report).findall(".//testcase"):
                    if c.find("failure") is not None or c.find("error") is not None:
                        module, case = c.get("classname", ""), c.get("name", "").split("[", 1)[0]
                        if (module.replace(".", "/") + ".py" in modules and re.fullmatch(r"test_\w+", case)
                                and any(i.startswith(module + "::" + case) for i in expected)):
                            print("failing test:", module.split(".")[-1], case)
            raise SystemExit("pytest execution failed")
        passed = receipt(expected, report)
    if lane == "mac" and not {
        "tests.test_rebuild_installed::test_installed_discovery",
        "tests.single_modes.test_rebuild_named::test_installed_board_refresh_checks_current_rights",
        "tests.test_rebuild_worker::test_canaries_denied",
        "tests.test_rebuild_worker::test_installed_fixed_strategy",
        "tests.single_strategy.test_single_registry::test_external_package_in_restricted_runtime[ascii]",
        "tests.single_strategy.test_single_registry::test_external_package_in_restricted_runtime[unicode]",
        "tests.single_strategy.test_single_registry::test_external_package_in_restricted_runtime[unicode-escaped]",
        "tests.single_strategy.test_single_registry::test_external_strategy_uses_only_staged_features",
        "tests.single_strategy.test_single_registry::test_verified_dependencies_in_sandbox",
    } <= passed:
        raise SystemExit("missing native or installed CLI evidence")
    return dict(lane=lane, tested=os.environ["GITHUB_SHA"], attempt=os.getenv("GITHUB_RUN_ATTEMPT"),
                          paths=paths, filters=flags, passed=len(passed), skipped=0,
                          passed_ids_sha256=hashlib.sha256(json.dumps(sorted(passed)).encode()).hexdigest())


def main(lane):
    stage = {"true": "draft", "false": "ready"}.get(os.getenv("CI_DRAFT"))
    decision = plan(stage)
    if lane == "plan":
        print(json.dumps(decision))
        return
    verify_checkout(os.environ["GITHUB_SHA"])
    if lane == "route":
        mode = decision["mode"]
        if mode in {"docs", "skills"}:
            check_docs(decision["base"], decision["changes"])
        elif mode == "quick" and (pages := [p for p in decision["changes"] if document(p)]):
            check_docs(decision["base"], pages)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"mode={mode}", file=output)
            if mode == "full" or "tests/single_data/test_etf_disclosure_intake.py" in decision["selected"]:
                print("pdf=true", file=output)
            if mode == "quick" and any("/skills/" in p for p in decision["changes"]):
                print("skills=true", file=output)
        print(json.dumps(decision, sort_keys=True))
        return
    if lane == "skills":
        check_skills()
        return
    flags = []
    if lane in ("draft", "quick"):
        if lane != decision["mode"]:
            raise SystemExit("selected lane changed")
        paths = decision["selected"]
        flags = ["-m", "not isolation"]
    elif lane == "fast":
        # All portable nodes, including future files. The two optional-only
        # suites have a separate mandatory job with their full dependency stack.
        paths = ["tests"]
        flags = ["-m", "not isolation", *(f"--ignore={path}" for path in OPTIONAL)]
    elif lane == "ml4t":
        import ml4t.backtest  # noqa: F401
        import pandas  # noqa: F401
        import polars  # noqa: F401
        paths = ML4T
    elif lane == "mac" and sys.platform == "darwin" and os.environ.get("PRAJNA_BIN"):
        paths = ["tests"]
        flags = [f"--ignore={path}" for path in OPTIONAL]
    else:
        raise SystemExit("unsupported lane or missing isolated installation")
    result = run_suite(lane, paths, flags)
    verify_checkout(os.environ["GITHUB_SHA"], after=True)
    print(json.dumps(result))


if __name__ == "__main__":
    main(sys.argv[1])
