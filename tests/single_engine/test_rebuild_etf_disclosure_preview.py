"""Preview is not a run, an issuer approval, or access to report bodies."""

import pytest
from test_rebuild_etf_income_window import DAYS, intake

from prajna.app import execute


def test_read_only_etf_preview_checks_scope_and_unknown(tmp_path):
    workspace, account = tmp_path / "work", tmp_path / "unused-account"
    workspace.mkdir()
    intake(workspace, unknown=True, pricing="income_trial", archive=True)
    # No evidence price body may be required; unknown is never displayed as zero.
    for body in (workspace / "PrajnaData").rglob("*.parquet"):
        if body.parent.name == "etf_prices":
            body.rename(body.with_suffix(".unavailable"))
    opts = dict(preview=True, etf_workspace=workspace, start=DAYS[3], end=DAYS[-1])
    receipt = execute(account, "cash", **opts)
    assert receipt["development"] == DAYS[3:] and receipt["warmup"] == DAYS[2:3]
    assert receipt["coverage"] == {"510300": "unknown", "510500": "unknown"}
    assert receipt["scope"] == "development" and receipt["data_kind"] == "synthetic"
    assert receipt["pricing"] == "income_trial" and not receipt["price_limits_simulated"]
    assert not account.exists()
    for override in (dict(end=DAYS[3]), dict(start="2020-01-01"), dict(mode="shadow"),
                     dict(symbols=["999999"]), dict(period=0), dict(parameters=["bad"])):
        with pytest.raises((ValueError, PermissionError)):
            execute(account, "cash", **(opts | override))
    assert not account.exists()


def test_preview_never_prepares_unpublished_named_plan(tmp_path):
    workspace, account = tmp_path / "work", tmp_path / "unused-account"
    workspace.mkdir()
    intake(workspace, pricing="income_trial", archive=False)
    with pytest.raises(FileNotFoundError):
        execute(account, "cash", preview=True, etf_workspace=workspace)
    assert not (workspace / "PrajnaData").exists()
    assert not (workspace / ".prajna" / "price-windows").exists()
    assert not account.exists()
