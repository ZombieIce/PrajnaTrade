"""Published Standard selection keeps stock and ETF proof distinct; no provider."""

import json
from hashlib import sha256

import pytest
from cli_helpers import data_report, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
EXAMPLES = repo_root() / "examples"


def _capture(root, name, packet):
    path = root / name
    path.write_text(json.dumps(packet))
    return path, sha256(path.read_bytes()).hexdigest()


def _stock(root, capsys, days):
    def table(fields, rows):
        return {"fields": fields.split(","), "rows": rows, "error_code": "0"}

    packet = {
        "calendar": table("calendar_date,is_trading_day", [[d, "1"] for d in days]),
        "directory": table("code,code_name,ipoDate,outDate,type,status",
                           [["sh.600083", "Synthetic", "2010-01-05", "", "1", "1"]]),
        "bars": {day: table(
            "date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,"
            "pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST",
            [[day, "sh.600083", "10", "11", "8", "9", "9", "100", "950", "3", "0.25", "1",
              "", "", "", "", "", "0"]],
        ) for day in days},
    }
    raw, fingerprint = _capture(root, "stock-" + days[0], packet)
    args = ("init-packs", "--source", "synthetic-baostock-sdk", "--market", "cn_main_board", "--pack", "daily",
            "--start", days[0], "--end", days[-1], "--synthetic-sha256", fingerprint)
    plan = data_report(root, capsys, *args, "--preview")
    report = data_report(root, capsys, *args, "--execute", "--synthetic-sdk", raw,
                         "--archive-reference", "fixture-v1", "--confirm-private-archive", plan["plan_id"])
    raw.unlink()
    ref_args = ("init-packs", "--profile", "standard", "--daily-collection", report["collection_id"])
    preview = data_report(root, capsys, *ref_args, "--preview")
    return data_report(root, capsys, *ref_args, "--execute", "--confirm-private-archive", preview["plan_id"], code=3)


def _prices(root, capsys, symbols, *, lack=None, retained=True):
    packet = json.loads((EXAMPLES / "sdk-daily-synthetic.json").read_bytes())
    for key in ("directory", "bars"):
        packet[key] = {name: table for name, table in packet[key].items() if name.split(".")[1] in symbols}
    if lack is not None:
        packet["bars"]["sh." + lack]["rows"].pop(0)
    raw, fingerprint = _capture(root, "etf-" + "-".join(symbols), packet)
    selection = tuple(arg for symbol in symbols for arg in ("--symbol", symbol))
    args = ("minimal-etf", *selection, "--start", "2024-04-29", "--end", "2024-04-30",
            "--synthetic-sha256", fingerprint)
    preview = data_report(root, capsys, *args, "--preview")
    grant = ("--archive-reference", "fixture-v1", "--confirm-private-archive", preview["plan_id"]) if retained else ()
    report = data_report(root, capsys, *args, "--execute", "--synthetic-sdk", raw, *grant, code=0 if retained else 3)
    raw.unlink()
    return report


def _selection(stock, etf_symbols, etf_versions):
    return ("init-packs", "--profile", "standard", "--stock-reference", stock, "--etf-symbols", *etf_symbols,
            *(("--etf-price-versions", *etf_versions) if etf_versions else ()))


def _publish(root, capsys, args):
    before = data_report(root, capsys, "storage", "space")["snapshot_sha256"]
    plan = data_report(root, capsys, *args, "--preview")
    assert plan["status"] == "planned" and plan["estimate"]["requests"] == 0
    assert data_report(root, capsys, "storage", "space")["snapshot_sha256"] == before
    for token in ((), ("--confirm-private-archive", "1" * 64)):
        data_report(root, capsys, *args, "--execute", *token, code=2)
    assert data_report(root, capsys, "storage", "space")["snapshot_sha256"] == before
    return data_report(root, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"], code=3)


def test_stock_and_etf_plan_pins_scope_coverage_and_replay(tmp_path, capsys):
    stock = _stock(tmp_path, capsys, ["2024-04-29", "2024-04-30"])
    etf = _prices(tmp_path, capsys, ["511260", "513300"], lack="513300")
    args = _selection(stock["standard_version"], ["518880", "513300", "511260"], [etf["version_id"]])
    publication = _publish(tmp_path, capsys, args)
    assert publication["status"] == "partial" and publication["requests"] == 0
    assert publication["data_kind"] == "synthetic"
    assert not publication["profile_complete"] and not publication["decision_ready"]
    assert not publication["formal_validation_eligible"] and publication["reliable_start"] is None
    assert publication["plan"]["stock"]["version"] == stock["standard_version"]
    assert publication["plan"]["etf_symbols"] == ["511260", "513300", "518880"]
    assert publication["plan"]["missing_etf_symbols"] == ["518880"]
    assert "events" in publication["missing_components"] and "report" in publication["missing_components"]
    etf_item, = publication["plan"]["etf_prices"]
    assert etf_item["version_id"] == etf["version_id"]
    assert etf_item["license"] == etf["license"] and etf_item["source"] == etf["source"]
    assert etf_item["securities"]["513300"]["missing_dates"] == ["2024-04-29"]
    assert etf_item["securities"]["511260"]["missing_dates"] == []
    assert etf_item["uncovered_intervals"] == []
    identity = publication["selected_standard_version"]
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    assert data_report(tmp_path, capsys, "init-packs", "--selected-standard-version", identity,
                       "--offline", code=3) == publication
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
    data_report(tmp_path, capsys, "build-daily", "--version", identity, "--symbols", "511260", "--fields", "close",
                "--start", "2024-04-29", "--end", "2024-04-30", "--as-of", "2024-04-30T19:00:00+08:00", code=2)


def test_source_window_is_not_inferred_from_hole_or_latest_local_version(tmp_path, capsys):
    dates = (["2024-04-26"], ["2024-04-29", "2024-04-30"])
    older, current = [_stock(tmp_path, capsys, days)["standard_version"] for days in dates]
    base = ("init-packs", "--profile", "standard", "--standard-windows", current, older)
    plan = data_report(tmp_path, capsys, *base, "--preview")
    history = data_report(tmp_path, capsys, *base, "--execute", "--confirm-private-archive", plan["plan_id"], code=3)
    first = _prices(tmp_path, capsys, ["511260"])
    second = _prices(tmp_path, capsys, ["513300"])
    versions = [first["version_id"], second["version_id"]]
    symbols = ["511260", "513300"]
    args = _selection(history["history_version"], symbols[::-1], versions[::-1])
    candidate = data_report(tmp_path, capsys, *args, "--preview")
    assert candidate == data_report(tmp_path, capsys, *_selection(history["history_version"], symbols, versions),
                                    "--preview")
    assert candidate["plan"]["stock"]["uncovered_intervals"] == [{"start": "2024-04-27", "end": "2024-04-28"}]
    for item in candidate["plan"]["etf_prices"]:
        assert item["uncovered_intervals"] == [{"start": "2024-04-26", "end": "2024-04-28"}]
    inactive = _prices(tmp_path, capsys, ["518880"], retained=False)
    assert inactive["reason"] == "archive_permission_required" and "version_id" not in inactive
    assert candidate == data_report(tmp_path, capsys, *args, "--preview")


def test_no_partial_publication_from_wrong_refs_or_scope(tmp_path, capsys):
    stock = _stock(tmp_path, capsys, ["2024-04-29", "2024-04-30"])
    current = _prices(tmp_path, capsys, ["511260"])
    peers = _prices(tmp_path, capsys, ["511260", "513300"])
    sym = ["511260"]
    pinn = stock["standard_version"]
    versions = [current["version_id"]]
    local = EXAMPLES / "minimal-etf-synthetic.json"
    unbound = data_report(tmp_path, capsys, "minimal-etf", "--symbol", "511260", "--symbol", "513300", "--symbol", "518880",
                          "--file", local, "--sha256", sha256(local.read_bytes()).hexdigest())
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    for args in (
        _selection("0" * 64, sym, versions),
        _selection(pinn, sym, [unbound["version_id"]]),
        _selection(pinn, sym, [peers["version_id"]]),   # version includes an unrequested ETF
        _selection(pinn, sym, versions * 2),
        _selection(pinn, sym * 2, versions),
        _selection(pinn, ["511260", "513300"], [*versions, peers["version_id"]]),  # same fund claimed twice
    ):
        data_report(tmp_path, capsys, *args, "--preview", code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before


def test_missing_exact_etf_or_stock_dependency_never_falls_back(tmp_path, capsys):
    stock = _stock(tmp_path, capsys, ["2024-04-29", "2024-04-30"])
    name = stock["standard_version"]
    etf = _prices(tmp_path, capsys, ["511260"])
    args = _selection(name, ["511260"], [etf["version_id"]])
    selected = _publish(tmp_path, capsys, args)
    reopen = ("init-packs", "--selected-standard-version", selected["selected_standard_version"], "--offline")
    lake = tmp_path / "PrajnaData" / "market_data"
    for family, key in (("pack_receipts", name), ("daily_sources", etf["capture_sha256"])):
        item = lake / family / key[:2] / key
        content = item.read_bytes()
        item.unlink()
        data_report(tmp_path, capsys, *reopen, code=2)
        data_report(tmp_path, capsys, *args, "--preview", code=2)
        assert not item.exists()
        item.write_bytes(content)
    assert data_report(tmp_path, capsys, *reopen, code=3) == selected


def test_no_supplied_etf_prices_keeps_explicit_gaps_without_requesting_data(tmp_path, capsys, monkeypatch):
    from prajna_core.data import acquisition
    from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt
    from prajna_core.data.standard_selection import read_selected_standard
    from prajna_core.workspace.roots import resolve_workspace

    stock = _stock(tmp_path, capsys, ["2024-04-29", "2024-04-30"])
    roots = resolve_workspace(tmp_path)

    def unreachable(*_args, **_kwargs):
        pytest.fail("A reference operation may never call a source worker")

    monkeypatch.setattr(acquisition, "collect_sdk", unreachable)
    selection = _selection(stock["standard_version"], ["511260"], [])
    result = _publish(tmp_path, capsys, selection)
    assert result["plan"]["etf_prices"] == []
    assert result["plan"]["missing_etf_symbols"] == ["511260"]
    assert "etf" in result["missing_components"] and not result["cross_asset_calendar_verified"]
    selected = result["selected_standard_version"]
    with pytest.raises(ValueError, match="partial inventory"):
        read_selected_standard(roots, selected)
    assert read_selected_standard(roots, selected, allow_partial=True) == result

    man = read_pack_receipt(roots.data, selected)
    man["decision_ready"] = True
    forged = archive_pack_receipt(roots.data, man)
    data_report(tmp_path, capsys, "init-packs", "--selected-standard-version", forged, "--offline", code=2)


def test_selected_scope_and_legacy_update_inputs_are_never_silently_mixed(tmp_path, capsys):
    stock = _stock(tmp_path, capsys, ["2024-04-30"])
    price = _prices(tmp_path, capsys, ["511260"])
    args = _selection(stock["standard_version"], ["511260"], [price["version_id"]])
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    invalid = data_report(tmp_path, capsys, *args, "--preview", code=2)
    assert "within the stock reference span" in invalid["error"]
    args = _selection(stock["standard_version"], ["511260"], [])
    for flag in (
        ("--resume-history", "1" * 64),
        ("--collector-port", "10042"),
        ("--archive-reference", "fixture-v1"),
        ("--share-event-versions", "1" * 64),
    ):
        data_report(tmp_path, capsys, *args, "--preview", *flag, code=2)
    catalog = EXAMPLES / "init-packs/synthetic.json"
    data_report(tmp_path, capsys, "init-packs", "--catalog", catalog, "--etf-symbols", "511260", "--preview", code=2)
    data_report(tmp_path, capsys, "init-packs", "--catalog", catalog, "--profile", "full", "--preview")
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
