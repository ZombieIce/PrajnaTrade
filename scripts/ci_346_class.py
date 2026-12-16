"""Stop before measuring if this is not the pinned cold macOS class."""
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import ci_isolation as engine  # noqa: E402

# Reference values from the successful single arm of the preceding pilot.
# Compare actual values without changing the environment or the measurement.
EXPECTED = {
    "cpu_count": 3, "image": "20261207.0551.1", "image_os": "macos26",
    "kernel_sha256": "f1f518793f6730f1cc5bae1a56364101577c7d557ce088e12d057dcbce715f91",
    "mac_build": "25G342", "machine": "arm64", "platform": "darwin",
    "python": "3.12.10", "runner_arch": "ARM64", "runner_os": "macOS",
    "python_build_sha256": "cc81e5c96cd67f4997b4489e0cf5d7c2ca631f2b23df6d732eaeded0f75f5c62",
    "packages": "4e516235fed99eb799f8fea267ae890259cded058bd4617af260524934732c3b",
    "instrumentation": "5b6bed504304bd118a0faa1e9d5691853a4ff92a28127d4a824456aef29ab181",
    "scope": engine.HOSTED_CLAIM, "install_profile": engine.HOSTED_INSTALL,
    "command": list(engine.RUN),
}


def mismatches(actual, pinned):
    if set(actual) != engine.ID_KEYS or not pinned:
        return ["identity_schema"]
    expected = {**EXPECTED, "tested": pinned, "workflow": pinned}
    return sorted(key for key in expected if actual[key] != expected[key])


if __name__ == "__main__":
    try:
        failed = mismatches(engine.identity(False), os.environ["PINNED_SHA"])
    except (Exception, SystemExit):
        failed = ["source_or_identity"]
    if failed:
        print("Cold runner mismatch fields = " + ",".join(failed))
        raise SystemExit(1)
    print("Matched the pinned cold runner class. Full identity and coverage checks remain required.")
