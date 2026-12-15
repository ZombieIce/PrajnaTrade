"""Disposable fixture only. Never integrate this harness."""
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import ci  # noqa: E402

ci.INTEGRATION = "codex/ci327-accept-1215"
if os.environ.get("GITHUB_BASE_REF") != ci.INTEGRATION:
    raise SystemExit("wrong rehearsal base")
if sys.argv[-1] == "--cold":
    sys.argv.pop()
    ci.ENABLE_L1 = True
    if not ci.plan()["eligible"]:
        raise SystemExit("not an eligible cold comparison")
ci.main()
