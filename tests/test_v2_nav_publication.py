"""NAV publication uses a native exact ETF handoff, never an inferred price."""
import json
from hashlib import sha256

import pytest
from cli_helpers import data_report, repo_root

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
EXAMPLES = repo_root() / "examples"


@pytest.fixture
def price(tmp_path, capsys):
    packet = json.loads((EXAMPLES / "sdk-daily-synthetic.json").read_bytes())
    packet["bars"]["sh.513300"]["rows"].pop(0)
    raw = tmp_path / "sdk"
    raw.write_text(json.dumps(packet))
    args = ("minimal-etf", "--symbol", "511260", "--symbol", "513300", "--symbol", "518880",
            "--start", "2024-04-29", "--end", "2024-04-30", "--synthetic-sha256",
            sha256(raw.read_bytes()).hexdigest())
    plan = data_report(tmp_path, capsys, *args, "--preview")
    report = data_report(tmp_path, capsys, *args, "--execute", "--synthetic-sdk", raw,
                         "--archive-reference", "fixture-v1", "--confirm-private-archive", plan["plan_id"])
    raw.unlink()
    return report


@pytest.fixture
def nav():
    packet = json.loads((EXAMPLES / "init-packs/nav.json").read_bytes())
    packet["calendar"] = {d: ["SSE", "SZSE"] for d in ("2024-04-29", "2024-04-30")}
    packet["securities"]["513300"]["listing"] = "2020-01-06"
    packet["observations"][0].update(date="2024-04-29", available_at="2024-04-29T18:00:00+08:00")
    packet["collected_at"] = "2024-05-02T18:00:00+08:00"
    return packet


def _pins(root, packet, version):
    file = root / "nav"
    file.write_text(json.dumps(packet))
    return ("init-packs", "--pack", "nav", "--local-etf-nav", file, "--directory-version", version,
            "--input-source", packet["source"], "--expect-data-kind", packet["data_kind"],
            "--archive-reference", packet["license"]["reference"], "--sha256", sha256(file.read_bytes()).hexdigest())


def _publish(root, capsys, opts):
    plan = data_report(root, capsys, *opts, "--preview")
    assert plan["status"] == "planned" and plan["estimate"]["requests"] == 0
    return data_report(root, capsys, *opts, "--execute", "--confirm-private-archive", plan["plan_id"], code=3)


def test_nav_evidence_is_review_only_and_does_not_fill_or_replace_prices(tmp_path, capsys, nav, price):
    opts = _pins(tmp_path, nav, price["version_id"])
    publication = _publish(tmp_path, capsys, opts)
    assert publication["status"] == "partial" and publication["source_assurance"] == "declaration_only"
    assert publication["price"]["version_id"] == price["version_id"]
    assert publication["nav_missing_dates"] == ["2024-04-30"]
    assert publication["price"]["missing_dates"] == ["2024-04-29"]
    assert publication["first_observation"] == publication["available_through"] == "2024-04-29"
    assert not publication["profile_complete"] and not publication["decision_ready"]
    assert not publication["formal_validation_eligible"] and publication["reliable_start"] is None
    assert publication["units"] == {"etf_nav": "CNY/unit"} and "1.001" not in str(publication)
    version = publication["nav_version"]
    (tmp_path / "nav").unlink()  # Underlying original remains verified, not the external file.
    assert data_report(tmp_path, capsys, "init-packs", "--pack", "nav", "--nav-version",
                       version, "--offline", code=3) == publication
    diagnose = ("diagnose", "--nav-version", version, "--fields", "etf_nav")
    assert data_report(tmp_path, capsys, *diagnose, "--purpose", "review")["publication"] == publication
    data_report(tmp_path, capsys, *diagnose, "--purpose", "decision", code=2)


def test_nav_price_binding_revocation_is_not_fixed_by_other_versions(tmp_path, capsys, nav, price):
    unbound = EXAMPLES / "minimal-etf-synthetic.json"
    local = data_report(tmp_path, capsys, "minimal-etf", "--symbol", "511260", "--symbol", "513300",
                        "--symbol", "518880", "--file", unbound, "--sha256", sha256(unbound.read_bytes()).hexdigest())
    data_report(tmp_path, capsys, *_pins(tmp_path, nav, local["version_id"]), "--preview", code=2)
    opts = _pins(tmp_path, nav, price["version_id"])
    publication = _publish(tmp_path, capsys, opts)
    reopen = ("init-packs", "--pack", "nav", "--nav-version", publication["nav_version"], "--offline")
    copy = tmp_path / "copy"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", copy)
    lake = tmp_path / "PrajnaData" / "market_data"
    for type_, key in (("daily_sources", price["capture_sha256"]), ("universe_sources", publication["nav_sha256"]),
                       ("pack_receipts", publication["approval_id"])):
        pinned = lake / type_ / key[:2] / key
        original = pinned.read_bytes()
        pinned.unlink()
        data_report(tmp_path, capsys, *reopen, code=2)
        data_report(tmp_path, capsys, "storage", "space", code=2)
        assert data_report(tmp_path, capsys, *reopen, "--data-root", copy, code=3) == publication
        assert not pinned.exists()
        pinned.write_bytes(original)
    assert data_report(tmp_path, capsys, *reopen, code=3) == publication


@pytest.mark.parametrize("case", [
    "issuer_date", "available_in_future", "identity", "outside_calendar", "closed_exchange", "wrong_security",
    "unit", "zero", "duplicate", "kind", "source",
])
def test_invalid_nav_never_leaves_a_receipt_or_relabels_prices(tmp_path, capsys, nav, price, case):
    row = nav["observations"][0]
    if case == "issuer_date":
        row["available_at"] = "2024-04-28T18:00:00+08:00"
    elif case == "available_in_future":
        row["available_at"] = "2024-05-06T18:00:00+08:00"
    elif case == "identity":
        nav["securities"]["513300"]["listing"] = "2020-01-07"
    elif case == "outside_calendar":
        nav["calendar"]["2024-05-01"] = []
    elif case == "closed_exchange":
        nav["calendar"]["2024-04-30"] = ["SZSE"]
    elif case == "wrong_security":
        nav["securities"]["510300"] = nav["securities"].pop("513300")
        row["symbol"] = "510300"
    elif case == "unit":
        nav["units"]["etf_nav"] = "CNY"
    elif case == "zero":
        row["value"] = "0"
    elif case == "duplicate":
        nav["observations"].append(row.copy())
    elif case == "kind":
        nav["data_kind"] = "replay"
        nav["license"]["reference"] = "replay-license"
    else:
        nav["source"] = "quarantined"
    before = data_report(tmp_path, capsys, "storage", "space")
    result = data_report(tmp_path, capsys, *_pins(tmp_path, nav, price["version_id"]), "--preview", code=2)
    assert result["status"] == "error" and "nav_version" not in result
    assert data_report(tmp_path, capsys, "storage", "space") == before


def test_interrupted_nav_never_creates_a_committed_version(tmp_path, capsys, nav, price, monkeypatch):
    from prajna_core.adapters import legacy_v1
    from prajna_core.contracts.schema import digest
    from prajna_core.data.nav_publication import read_nav_publication
    from prajna_core.workspace.roots import resolve_workspace

    opts = _pins(tmp_path, nav, price["version_id"])
    plan = data_report(tmp_path, capsys, *opts, "--preview")
    execute = ("--execute", "--confirm-private-archive", plan["plan_id"])
    original = legacy_v1.archive_raw
    attempted = []

    def refuse_final(lake, payload, key):
        if key.startswith("pack_receipts/") and json.loads(payload)["scope"] == "nav_publication_v1":
            attempted.append(digest(json.loads(payload)))
            raise OSError("Synthetic NAV commit interruption")
        return original(lake, payload, key)

    monkeypatch.setattr(legacy_v1, "archive_raw", refuse_final)
    data_report(tmp_path, capsys, *opts, *execute, code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["pending_nav_plans"] == [plan["plan_id"]]
    version, = attempted
    reopen = ("init-packs", "--pack", "nav", "--nav-version", version, "--offline")
    data_report(tmp_path, capsys, *reopen, code=2)
    data_report(tmp_path, capsys, "diagnose", "--nav-version", version, "--purpose", "review", code=2)
    monkeypatch.setattr(legacy_v1, "archive_raw", original)
    committed = data_report(tmp_path, capsys, *opts, *execute, code=3)
    assert committed["nav_version"] == version == data_report(tmp_path, capsys, *reopen, code=3)["nav_version"]
    assert not data_report(tmp_path, capsys, "storage", "space")["pending_nav_plans"]
    with pytest.raises(ValueError, match="explicit review"):
        read_nav_publication(resolve_workspace(tmp_path), version)


def test_exact_nav_binding_and_legacy_nav_stay_distinct(tmp_path, capsys, nav, price):
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    opts = _pins(tmp_path, nav, price["version_id"])
    plan = data_report(tmp_path, capsys, *opts, "--preview")
    for flags in (
        ("--execute",), ("--execute", "--confirm-private-archive", "1" * 64),
        ("--offline",), ("--preview", "--share-report-versions", price["version_id"]),
        ("--preview", "--resume-history", price["version_id"]),
    ):
        data_report(tmp_path, capsys, *opts, *flags, code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
    legacy = data_report(tmp_path, capsys, "init-packs", "--pack", "nav",
                         "--catalog", EXAMPLES / "init-packs/synthetic.json")
    old = legacy["packs"]["nav"][0]["version_id"]
    report = _publish(tmp_path, capsys, opts)
    assert old != report["nav_version"]
    data_report(tmp_path, capsys, "init-packs", "--pack", "nav", "--nav-version", old, "--offline", code=2)
    decision = data_report(tmp_path, capsys, "diagnose", "--version", old, "--symbols", "513300",
                           "--fields", "etf_nav", "--purpose", "decision")
    assert decision["symbols"]["513300"]["etf_nav"]["reason"] == "reported_snapshot_only"


@pytest.mark.parametrize("day, price_gaps", [("2024-04-29", ["2024-04-29"]), ("2024-04-30", [])])
def test_nav_gap_counts_use_only_the_packet_subinterval(tmp_path, capsys, nav, price, day, price_gaps):
    nav["calendar"] = {day: ["SSE", "SZSE"]}
    nav["observations"][0].update(date=day, available_at=f"{day}T18:00:00+08:00")
    report = _publish(tmp_path, capsys, _pins(tmp_path, nav, price["version_id"]))
    exact = {"start": day, "end": day}
    assert report["interval"] == exact
    assert report["nav_missing_dates"] == [] and report["price"]["missing_dates"] == price_gaps
    assert report["price"]["gap_interval"] == exact
    assert report["price"]["acquisition_interval"] == {"start": "2024-04-29", "end": "2024-04-30"}


@pytest.mark.parametrize("available, expected", [
    ("2024-04-29T14:59:59+08:00", None),
    ("2024-04-29T06:59:59Z", None),
    ("2024-04-29T15:00:00+08:00", "2024-04-29T15:00:00+08:00"),
    ("2024-04-29T07:00:00Z", "2024-04-29T15:00:00+08:00"),
    ("2024-04-28T23:00:00-08:00", "2024-04-29T15:00:00+08:00"),
    ("2024-04-29T07:00:01Z", "2024-04-29T15:00:01+08:00"),
])
def test_final_nav_declared_clock_cannot_predate_shanghai_close(tmp_path, capsys, nav, price, available, expected):
    nav["observations"][0]["available_at"] = available
    opts = _pins(tmp_path, nav, price["version_id"])
    before = data_report(tmp_path, capsys, "storage", "space")
    result = data_report(tmp_path, capsys, *opts, "--preview", code=2 if expected is None else 0)
    if expected is not None:
        assert result["latest_declared_availability"] == expected and result["declared_clocks_only"]
        assert not result["decision_ready"]
    assert data_report(tmp_path, capsys, "storage", "space") == before


def test_nav_filing_and_action_reopen_independently_in_one_lake(tmp_path, capsys, nav, price, monkeypatch):
    from prajna_core.adapters import legacy_v1

    bars = EXAMPLES / "actions-bars-synthetic.json"
    directory = data_report(tmp_path, capsys, "import-daily", "--file", bars,
                            "--sha256", sha256(bars.read_bytes()).hexdigest())["version_id"]
    typed = {}
    for pack, option, file, extra in (
        ("financial", "local-filings", "financials-synthetic.json", ()),
        ("actions", "local-actions", "actions-synthetic.json", ("--directory-version", directory)),
    ):
        path = EXAMPLES / file
        packet = json.loads(path.read_bytes())
        flags = ("init-packs", "--pack", pack, f"--{option}", path, "--input-source", packet["source"],
                 "--expect-data-kind", packet["data_kind"], "--archive-reference", packet["license"]["reference"],
                 "--sha256", sha256(path.read_bytes()).hexdigest(), *extra)
        preview = data_report(tmp_path, capsys, *flags, "--preview")
        version = data_report(tmp_path, capsys, *flags, "--execute", "--confirm-private-archive", preview["plan_id"])
        family = "filing" if pack == "financial" else "action"
        assert not version["decision_ready"] and version["source_assurance"] == "declaration_only"
        typed[family] = (version, ("init-packs", "--pack", pack, f"--{family}-version",
                                   version[f"{family}_version"], "--offline"))
    nav_args = _pins(tmp_path, nav, price["version_id"])
    preview = data_report(tmp_path, capsys, *nav_args, "--preview")
    execute = (*nav_args, "--execute", "--confirm-private-archive", preview["plan_id"])
    archive = legacy_v1.archive_raw

    def interrupt(lake, raw, path):
        if path.startswith("pack_receipts/") and json.loads(raw).get("scope") == "nav_publication_v1":
            raise OSError("Synthetic NAV interruption before final receipt")
        return archive(lake, raw, path)

    with monkeypatch.context() as patch:
        patch.setattr(legacy_v1, "archive_raw", interrupt)
        data_report(tmp_path, capsys, *execute, code=2)
    pending = data_report(tmp_path, capsys, "storage", "space")
    assert pending["pending_nav_plans"] == [preview["plan_id"]]
    assert pending["pending_action_plans"] == pending["pending_filing_plans"] == []
    for result, read in typed.values():
        assert data_report(tmp_path, capsys, *read) == result
    approved = data_report(tmp_path, capsys, *execute, code=3)
    assert not approved["decision_ready"] and not approved["profile_complete"]
    version = approved["nav_version"]
    nav_read = ("init-packs", "--pack", "nav", "--nav-version", version, "--offline")
    assert data_report(tmp_path, capsys, *nav_read, code=3) == approved
    for family, (result, _) in typed.items():
        data_report(tmp_path, capsys, "diagnose", f"--{family}-version", version, "--purpose", "review", code=2)
        data_report(tmp_path, capsys, "diagnose", "--nav-version", result[f"{family}_version"],
                    "--purpose", "review", code=2)
    copy = tmp_path / "migration"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", copy)
    key = approved["nav_sha256"]
    (tmp_path / "PrajnaData" / "market_data" / "universe_sources" / key[:2] / key).unlink()
    data_report(tmp_path, capsys, *nav_read, code=2)
    data_report(tmp_path, capsys, "storage", "space", code=2)
    assert data_report(tmp_path, capsys, *nav_read, "--data-root", copy, code=3) == approved
    for result, read in typed.values():
        assert data_report(tmp_path, capsys, *read) == result
        assert data_report(tmp_path, capsys, *read, "--data-root", copy) == result
