"""Public same-version #355 → #226 cycle reference → #227 boundary."""

import pytest
from cli_helpers import data_report
from test_v2_etf_field_evidence import FUNDS
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import END, FIELDS, START, synthetic_release

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
SELECT = ("--symbols", *FUNDS, "--fields", *FIELDS, "--start", START, "--end", END,
          "--as-of", f"{END}T15:31:00+08:00")


def grant_args(release, *, allow_l3=True):
    return ("authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
            "--research-purpose", "historical_discovery", *SELECT, "--expires-at", "2099-12-31T00:00:00+08:00",
            *(("--allow-l3",) if allow_l3 else ()))


def registration(grant):
    return ("build-daily", "--research-grant", grant, "--cycle-reference", *SELECT)


def test_cycle_reference_is_metadata_only_and_not_a_regular_build(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys)
    with no_payload(monkeypatch):
        grant = data_report(tmp_path, capsys, *grant_args(publication))["grant_id"]
        build = data_report(tmp_path, capsys, *registration(grant))
        assert build["cycle_reference_only"] is True
        assert build["version_id"] == publication["etf_handoff_version"]
        assert "observations" not in build and "gaps" not in build
        assert data_report(tmp_path, capsys, *registration(grant)) == build
        data_report(tmp_path, capsys, "read-build", "--build", build["build_id"], "--research-grant", grant, code=2)
