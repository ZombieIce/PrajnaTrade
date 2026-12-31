"""Public source trees cannot double as strategy workspaces."""
import pytest

from prajna.registry.packages import strategies_root


def test_reject_strategy_inside_public_checkout(tmp_path):
    (tmp_path / "pyproject.toml").touch()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "prajna").mkdir()
    strategies = tmp_path / "strategies"
    strategies.mkdir()
    with pytest.raises(ValueError, match="outside"):
        strategies_root(strategies)


def test_board_routes_only_explicit_shadow(monkeypatch, tmp_path):
    import sys

    from prajna import app
    from prajna.shadow import dashboard

    seen = []
    monkeypatch.setattr(dashboard, "open_board", lambda root, names, paired: seen.append((root, names, paired)))
    argv = ["prajna-discovery", "--root", str(tmp_path), "board", "a", "--paired-with", "b"]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit):
        app.main()
    argv.extend(["--mode", "shadow"])
    app.main()
    assert seen == [(tmp_path, ["a", "b"], True)]
