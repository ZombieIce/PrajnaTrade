"""Multiple frozen comparisons are a board view, never a batch write."""
import sys

import pytest

from prajna import app
from prajna.shadow import dashboard


def test_named_pair_board_routes_all_accounts(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(dashboard, "open_board", lambda root, names, paired: calls.append((root, names, paired)))
    argv = ["prajna-discovery", "--root", str(tmp_path), "board", "a", "--mode", "shadow",
            "--paired-with", "r", "--also", "b", "s"]
    monkeypatch.setattr(sys, "argv", argv)
    app.main()
    assert calls == [(tmp_path, ["a", "r", "b", "s"], True)]
    for operation, extra in [("board", ["b"]), ("board", ["r", "b"]),
                             ("after-close", ["b", "s", "--day", "2025-01-02"]),
                             ("advance", ["b", "s", "--day", "2025-01-02", "--phase", "close"]),
                             ("start-shadow", ["b", "s"]), ("run", ["b", "s"])]:
        argv[3] = operation
        argv[10:] = extra
        with pytest.raises(SystemExit) as error:
            app.main()
        assert error.value.code == 2
    assert len(calls) == 1


def test_estimate_requires_specific_shadow_board(monkeypatch, tmp_path, capsys):
    import json

    calls = []
    def valuation(root, names, **options):
        calls.append((root, names, options))
        return {"ok": True}
    monkeypatch.setattr(dashboard, "valuation", valuation, raising=False)
    argv = ["prajna-discovery", "--root", str(tmp_path), "board", "a", "--mode", "shadow",
            "--estimate", "--etf-workspace", str(tmp_path / "ws")]
    monkeypatch.setattr(sys, "argv", argv)
    app.main()
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert calls == [(tmp_path, ["a"], {"paired":False, "etf_workspace":tmp_path / "ws"})]
    for args in (argv[:8], argv + ["--stock-workspace", str(tmp_path/"two")],
                 [*argv[:3], "run", *argv[4:]],
                 [*argv[:6], "discovery", *argv[7:]]):
        monkeypatch.setattr(sys, "argv", args)
        with pytest.raises(SystemExit) as error:
            app.main()
        assert error.value.code == 2
    assert len(calls) == 1
