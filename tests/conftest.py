"""Opt-in isolation for operator CLI tests."""

import pytest


@pytest.fixture
def isolated_market_roots(monkeypatch):
    # Clear before in-process calls and before cli_env builds any child environment.
    # Tests can still set explicit per-call overrides under their own tmp_path.
    for name in ("PRAJNA_WORKSPACE_DIR", "PRAJNA_STRATEGIES_DIR", "PRAJNA_DATA_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def factor(tmp_path, capsys, isolated_market_roots):
    import json

    from prajna_core.factor.cli import main

    def invoke(action, *args, code=0):
        status = main([action, "--workspace", str(tmp_path), *args])
        result = capsys.readouterr()
        assert status == code, result.out or result.err
        return json.loads(result.out)

    return invoke
