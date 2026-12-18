"""Prove the closed installed-runtime check without changing installed package files."""

import importlib
import sys
from types import ModuleType

import pytest

from prajna_core.registry import compute


def test_runtime_rejects_loaded_shadow_and_unrecorded_executable(tmp_path, monkeypatch):
    package = tmp_path / "p430_runtime_fixture"
    package.mkdir()
    entry = package / "__init__.py"
    entry.write_text("MARKER = 'installed'\n")
    payload = {"p430_runtime_fixture/__init__.py": entry}
    monkeypatch.syspath_prepend(str(tmp_path))
    compute._check_runtime_imports(payload)

    extra = package / "new_unrecorded_source.py"
    extra.write_text("MARKER = 'unrecorded'\n")
    with pytest.raises(ValueError, match="unrecorded executable"):
        compute._check_runtime_imports(payload)
    extra.unlink()

    runtime = importlib.import_module(package.name)
    for operation, rejected in (
        ("loaded originated outside", "loaded ETF runtime does not match"),
        ("source package search path changed", "loaded ETF runtime search path"),
    ):
        with monkeypatch.context() as scope:
            if operation == "loaded originated outside":
                shadow = ModuleType(package.name + ".nested")
                shadow.__file__ = str(tmp_path / "not_in_wheel.py")
                scope.setitem(sys.modules, shadow.__name__, shadow)
            else:
                scope.setattr(runtime, "__path__", [str(tmp_path)])
            with pytest.raises(ValueError, match=rejected):
                compute._check_runtime_imports(payload)
    sys.modules.pop(package.name)
