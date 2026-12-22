"""Only the bundled, reviewed encoder can run under either installer."""
import hashlib
from importlib import metadata

import pyarrow as pa
import pytest
from packaging.requirements import Requirement

from prajna_core.data import etf_layout_component as component


def test_no_private_distribution():
    deps = metadata.requires("prajnatrade") or ()
    assert not any(Requirement(dep).name == "prajna-layout430" for dep in deps)
    assert hashlib.sha256(component.BINARY.read_bytes()).hexdigest() == component.EXPECTED


@pytest.mark.skipif(not component.supported_target(), reason="macOS 26 arm64 CPython 3.12")
def test_component_recovery(monkeypatch, tmp_path):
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
