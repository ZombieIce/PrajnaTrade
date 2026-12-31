"""PrajnaTrade impact plan. No path, ref, or command is taken from PR text."""

import argparse
import ctypes
import hashlib
import importlib.metadata
import importlib.util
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
ENABLE_L1 = True
INTEGRATION = "codex/issue-218-v2"
MINIMAL = "refactor/minimal"
# Existing non-isolation tests for Data, Factor, Engine and App, plus the lane boundary.
QUICK = {"v2_data_contracts", "v2_factor_returns", "v2_etf_portfolio",
         "etf_personal_dataset_cli_boundary", "import_boundaries"}
MAX_COLLECT_BYTES = 8 * 1024 * 1024
COLLECTION_TIMEOUT_SECONDS = 120
RUN_TIMEOUT_SECONDS = 30 * 60
COLLECTION_TERM_GRACE_SECONDS = 0.2
COLLECTION_REAP_SECONDS = 3

# Closed map of leaves. Shared writers, engine, capabilities, installation,
# contracts, policy, fixtures and everything unknown intentionally default full.
GROUPS = {
    "always": """
        ci_plan import_boundaries discovery_workspace v2_data_contracts
        v2_decision_contracts v2_strategy_contracts v2_shadow_contracts
        ml4t_research ml4t_research_extra ml4t_decision_runtime_extra
    """,
    "acquisition": "v2_minimal_etf v2_acquire_daily v2_etf_handoff v2_standard_plan v2_standard_coordination",
    "sources": """
        v2_indicators v2_field_diagnostics v2_market_versions v2_historical_directory
        v2_financials v2_capital v2_membership v2_daily_builds v2_sourced_packs v2_standard_selection
        v2_standard_handoff
        v2_action_publication v2_filing_publication v2_membership_publication v2_nav_publication
        v2_universe v2_universe_plan v2_factor_market
    """,
    "universe": "v2_universe v2_universe_plan v2_membership v2_capital v2_factor_alignment",
    "factors": """
        v2_factor_alignment v2_factor_expression v2_factor_labels v2_factor_market
        v2_factor_operator_coverage v2_factor_registry v2_factor_returns v2_factor_trend
        v2_python_factor v2_decision_runtime
    """,
    "strategy": "v2_define_cli v2_strategy_registry v2_decision_runtime v2_discovery_scan",
    "validation": """
        v2_formal_validation v2_observed_validation v2_governance
        v2_shadow_account v2_shadow_update v2_replay_worker
    """,
    "skills": "workspace_setup v2_define_cli v2_knowledge",
    "docs": "v2_define_cli",
    # Expression evaluation reaches both personal ETF studies and fixed-factor
    # projection, not just the similarly named unit tests.
    "expression": """
        v2_etf_framework v2_factor_fixed v2_factor_market_clock v2_etf_multi_study
        v2_etf_board_ux v2_etf_multi_board v2_etf_close_extensions v2_etf_trend_pair
        v2_native_etf_factor v2_etf_volume_study v2_etf_momentum_diagnostics v2_etf_cycle_upgrade
    """,
}

LEAVES = {
    "README.md": "docs",
    "README.zh-CN.md": "docs",
    "src/prajna_core/data/indicators.py": "sources",
    "tests/test_v2_indicators.py": "sources",
    "tests/test_v2_universe.py": "universe",
    "src/prajna_core/factor/trend.py": "factors",
    "tests/test_v2_factor_trend.py": "factors",
    "tests/test_v2_define_cli.py": "strategy",
    "tests/test_v2_governance.py": "validation",
}
for skill, scope in {
    "define": "strategy", "discovery": "strategy", "factor": "factors",
    "universe": "universe", "data": "sources acquisition", "retro": "skills",
    "validation": "validation", "shadow": "validation",
}.items():
    LEAVES[f".github/skills/prajna-{skill}/SKILL.md"] = f"skills {scope}"


# Extra reviewed short-branch mappings do not expand the older #327 selector.
QUICK_LEAVES = {
    "src/prajna_core/factor/expression.py": "factors expression",
}
QUICK_CI = {".github/workflows/tests.yml", "scripts/ci.py",
            "tests/test_ci_plan.py", "tests/test_ci_mac.py", "tests/test_ci_adaptive.py"}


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
                    pass
                elif re.fullmatch(r"tests/test_\w+\.py", name):
                    quick_tests.add(name)
                elif not document(name):
                    unknown_impact = True
        result["changes"] = changes
        if not quick and (push or stage is not None) and docs_only:
            mode = "skills" if any("/skills/" in path for path in changes) else "docs"
            return dict(result, mode=mode, execute=mode, selected=[], reason="documentation only")
        if not quick and (push or stage == "ready" or stage is None and "full" in changes.values()):
            return dict(result, reason="ready or unmapped change")
        if quick and unknown_impact:
            return dict(result, reason="unmapped short-branch impact")
        groups = quick_groups if quick else {"always", *" ".join(changes.values()).split()} - {"full"}
        selected = {f"tests/test_{m}.py" for group in groups for m in GROUPS[group].split()}
        tests = set(git("ls-tree", "-rz", "--name-only", tested, "--", "tests").split("\0"))
        inventory = {p for p in tests if Path(p).match("test_*.py")}
        if quick:
            selected.update(f"tests/test_{module}.py" for module in QUICK)
            selected.update(quick_tests)
        if stage == "draft" or quick:
            # Only audited groups have known Linux owners and skip rules.
            if (bool(QUICK_CI.intersection(changes)) if quick else
                    any(path.startswith((".github/workflows/", "scripts/ci", "tests/test_ci_")) for path in changes)):
                selected.update({"tests/test_ci_plan.py", "tests/test_ci_mac.py", "tests/test_ci_adaptive.py"})
            else:
                selected.discard("tests/test_ci_plan.py")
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


def digest(values):
    return hashlib.sha256(json.dumps(sorted(values)).encode()).hexdigest()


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


def evidence(lane, *, after=False):
    tested = os.getenv("GITHUB_SHA")
    if tested:
        if any(os.getenv(name) for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONHOME", "PYTHONPATH")):
            raise SystemExit("overridden test inputs; no exact CI evidence")
        verify_checkout(tested, after=after)
    packages = [f"{d.name}=={d.version}" for d in importlib.metadata.distributions()]
    return dict(
        lane=lane, source_verified=bool(tested), run=os.getenv("GITHUB_RUN_ID"), attempt=os.getenv("GITHUB_RUN_ATTEMPT"),
        workflow=os.getenv("GITHUB_WORKFLOW_SHA"), workflow_ref=os.getenv("GITHUB_WORKFLOW_REF"),
        workflow_files=digest([hashlib.sha256(path.read_bytes()).hexdigest()
                               for path in Path(".github/workflows").glob("*.yml")]),
        os=os.getenv("RUNNER_OS"),
        arch=os.getenv("RUNNER_ARCH"), image=os.getenv("ImageVersion"),
        python=sys.version, packages_sha256=digest(packages),
    )


# A mixed module has obligations on BOTH lane families. Changes in marker
# ownership require explicit review, not inference from a potentially empty run.
MAC_ONLY = {"v2_observed_validation", "v2_replay_worker", "v2_shadow_update"}
MIXED = {"discovery_workspace", "v2_acquire_daily", "v2_decision_runtime", "v2_discovery_scan",
         "v2_formal_validation", "v2_python_factor", "v2_shadow_account",
         "v2_strategy_registry", "workspace_setup"}
EXTRAS = {"ml4t_research_extra", "ml4t_decision_runtime_extra"}
LINUX_SKIPS = {
    ("tests.test_v2_strategy_registry::test_sandbox_install_failure_never_imports_package",
     "macOS bootstrap failure simulation"),
    ("tests.test_v2_python_factor::test_wrong_dependency_closure_and_changed_payload_cannot_start_worker",
     "macOS restricted Discovery required"),
}


MISSING_ML4T = "Skipped: could not import 'ml4t.backtest': No module named 'ml4t'"
SKIP_REASONS = {
    "could not import 'baostock': No module named 'baostock'": "missing_baostock",
    "macOS restricted Discovery required": "macos_discovery",
    "macOS bootstrap failure simulation": "macos_bootstrap",
    "Set PRAJNATRADE_TEST_LEGACY_ETF_SRC to src/ from 2bd3dcf, bcf337f, or c5c0517.": "legacy_source",
    "runner image 'prajnatrade-issue27-runner:local' is not built": "docker_image",
    "docker CLI is not installed": "docker_cli",
    "Docker/Colima daemon is unavailable": "docker_daemon",
}


def skip_detail(skip):
    """Telemetry only. Never copy runner paths, free text or arbitrary types."""
    kind = skip.get("type")
    if kind == "pytest.skip":
        return kind, SKIP_REASONS.get(skip.get("message"), "unknown")
    if kind is None and skip.get("message") == "collection skipped":
        missing = (skip.text or "").endswith(f', "{MISSING_ML4T}")')
        return "untyped", "missing_ml4t" if missing else "unknown"
    return "pytest.xfail" if kind == "pytest.xfail" else "unknown", "unknown"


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


def expected_cases(lane, marker, selected):
    """Collect separately, so the execution cannot certify its own omissions."""
    names = {Path(path).stem.removeprefix("test_") for path in selected}
    required = names & (MAC_ONLY | MIXED) if lane == "mac" else names - MAC_ONLY
    optional = set()
    if lane != "ml4t" and importlib.util.find_spec("ml4t") is None:
        optional = names & EXTRAS
        required -= optional
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    if lane == "ml4t":
        env.update(PYTHONPATH="src", PYTHONDONTWRITEBYTECODE="1")
    code, expected_output = pytest_probe([sys.executable, "-m", "pytest", "--collect-only", "--color=no",
                                          "-q", "-m", marker, *selected], env, phase="collect")
    if code:
        raise SystemExit("mapped pytest collection failed; no coverage receipt")
    modules = {f"tests/test_{name}.py": f"tests.test_{name}" for name in names}
    ids = []
    for line in expected_output.splitlines():
        path, _, test = line.partition("::")
        if path in modules and test:
            ids.append(f"{modules[path]}::{test}")
    counts = re.findall(
        r"^(\d+)(?:/\d+)? tests? collected(?: \([^\r\n]*\))? in \d+(?:\.\d+)?s(?: \(\d+:[0-5]\d:[0-5]\d\))?\r?$",
        expected_output, flags=re.MULTILINE,
    )
    if len(counts) != 1 or counts[0] != str(len(ids)):
        raise SystemExit("incomplete or inconsistent mapped pytest collection; no coverage receipt")
    collected = {name.partition("::")[0] for name in ids}
    missing = {f"tests.test_{name}" for name in required} - collected
    if missing or not ids or len(ids) != len(set(ids)):
        raise SystemExit(f"empty, missing or duplicate mapped tests: {sorted(missing)}")
    return set(modules.values()), ids, {f"::tests.test_{name}" for name in optional}


def verify_mapped_cases(lane, scope, cases, *, subset):
    modules, expected, optional = scope
    actual = []
    exempt = []
    passed_modules = set()
    for case in cases:
        module = case.get("classname", "")
        name = module + "::" + case.get("name", "")
        if not subset and (module or case.get("name")) not in modules:
            continue  # A shadow full run also executes the unselected files.
        skip = case.find("skipped")
        if skip is not None:
            if (name in optional and skip.get("message") == "collection skipped"
                    and (skip.text or "").endswith(f', "{MISSING_ML4T}")')):
                exempt.append(name)
                continue
            if not (lane in {"fast", "ml4t"} and sys.platform == "linux"
                    and skip.get("type") == "pytest.skip"
                    and (name, skip.get("message")) in LINUX_SKIPS):
                raise SystemExit("unexpected mapped skip")
        else:
            passed_modules.add(module)
        actual.append(name)
    if sorted(actual) != sorted(expected) or sorted(exempt) != sorted(optional):
        raise SystemExit("missing, extra or duplicated mapped case evidence "
                         f"(expected {len(expected)} items and {len(optional)} collection skips; "
                         f"observed {len(actual)} items and {len(exempt)} collection skips)")
    untested = {name.partition("::")[0] for name in expected} - passed_modules
    if untested:
        raise SystemExit(f"entirely skipped mapped modules: {sorted(untested)}")
    print(json.dumps(dict(mapped_ids_sha256=digest(expected), mapped=len(expected),
                          optional_collection_skips=exempt)), flush=True)


# Only audited public fixtures may expose a skipped ID in a receipt. This is
# independent of the observed reason and does not authorize a mapped skip.
PUBLIC_SKIPS = {name for name, _ in LINUX_SKIPS} | {
    "tests.test_container_executor::test_schema_v2_protected_and_shadow_stages_run_frozen_python_in_the_container",
    "tests.test_container_executor::test_real_container_strategy_runs_discovery_and_records_boundary",
    "tests.test_container_executor::test_container_cannot_read_a_host_sentinel_or_open_a_network_socket",
    "tests.test_container_executor::test_trusted_side_rejects_invalid_container_weights",
} | {
    "tests.test_legacy_etf_artifacts_cli::test_historical_etf_artifacts_continue_on_current_cli"
    f"[{policy}-{stage}]"
    for policy in ("carry-forward", "strict-close")
    for stage in ("discovery-replay", "formal-and-shadow")
}


# Non-isolation cases use pytest.importorskip inside the test, not at collection.
# A missing optional extra must account for every case but cannot pass any of them.
SDK_MODULE = "tests.test_v2_shared_pinned_sdk"
SDK_CASES = {
    f"{SDK_MODULE}::test_pinned_sdk_actual_operations_use_governed_transport_without_network[{params}]"
    for params in (
        "login-socket_timeout-0-login",
        "query_trade_dates-socket_timeout-1-query_trade_dates",
        "query_stock_basic-socket_timeout-2-query_stock_basic",
        "continuation-socket_timeout-3-query_stock_basic",
        "query_daily_history_k_AStock-socket_timeout-3-query_daily_history_k_AStock",
        "logout-socket_timeout-4-logout",
        "deadline_at_receive-timeout-1-query_trade_dates",
        "extra_send-source_query_bound-1-query_trade_dates",
        "login_policy-source_policy_stop-0-login",
        "logout_policy-source_policy_stop-4-logout",
        "None-None-4-logout",
    )
}


def sdk_expectation(lane, paths):
    path = "tests/test_v2_shared_pinned_sdk.py"
    in_scope = path in paths if paths else Path(path).is_file()
    if lane not in {"fast", "ml4t"} or not in_scope:
        return None
    present = importlib.util.find_spec("baostock") is not None
    try:
        version = importlib.metadata.version("baostock")
    except importlib.metadata.PackageNotFoundError:
        if not present:
            return "missing"
    else:
        if present and version == "0.9.4":
            return "installed"
    raise SystemExit("inconsistent or unpinned optional SDK installation")


def verify_case_ids(lane, passing, skipped, *, sdk=None, details=()):
    allowed = set(PUBLIC_SKIPS) if lane in {"fast", "ml4t"} else set()
    sdk_passed = {name for name in passing if name.startswith(SDK_MODULE + "::")}
    if sdk_passed != (SDK_CASES if sdk == "installed" else set()):
        raise SystemExit("unexpected or incomplete SDK pass evidence")
    if sdk == "missing" and lane in {"fast", "ml4t"}:
        if (not SDK_CASES.issubset(skipped) or len(details) != len(skipped)
                or any(detail != ("pytest.skip", "missing_baostock")
                       for name, detail in zip(skipped, details, strict=True) if name in SDK_CASES)):
            raise SystemExit("unexpected or incomplete SDK skip evidence")
        allowed.update(SDK_CASES)
    if lane in {"fast", "mac"}:
        allowed.update(f"::tests.test_{name}" for name in EXTRAS)
    if len(skipped) != len(set(skipped)) or not set(skipped) <= allowed:
        raise SystemExit("unsafe skip evidence for mapped or full run")
    if (len(passing) != len(set(passing)) or not set(passing).isdisjoint(skipped)
            or any(not re.fullmatch(r"[A-Za-z_]\w*(?:\.\w+)*::test_\w+(?:\[.*\])?", name)
                   for name in passing)):
        raise SystemExit("unsafe passed test identities")


# Exact built-in exception names only. These hints never determine a receipt or retry.
_LINUX_FAILURE_HINTS = {
    "ArithmeticError": "arithmetic", "AttributeError": "attribute", "IndexError": "lookup",
    "KeyError": "lookup", "OSError": "io", "OverflowError": "arithmetic",
    "RuntimeError": "runtime", "TypeError": "type", "ValueError": "value", "ZeroDivisionError": "arithmetic",
}


def failure_kind(case, *, linux_hints=False):
    """Diagnostic hints only. Never publish JUnit values or decide retry from them."""
    failure = case.find("failure")
    if failure is None:
        message = case.find("error").get("message", "")
        stage = "unknown"
        for phase in ("setup", "teardown"):
            prefix = f'failed on {phase} with "'
            if message.startswith(prefix):
                stage, message = phase, message[len(prefix):]
                break
        if message.startswith("collection failure"):
            stage = "collect"
    else:
        stage, message = "call", failure.get("message", "")
    kind = message.partition(":")[0].split("\n", 1)[0]
    if message.startswith("assert ") or kind == "AssertionError":
        return "assertion", stage
    if kind in {"TimeoutError", "subprocess.TimeoutExpired", "TimeoutExpired"}:
        return "timeout", stage
    if kind in {"subprocess.CalledProcessError", "CalledProcessError"}:
        return "subprocess_exit", stage
    if kind in {"FileNotFoundError", "PermissionError", "ModuleNotFoundError", "ImportError"}:
        return "environment", stage
    if linux_hints:
        detail = failure if failure is not None else case.find("error")
        structured = detail.get("type")
        # Pytest xunit2 usually omits type. Only its exact leading "Name: " token
        # (or the entire bare name) is eligible; never search the traceback.
        token = (structured.removeprefix("builtins.") if structured is not None
                 else message.partition(": ")[0])
        return _LINUX_FAILURE_HINTS.get(token, "unknown"), stage
    return "unknown", stage


_NATIVE_ETF_BATCH_CASE = (
    "tests.test_v2_native_etf_validation::test_installed_freeze_locked_risk_and_external_etf_and_batch"
)
_NATIVE_ETF_TRACE_PROPERTY = "p424_native_etf_cli_v1"
_NATIVE_ETF_TRACE_STAGES = tuple(
    f"{strategy}_{stage}"
    for strategy in ("low_vol", "risk_parity", "external_mix")
    for stage in ("preview", "run", "freeze", "freeze_pinned", "reject_unknown_lock")
) + (
    "authorize_first", "authorize_second", "reject_tampered_lock", "history_before_use",
    "run_batch", "reuse_batch", "history_after_use", "admit", "reject_revoked_report", "reject_shadow",
)


def _unique_trace_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate diagnostic key")
    return result


def _diagnostic_property(case, name, *, passed=False):
    status = [child.tag for child in case if child.tag in ("failure", "error", "skipped")]
    allowed = ([],) if passed else (["failure"], ["error"])
    if status not in allowed:
        return None
    # Only accept the flat pytest xunit2 shape. A contradictory status or
    # nested property must never enable the optional public projection.
    if set(case.attrib) - {"classname", "name", "time"} or (case.text or "").strip():
        return None
    containers = case.findall("properties")
    if len(containers) != 1 or containers[0].attrib or (containers[0].text or "").strip():
        return None
    for child in case:
        if (child.tail or "").strip():
            return None
        if child.tag == "properties":
            continue
        if child.tag not in {"failure", "error", "system-out", "system-err"} or len(child):
            return None
        if set(child.attrib) - {"message", "type"}:
            return None
    props = []
    for prop in containers[0]:
        if (prop.tag != "property" or len(prop) or prop.text is not None or (prop.tail or "").strip()
                or set(prop.attrib) != {"name", "value"}):
            return None
        if prop.get("name") == name:
            props.append(prop.get("value"))
    if len(props) != 1:
        return None
    text = props[0]
    if not text or len(text) > 4096 or not text.isascii():
        return None
    try:
        return json.loads(text, object_pairs_hook=_unique_trace_object)
    except (ValueError, RecursionError):
        return None


NATIVE_PHASES = {"setup_init": "installation", "setup_upgrade": "installation", "setup_verify": "preflight",
                 "etf_history": "data", "etf_dataset": "data", "etf_preview": "preparation", "etf_run": "strategy",
                 "etf_resume": "readback", "etf_compare": "readback"}


def _public_native_timeout(case):
    row = _diagnostic_property(case, "native_timeout_v1")
    if type(row) is not dict or row.keys() - {"etf_stages"} != {
        "command", "budget_s", "exit", "wall_s", "cpu_s", "cmd_wall_s", "interval_cpu_s", "phase_wall_s",
    }:
        return None

    def valid(value, maximum, low=0):
        return value is None or (type(value) is int and low <= value <= maximum)

    command, exit_kind, phases = row["command"], row["exit"], row["phase_wall_s"]
    if (type(command) is not str or command not in (*NATIVE_PHASES, "unknown")
            or exit_kind not in ("timeout", "unknown")
            or (exit_kind == "unknown" and (command != "unknown"
                or any(row[k] is not None for k in ("budget_s", "cmd_wall_s", "interval_cpu_s"))))
            or not valid(row["budget_s"], RUN_TIMEOUT_SECONDS, 1) or not valid(row["wall_s"], RUN_TIMEOUT_SECONDS)
            or not valid(row["cpu_s"], RUN_TIMEOUT_SECONDS * 16)
            or not valid(row["cmd_wall_s"], RUN_TIMEOUT_SECONDS)
            or not valid(row["interval_cpu_s"], RUN_TIMEOUT_SECONDS * 16) or type(phases) is not dict
            or not phases.keys() <= set(NATIVE_PHASES.values())
            or not all(valid(v, RUN_TIMEOUT_SECONDS) for v in phases.values())):
        return None
    def exceeds(part, whole):
        return part is not None and whole is not None and part > whole

    wall, cmd_wall = row["wall_s"], row["cmd_wall_s"]
    measured = [v for v in phases.values() if v is not None]
    # These synchronous helper spans do not overlap. Each rounded category
    # and the rounded case may differ from its true value by up to 0.5s.
    if (exceeds(cmd_wall, wall) or exceeds(row["interval_cpu_s"], row["cpu_s"])
            or exceeds(cmd_wall, phases.get(NATIVE_PHASES.get(command)))
            or any(exceeds(span, wall) for span in measured)
            or (wall is not None and sum(measured) > wall + (len(measured) + 1) // 2)):
        return None
    extra = {}
    if "etf_stages" in row and command in ("etf_run", "etf_resume", "etf_compare") and exit_kind == "timeout" and row["budget_s"] is not None:
        try:
            from scripts.ci_etf_stages import public
        except ImportError:
            pass
        else:
            if stages := public(row["etf_stages"], cmd_wall):
                extra["etf_stages"] = stages
    return {**extra, "command": command, "budget_s": row["budget_s"], "exit": exit_kind, "wall_s": row["wall_s"],
            "cpu_s": row["cpu_s"], "cmd_wall_s": row["cmd_wall_s"], "interval_cpu_s": row["interval_cpu_s"],
            "phase_wall_s": {key: phases[key] for key in sorted(phases)}}


def _native_etf_failure_trace(case, cases):
    """Rebuild one known-case diagnostic; never forward arbitrary JUnit content."""
    if sum(c.get("classname", "") + "::" + c.get("name", "") == _NATIVE_ETF_BATCH_CASE for c in cases) != 1:
        return None
    rows = _diagnostic_property(case, _NATIVE_ETF_TRACE_PROPERTY)
    if type(rows) is not list or not 1 <= len(rows) <= len(_NATIVE_ETF_TRACE_STAGES):
        return None

    result = []
    for index, row in enumerate(rows):
        if type(row) is not dict or row.keys() != {"stage", "elapsed_ms", "return_code", "failure"}:
            return None
        stage, elapsed, returned, failure = (row[key] for key in ("stage", "elapsed_ms", "return_code", "failure"))
        if (stage != _NATIVE_ETF_TRACE_STAGES[index] or type(elapsed) is not int or not 0 <= elapsed <= 120_000
                or type(returned) not in (int, str, type(None)) or returned not in (None, 0, 1, 2, 3, 86, 87,
                                                                                   "signal", "other")):
            return None
        expected = 2 if stage.startswith("reject_") or stage.endswith("_reject_unknown_lock") else 0
        if index < len(rows) - 1:
            valid = returned == expected and failure == ("expected_refusal" if expected else None)
        elif failure == "unexpected_exit":
            valid = returned is not None and returned != expected
        elif failure in ("timeout", "launch_error"):
            valid = returned is None
        elif failure in ("assertion_error", "invalid_response", "other_error"):
            valid = returned in (None, expected)
        else:
            valid = failure == "postcondition_error" and returned == expected
        if not valid:
            return None
        result.append({"stage": stage, "elapsed_ms": elapsed, "return_code": returned, "failure": failure})
    return result


def completed_etf_totals(cases):
    try:
        from scripts import ci_etf_stages
    except ImportError:
        return {}  # Optional diagnostic; direct isolated-script invocations may lack the helper.
    totals = {}
    for case in cases:
        sample = _diagnostic_property(case, "etf_completed_v1", passed=True)
        for cmd, group in ci_etf_stages.completed_rows(sample).items():
            ci_etf_stages.accumulate(totals, cmd, group["commands"], group["wall_ms"], group["stages"])
    return totals


def checked_cases(report, code, lane, sdk=None):
    if not report.is_file():
        print("missing pytest report; no coverage receipt", file=sys.stderr)
        raise SystemExit(code or 1)
    try:
        cases = ET.parse(report).findall(".//testcase")
    except (OSError, ET.ParseError, LookupError, ValueError):
        print("unreadable pytest report; no coverage receipt", file=sys.stderr)
        raise SystemExit(code or 1) from None
    # Diagnostic only, across passing cases, never associated with a case identifier.
    if lane == "mac" and (summary := completed_etf_totals(cases)):
        print("etf_completed_v1=" + json.dumps(summary, separators=(",", ":")), file=sys.stderr)
    passing = []
    skipped = []
    details = []
    for case in cases:
        name = case.get("classname", "") + "::" + case.get("name", "")
        if case.find("failure") is not None or case.find("error") is not None:
            failed = hashlib.sha256(name.encode()).hexdigest()
            category, stage = failure_kind(case, linux_hints=lane in {"fast", "ml4t"})
            print(f"pytest reported a case failure or error; first_failed_id_sha256={failed}; "
                  f"category={category} stage={stage}; "
                  "no coverage receipt", file=sys.stderr)
            if code and lane == "mac" and (category, stage) == ("timeout", "call") and (hint := _public_native_timeout(case)):
                print("native_timeout_v1=" + json.dumps(hint, separators=(",", ":")), file=sys.stderr)
            if (code and lane == "mac" and name == _NATIVE_ETF_BATCH_CASE
                    and (trace := _native_etf_failure_trace(case, cases))):
                print("native_etf_cli_failure_v1=" + json.dumps(trace, separators=(",", ":")), file=sys.stderr)
            raise SystemExit(code or 1)
        skip = case.find("skipped")
        if skip is None:
            passing.append(name)
        else:
            skipped.append(name)
            details.append(skip_detail(skip))
    if code:
        raise SystemExit(code)
    if not passing:
        raise SystemExit("no passing tests")
    verify_case_ids(lane, passing, skipped, sdk=sdk, details=details)
    return cases, passing, skipped, details


def run_tests(lane, decision):
    paths = decision["selected"] if decision["execute"] == "selected" else []
    marker = "isolation" if lane == "mac" else "not isolation"
    sdk = sdk_expectation(lane, paths)
    audit = paths or (decision["selected"] if decision.get("eligible") else [])
    if audit:
        scope = expected_cases(lane, marker, audit)
    if lane == "ml4t":
        # Keep the deployed fast entry byte-identical. The explicit probe uses
        # the existing pytest passthrough so JUnit and paths are not discarded.
        workers = os.getenv("PYTEST_WORKERS", "auto")
        command = ["scripts/test.sh", "-q", "-m", marker]
        if workers != "0":
            command.extend(("-n", workers, "--dist", "worksteal"))
    else:
        command = [sys.executable, "-m", "pytest", "-m", marker, "-n", "auto",
                   "--dist", "worksteal", "-q", "--durations=25"]
        if lane == "mac":
            command.append("--maxprocesses=4")
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    if lane == "ml4t":
        env["PYTHON"] = sys.executable
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "report.xml"
        code, _ = pytest_probe([*command, f"--junitxml={report}", *paths], env, phase="run", report=report)
        cases, passing, skipped, details = checked_cases(report, code, lane, sdk)
    if audit:
        verify_mapped_cases(lane, scope, cases, subset=bool(paths))
    # A green job must exercise its distinguishing boundary, even on small PRs.
    required = {"fast": {"test_import_boundaries"}, "mac": {"test_discovery_workspace"},
                "ml4t": {"test_ml4t_research_extra", "test_ml4t_decision_runtime_extra"}}[lane]
    modules = {name.split("::")[0].split(".")[-1] for name in passing}
    if not required <= modules or any(name.split("::")[0].split(".")[-1] in required
                                      for name in skipped):
        raise SystemExit("missing or skipped required lane probes")
    if tested := os.getenv("GITHUB_SHA"):
        verify_checkout(tested, after=True)
    print(json.dumps(dict(passed=len(passing), passed_ids_sha256=digest(passing),
                          skipped=skipped, skip_details=details)), flush=True)


def check_skills():
    target = "tests/test_workspace_setup.py::test_workspace_only_registers_v2_skills_and_retro_is_opt_in"
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "skills.xml"
        code = subprocess.call([sys.executable, "-B", "-m", "pytest", "-q", target, f"--junitxml={report}"])
        checked_cases(report, code, "fast")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--extras-only", action="store_true")
    parser.add_argument("lane", choices=["route", "skills", "draft", "quick", "plan", "fast", "mac", "ml4t", "lint", "editable", "wheel"])
    args = parser.parse_args()
    lane = args.lane
    if lane == "skills":
        check_skills()
        return
    stage = {"true": "draft", "false": "ready"}.get(os.getenv("CI_DRAFT"))
    if lane == "route":
        decision = plan(stage)
        mode = decision["mode"]
        verify_checkout(decision["tested"])
        if mode in {"docs", "skills"}:
            check_docs(decision["base"], decision["changes"])
        elif mode == "quick" and (pages := [p for p in decision["changes"] if document(p)]):
            check_docs(decision["base"], pages)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"mode={mode}", file=output)
            if mode == "quick" and any("/skills/" in p for p in decision["changes"]):
                print("skills=true", file=output)
        print(json.dumps(decision, sort_keys=True))
        return
    decision = plan(stage if lane == "quick" else "draft" if lane == "draft" else None)
    if lane in {"draft", "quick"}:
        if decision["mode"] != lane:
            raise SystemExit("selected lane changed")
        lane = "fast"
    if args.extras_only:
        if lane != "ml4t":
            parser.error("--extras-only requires ml4t")
        decision = dict(decision, execute="selected", reason="required ML4T modules",
                        selected=sorted(f"tests/test_{module}.py" for module in EXTRAS))
    if lane == "plan":
        print(json.dumps(decision, sort_keys=True))
        return
    print(json.dumps({**decision, **evidence(lane)}, sort_keys=True), flush=True)
    if lane in ("fast", "mac", "ml4t"):
        run_tests(lane, decision)


if __name__ == "__main__":
    main()
