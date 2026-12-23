"""Only the bundled, reviewed encoder can run under either installer."""
import hashlib
from importlib import metadata

import pyarrow as pa
import pytest
from layout_test_host import native_layout_host
from packaging.requirements import Requirement

from prajna_core.data import etf_layout_component as component


def test_no_private_distribution():
    deps = metadata.requires("prajnatrade") or ()
    assert not any(Requirement(dep).name == "prajna-layout430" for dep in deps)
    assert hashlib.sha256(component.BINARY.read_bytes()).hexdigest() == component.EXPECTED


def test_component_recovery(monkeypatch, tmp_path):
    native = native_layout_host()
    assert component.supported_target() is native
    if not native:
        monkeypatch.setattr(component.subprocess, "run", lambda *a, **kw: pytest.fail("Unexpected native encoder"))
        with pytest.raises(ValueError, match="Missing or incompatible ETF layout component"):
            component.reorder_columns(b"")
        return
    binary, _ = component.verified_component()
    with monkeypatch.context() as conflict:
        conflict.setattr(pa, "__version__", "27.0.0")
        with pytest.raises(ValueError, match="component"):
            component.verified_component()
    with monkeypatch.context() as damaged:
        target = tmp_path / "binary"
        damaged.setattr(component, "BINARY", target)
        with pytest.raises(ValueError, match="component"):
            component.verified_component()
        target.write_bytes(b"bad")
        with pytest.raises(ValueError, match="component"):
            component.verified_component()
    assert component.verified_component()[0] == binary


def test_pyarrow_marker_handles_azure_and_darwin():
    deps = [Requirement(dep) for dep in metadata.requires("prajnatrade") or ()]
    arrow = [req for req in deps if req.name == "pyarrow"]
    for system, machine, release, version, pinned in (
        ("linux", "x86_64", "7.0.0-1024-azure", "3.12.9", False),
        ("darwin", "arm64", "25.0.0", "3.12.9", True),
        ("darwin", "arm64", "24.0.0", "3.12.9", True),
        ("darwin", "x86_64", "25.0.0", "3.12.9", False),
        ("darwin", "arm64", "25.0.0", "3.13.1", False),
    ):
        env = dict(sys_platform=system, platform_machine=machine, platform_release=release,
                   python_full_version=version, platform_python_implementation="CPython")
        active = {str(req.specifier) for req in arrow if not req.marker or req.marker.evaluate(env)}
        assert active == ({">=20", "==26.0.1"} if pinned else {">=20"})
    assert all("platform_release" not in str(req.marker) for req in arrow)


def test_older_darwin_cannot_enable_writer(monkeypatch):
    monkeypatch.setattr(component.platform, "release", lambda: "24.0.0")
    assert not component.supported_target()
    with pytest.raises(ValueError, match="component"):
        component.verified_component()
