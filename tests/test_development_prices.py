"""Generated price-only inputs. No market requests, workspace state or approvals."""

from datetime import UTC, datetime

import pytest

pytest.importorskip("duckdb")
from prajna_core.contracts.schema import digest
from prajna_core.data.daily_lake import PriceLake
from prajna_core.data.development_prices import PRICE_FIELDS, admit, projection


def test_price_holes_stay_holes_and_late_proof_is_rejected(tmp_path):
    days = ["2025-01-02", "2025-01-03", "2025-01-06"]
    symbol = "510300"
    rows = []
    for day in days:
        for field in PRICE_FIELDS:
            row = dict(
                symbol=symbol,
                session=day,
                field=field,
                cutoff=day + "T15:31:00+08:00",
                license={"scope": "private_research_and_archive"},
                unit="flag" if field == "suspended" else "CNY/unit",
                source="baostock-public-daily",
            )
            if field == "etf_open" and day == days[-1]:
                row.update(presence="missing_row", reason="missing_row")
            else:
                row.update(
                    grade="L3",
                    state="observed",
                    revision=None,
                    replaces=None,
                    reason="daily_price_exploration_assumption",
                    restriction="discovery_exploration_only",
                    release=dict(
                        kind="exploratory_assumption",
                        lower=None,
                        upper=None,
                        precision="unknown",
                        basis="daily_bar_after_close_for_exploration",
                    ),
                    value=False if field == "suspended" else "1.0",
                    effective_at=day
                    + ("T09:30:00+08:00" if field == "etf_open" else "T15:00:00+08:00"),
                    system=dict(
                        received_at="2025-01-07T15:01:00+08:00",
                        queryable_observed_by="2025-01-07T15:05:00+08:00",
                    ),
                )
            if "value" in row:
                row["value_sha256"] = digest({"value": row["value"], "unit": row["unit"]})
            rows.append(row)
    lake = PriceLake.create(tmp_path / "lake", lambda *_: True)
    window = dict(
        name="sample",
        symbols=[symbol],
        development=days[1:],
        warmup=days[:1],
        events=[],
        origin=digest(rows),
        approved=datetime(2025, 1, 7, 7, 2, tzinfo=UTC).isoformat(),
    )
    with pytest.raises(ValueError, match="queryable"):
        admit(lake, window, rows, check=lambda: True)
    window["approved"] = datetime(2025, 1, 8, tzinfo=UTC).isoformat()
    v = admit(lake, window, rows, check=lambda: True)
    assert v == admit(lake, window, rows, check=lambda: True)
    result = projection(
        lake, dict(window, snapshot=v), dict(window, share_events=[], version_id="test")
    )
    assert len(result["observations"]) == 8 and len(result["gaps"]) == 1
    assert not result["formal_validation_eligible"] and not result["shadow_eligible"]
    from prajna_core.data.development_prices import SOURCE, ensure_prices

    control = tmp_path / "private" / "sample.json"
    request = dict(
        window,
        scope="development",
        active=True,
        source=SOURCE,
        fields=list(PRICE_FIELDS),
        expires=None,
    )
    with pytest.raises(PermissionError):
        ensure_prices(
            lake.root, control, request, acquire=lambda: pytest.fail("revoked"), check=lambda: False
        )
    with pytest.raises(PermissionError):
        ensure_prices(
            lake.root,
            control,
            dict(request, expires=""),
            acquire=lambda: pytest.fail("invalid expiry"),
            check=lambda: True,
        )
    first = ensure_prices(lake.root, control, request, acquire=lambda: rows, check=lambda: True)
    assert first["snapshot"] == v
    assert first == ensure_prices(
        lake.root, control, request, acquire=lambda: pytest.fail("reloaded"), check=lambda: True
    )


def test_subset_coverage_uses_only_child_and_prefix():
    from prajna_core.market.price_discovery import summary

    days = ["2025-01-02", "2025-01-03"]
    data = dict(
        selection={"fields": list(PRICE_FIELDS), "symbols": ["510300"]},
        warmup=days[:1],
        dev_calendar=days[1:],
        data_kind="real",
        observations=[
            dict(field=f, session=s, symbol="510300", value_sha256=digest(False))
            for s in days
            for f in PRICE_FIELDS
        ],
    )
    result = summary(data)["510300"]
    assert result["sessions"] == 2 and result["first_session"] == days[0]
    assert result["complete_sessions"] == 2


def test_invalid_field_fingerprint():
    from prajna_core.data.daily_parquet import validate_cell

    with pytest.raises(ValueError, match="fingerprint"):
        validate_cell(
            dict(
                symbol="510300",
                session="2025-01-02",
                field="etf_open",
                cutoff="2025-01-02T15:31:00+08:00",
                license={"scope": "private_research_and_archive"},
                unit="CNY/unit",
                value="1.0",
                value_sha256="wrong",
            ),
            "510300.XSHG",
            "2025-01-02",
            "etf_open",
        )


def test_unapproved_first_use_never_creates_lake(tmp_path):
    from prajna_core.data.development_prices import ensure_prices

    control = tmp_path / "private" / "prices.json"
    root = tmp_path / "lake"
    with pytest.raises(PermissionError):
        ensure_prices(
            root,
            control,
            {"name": "prices", "active": False},
            acquire=lambda: pytest.fail("download"),
            check=lambda: True,
        )
    assert not root.exists()


def test_expiry_does_not_change_version():
    from prajna_core.data.development_prices import price_version

    original = dict(expires=None, snapshot=2)
    assert price_version(original) == price_version(dict(original, expires="2099-01-01T00:00:00Z"))
    assert price_version(original) != price_version(dict(original, snapshot=3))


def test_private_empty_root_retry_after_offline_extension_failure(tmp_path, monkeypatch):
    root = tmp_path / "precreated"
    root.mkdir(mode=0o700)

    def missing(*a, **kw):
        raise RuntimeError("extension unavailable")

    with monkeypatch.context() as m:
        m.setattr(PriceLake, "connect", missing)
        with pytest.raises(RuntimeError, match="extension unavailable"):
            PriceLake.create(root, lambda *_: True)
    assert not list(root.iterdir())
    assert PriceLake.create(root, lambda *_: True).catalog.exists()
    with pytest.raises(FileExistsError):
        PriceLake.create(root, lambda *_: True)
    alien = tmp_path / "alien"
    alien.mkdir(mode=0o700)
    (alien / "unrelated").write_text("preserve")
    with pytest.raises(FileExistsError):
        PriceLake.create(alien, lambda *_: True)
    assert (alien / "unrelated").read_text() == "preserve"


def test_resume_uses_sealed_report_without_loading_market_engines(tmp_path):
    import json
    import subprocess
    import sys

    from prajna_core.contracts.schema import canonical_json
    from prajna_core.data.development_prices import SOURCE, price_version
    from prajna_core.data.etf_threshold_reports import seal_trial
    from prajna_core.market.price_discovery import SCHEMA
    from prajna_core.workspace.roots import resolve_workspace

    meta = resolve_workspace(tmp_path).state_path.parent
    meta.mkdir(mode=0o700)
    control = meta / "price-windows" / "desk.json"
    control.parent.mkdir(mode=0o700)
    window = dict(
        name="desk", active=True, scope="development", source=SOURCE, fields=list(PRICE_FIELDS),
        approved="2024-01-01T00:00:00Z", expires=None, snapshot="a" * 64,
        symbols=["510300"], warmup=["2024-01-02"], development=["2024-01-03"],
    )
    control.write_text(json.dumps(window))
    control.chmod(0o600)
    version = price_version(window)
    report = dict(run_name="saved", version_id=version, scope="development")
    binding = dict(version=version, name="desk", snapshot=window["snapshot"])
    trial = meta / "price-reports" / version / "saved"
    seal_trial(trial, report, binding, lambda: None, schema=SCHEMA)
    script = """
import sys
from prajna_core.discovery import main
status = main()
if not status:
    assert not {'duckdb', 'pyarrow', 'prajna_core.adapters.legacy_v1'} & sys.modules.keys()
sys.exit(status)
"""
    args = [sys.executable, "-c", script, "etf", "--workspace", str(tmp_path),
            "resume", "--dataset", "desk", "--run", "saved"]
    saved = subprocess.run(args, check=True, capture_output=True)
    assert saved.stdout == (canonical_json(report) + "\n").encode()
    assert not saved.stderr

    def blocked(*extra):
        result = subprocess.run([*args, *extra], capture_output=True)
        assert result.returncode == 2 and not result.stderr
        assert json.loads(result.stdout)["status"] == "blocked"

    blocked("--verify-inputs")
    control.write_text(json.dumps(dict(window, expires="2025-01-01T00:00:00Z")))
    blocked()
    control.write_text(json.dumps(window))
    packet = trial / "comparison.json"
    packet.write_text("{}")
    blocked()
    packet.unlink()
    blocked()
