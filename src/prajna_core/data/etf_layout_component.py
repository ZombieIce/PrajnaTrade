"""Digest-pinned package data. Never resolve an encoder by name or through PATH."""
import platform
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

BINARY = Path(__file__).with_name("layout430-macos26-arm64.bin")
EXPECTED = "7c0208f3bd21ea7bc41a34fcbb21d131ff0717dd36ff690639fc7cf292629f37"


def supported_target():
    return (sys.platform == "darwin" and platform.machine() == "arm64"
            and sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 12)
            and int(platform.release().split(".")[0]) >= 25)


def verified_component():
    import pyarrow as pa

    error = "Missing or incompatible ETF layout component. Restore the matching installation."
    if not supported_target() or pa.__version__ != "26.0.1" or pa.cpp_version != "26.0.1":
        raise ValueError(error)
    arrow = Path(pa.__file__).resolve().parent
    if not all((arrow / f"lib{name}.2600.dylib").is_file() for name in ("parquet", "arrow")):
        raise ValueError(error)
    try:
        if BINARY.is_symlink() or not BINARY.is_file():
            raise ValueError(error)
        binary = BINARY.read_bytes()
    except OSError as exc:
        raise ValueError(error) from exc
    if sha256(binary).hexdigest() != EXPECTED:
        raise ValueError(error)
    return binary, arrow


def reorder_columns(raw):
    """Run the verified bytes with the active interpreter's exact Arrow directory."""
    binary, arrow = verified_component()
    try:
        with TemporaryDirectory(prefix="prajna-layout-") as root:
            tool = Path(root) / "bin" / "layout430"
            tool.parent.mkdir(mode=0o700)
            (Path(root) / "pyarrow").symlink_to(arrow, target_is_directory=True)
            tool.write_bytes(binary)
            tool.chmod(0o500)
            return subprocess.run([tool], input=raw, capture_output=True, check=True,
                                  env={}, timeout=60).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("ETF layout component failed. Verify the managed installation.") from exc
