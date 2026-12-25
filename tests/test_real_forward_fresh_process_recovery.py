"""New-process owner recovery, invented lower provider/clock/runner. No actual market."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from real_forward_recovery_driver import invented_rows
from test_named_personal_tracking_admission import counts
from test_real_forward_phase_owner import admitted, fixture, phase_case, tracking  # noqa: F401

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_portfolio
from prajna_core.data.etf_forward_day_availability import phase_fields
from prajna_core.governance import named_validation
from prajna_core.governance.observed_store import ObservedStore
from prajna_core.shadow.pending_forward_account import verified_pending_forward_account
from prajna_core.shadow.pending_forward_authority import FORWARD_DATA_PURPOSE, WARMUP_DATA_PURPOSE
from prajna_core.shadow.pending_forward_data_grants import verified_pending_forward_data_grant


def _rows(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        tables = ("real_forward_activation", "real_forward_openings", "real_forward_closings", "sessions")
        return {name: db.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall() for name in tables}


def _counts(rows):
    return tuple(len(items) for items in rows.values())


def _old_projection(config, calendar, phase_day, *, warmup, days, market_days, closing):
    """Independent synthetic original engine inputs, not the new real projection helper."""
    scope = config["scope"]
    observations = []
    for day in market_days:
        fields = (*phase_fields("closing"), *phase_fields("opening")) if closing else phase_fields("opening")
        source = config["sources"][WARMUP_DATA_PURPOSE if day in warmup else FORWARD_DATA_PURPOSE]
        for key, row in invented_rows(scope, source, (day,), sorted(set(fields))).items():
            session, symbol, field = key.split("/")
            if field in ("share_event_coverage", "previous_close"):
                continue
            observations.append({"session": session, "symbol": symbol, "field": field, "value": row["value"],
                "unit": row["unit"], "record_id": row["fact_digest"], "grade": "L1",
                "effective_at": row["effective_at"], "release": {"upper": row["queryable_observed_by"]}})
    assert phase_day == days[-1] and set(market_days) <= set(calendar)
    return {"scope": "native_etf_shadow_forward_phase_projection_v1", "purpose": "synthetic_forward_phase_economic_rehearsal",
            "data_kind": "synthetic", "actual_forward": False, "status": "completed", "formal_validation_eligible": False,
            "shadow_eligible": False, "clock": scope["clock"], "warmup": warmup, "dev_calendar": days,
            "selection": {"symbols": list(scope["symbols"]),
                          "fields": ["etf_open", "etf_close", "opening_suspended", "closing_suspended"]},
            "observations": observations, "share_events": []}


def _fresh_invoker(scenario, tmp_path, *, entry="owner"):
    ids, named, expiry, days, state, path = scenario
    roots, release_id, candidate_id = ids
    store = ObservedStore(roots.data)
    bundle = store.bundle(candidate_id)
    identity, approval = verified_pending_forward_account(*ids, **named)
    # Read fixture input references via the actual managed read-only grant gate.
    records = {}
    for purpose, grant_id in ((WARMUP_DATA_PURPOSE, "history"), (FORWARD_DATA_PURPOSE, "forward")):
        current, approved, scope, source, _grant = verified_pending_forward_data_grant(
            *ids, **named, purpose=purpose, data_authorization_id=grant_id)
        assert (current, approved) == (identity, approval)
        records[purpose] = {"scope": scope, "source": source}
    config = {"fixture": "invented-forward-restart-v1", "workspace": str(roots.root),
              "release_id": release_id, "candidate_id": candidate_id,
              **named, "expires_at": expiry, "reference": bundle["named_reference"],
              "runtime": named_validation.personal_validation_runtime(roots), "scope": records[FORWARD_DATA_PURPOSE]["scope"],
              "sources": {purpose: record["source"] for purpose, record in records.items()}}
    assert config["scope"]["account_approval_digest"] == digest(approval)
    assert roots.root == tmp_path
    # Place the driver manifest in a distinct child directory so the only write
    # scope is the test's own tmp_path, even if pytest is run elsewhere.
    manifest_dir = tmp_path / "driver-artifacts"
    manifest_dir.mkdir()
    manifest = manifest_dir / "invented-driver.json"
    manifest.write_text(json.dumps(config), encoding="utf-8")
    pids = set()
    driver = Path(__file__).with_name("real_forward_recovery_driver.py")
    source_root = driver.parent.parent / "src"
    env = {key: value for key, value in os.environ.items() if not key.startswith("PRAJNA_")}
    env.update(PYTHONPATH=os.pathsep.join((str(source_root), str(driver.parent))), PYTHONDONTWRITEBYTECODE="1",
               PYTHONNOUSERSITE="1")

    def invoke(action, *, day=None, lost=False, error=None, **kwargs):
        clock = (f"{day}T{'18:00' if action == 'opening' else '21:00'}:00+08:00" if day else datetime.now(UTC).isoformat())
        request = {"action": action, "clock": clock, "day": day, "entry": entry, **kwargs}
        if lost:
            audit = manifest_dir / f"lost-{action}-{day}.json"
            request.update(lose_response=True, audit_path=str(audit))
        result = subprocess.run([sys.executable, "-B", str(driver), str(manifest), json.dumps(request)],
                                env=env, cwd=manifest_dir, capture_output=True, text=True, timeout=60, check=False)
        if lost:
            assert result.returncode == 77 and not result.stdout, result.stderr
            response = json.loads(audit.read_bytes())
        else:
            assert result.returncode == 0, result.stderr
            response = json.loads(result.stdout)
            assert error in response["error"] if error else response["error"] is None
        assert response["pid"] not in pids and response["pid"] != os.getpid()
        pids.add(response["pid"])
        if entry == "cli":
            assert response["cli_status"] == (2 if error else 0)
        return response

    return invoke, pids, config, store, bundle, identity


def test_real_phase_restarts_after_lost_commit_responses(phase_case, tmp_path):  # noqa: F811
    ids, _, _, days, state, path = phase_case
    roots, release_id, candidate_id = ids
    invoke, pids, config, store, bundle, identity = _fresh_invoker(phase_case, tmp_path)
    # No more Validation use even though every operation restored a fresh A lease.
    assert counts(store) == (1, 1, 1, 1)
    assert _counts(_rows(path)) == (0, 0, 0, 0)
    first, second, third = days
    activation = invoke("activate")
    assert activation["result"]["first_forward_day"] == first and not activation["body"]
    # Native transaction committed but the caller did not get any result.
    assert invoke("opening", day=first, prior_head=None, lost=True)["body"] == [["opening", first]]
    before = path.read_bytes()
    opening1 = invoke("opening", day=first, prior_head=None)
    assert not opening1["body"] and not opening1["decisions"] and path.read_bytes() == before
    assert _counts(_rows(path)) == (1, 1, 0, 0)
    o1 = opening1["result"]
    assert all(not book["fills"] for book in o1["economic"]["accounts"].values())
    lost_close = invoke("closing", day=first, opening_digest=digest(o1), lost=True)
    assert lost_close["body"] == [["closing", first], ["history", config["sources"][WARMUP_DATA_PURPOSE]["sessions"]]]
    before = path.read_bytes()
    close1 = invoke("closing", day=first, opening_digest=digest(o1))
    assert not close1["body"] and not close1["decisions"] and path.read_bytes() == before
    first_rows = _rows(path)
    assert _counts(first_rows) == (1, 1, 1, 1)
    c1 = close1["result"]
    head = first_rows["sessions"][0][1]
    opening2 = invoke("opening", day=second, prior_head=head)
    o2 = opening2["result"]
    assert opening2["body"] == [["opening", second]] and not opening2["decisions"]
    assert all(book["fills"] for book in o2["economic"]["accounts"].values())
    close2 = invoke("closing", day=second, opening_digest=digest(o2))
    c2 = close2["result"]
    assert close2["body"] == [["closing", second]]
    final_rows = _rows(path)
    assert _counts(final_rows) == (1, 2, 2, 2)
    assert all(final_rows[table][:len(records)] == records for table, records in first_rows.items())
    assert all(c2["snapshot"]["accounts"][r]["fills"] == o2["economic"]["accounts"][r]["fills"]
               for r in o2["economic"]["accounts"])
    before = path.read_bytes()
    replay2 = invoke("closing", day=second, opening_digest=digest(o2))
    assert replay2["result"] == c2 and not replay2["body"] and not replay2["decisions"] and path.read_bytes() == before
    # Independently use the original synthetic phase engine for exact three-book
    # comparison: no new real-shaped projection helper and no account writes.
    package, restored = named_validation.restore_named_forward_package(roots, release_id, candidate_id)
    assert restored == bundle
    calendar = config["sources"][FORWARD_DATA_PURPOSE]["calendar"]
    warm = config["sources"][WARMUP_DATA_PURPOSE]["sessions"]
    base_options = {"options": identity["cost_rules"], "checkpoint": lambda: None, "account_roles": identity["account_roles"]}
    p1o = _old_projection(config, calendar, first, warmup=warm, days=[first], market_days=[first], closing=False)
    orig_o1 = etf_portfolio.run_shadow_forward_opening(p1o, package, bundle["parameters"], expected_prefix=[], **base_options)
    assert orig_o1 == o1["economic"]
    p1c = _old_projection(config, calendar, first, warmup=warm, days=[first], market_days=[*warm, first], closing=True)
    orig_c1 = etf_portfolio.run_shadow_forward_closing(p1c, package, bundle["parameters"], opening=orig_o1,
                                                       expected_prefix=[], **base_options)
    orig_resume = orig_c1.pop("resume_state")
    orig_archive = orig_c1.pop("valuation_archive")
    assert orig_c1 == c1["snapshot"] and orig_resume == c1["resume_state"] and orig_archive == c1["valuation_archive"]
    next_warm = calendar[calendar.index(second)-max(identity["warmup_sessions"], 1):calendar.index(second)-1]
    next_opts = {**base_options, "expected_prefix": [orig_c1], "resume_state": orig_resume, "valuation_archive": orig_archive}
    p2o = _old_projection(config, calendar, second, warmup=next_warm, days=[first, second], market_days=[second], closing=False)
    orig_o2 = etf_portfolio.run_shadow_forward_opening(p2o, package, bundle["parameters"], **next_opts)
    assert orig_o2 == o2["economic"]
    p2c = _old_projection(config, calendar, second, warmup=next_warm, days=[first, second], market_days=[second], closing=True)
    orig_c2 = etf_portfolio.run_shadow_forward_closing(p2c, package, bundle["parameters"], opening=orig_o2, **next_opts)
    assert orig_c2.pop("valuation_archive") is None
    assert orig_c2.pop("resume_state") == c2["resume_state"] and orig_c2 == c2["snapshot"]
    # Separate real revocation write may add its own audit row, but every later
    # readback/opening must deny without any body, strategy, or economic write.
    revoked = invoke("revoke")
    assert revoked["result"]["status"] == "revoked" and not revoked["body"]
    before = path.read_bytes()
    for request in ({"action": "opening", "day": third, "prior_head": final_rows["sessions"][-1][1]},
                    {"action": "closing", "day": second, "opening_digest": digest(o2)}):
        denied = invoke(error="revoked", **request)
        assert not denied["body"] and not denied["decisions"] and path.read_bytes() == before
    assert _rows(path) == final_rows and counts(store) == (1, 1, 1, 1)
    assert not state["body"]  # No parent process market-body operation used for recorded phases.
    assert len(pids) == 11


def test_forward_cli_report_assertions_and_lost_response_recovery(phase_case, tmp_path):  # noqa: F811
    """Copy only the checked report identities into official CLI assertions."""
    _, _, _, days, state, path = phase_case
    invoke, pids, _, store, _, _ = _fresh_invoker(phase_case, tmp_path, entry="cli")
    first, second, third = days

    def report(day, phase, expected_day, head, opening):
        before = path.read_bytes()
        response = invoke("report", day=day)
        row = response["result"]
        assert (row["next_phase"], row["next_day"], row["last_complete_digest"], row["opening_digest"]) == (
            phase, expected_day, head, opening)
        assert not response["body"] and not response["decisions"] and path.read_bytes() == before
        return row

    def open_from(row, **kwargs):
        assert row["next_phase"] == "opening"
        return invoke("opening", day=row["next_day"], prior_head=row["last_complete_digest"], **kwargs)

    def close_from(row, **kwargs):
        assert row["next_phase"] == "closing"
        return invoke("closing", day=row["next_day"], opening_digest=row["opening_digest"], **kwargs)

    report(first, None, None, None, None)
    activated = invoke("activate")
    assert activated["result"]["first_forward_day"] == first and not activated["body"]
    report(second, None, None, None, None)  # the expected opening date passed without execution
    r1 = report(first, "opening", first, None, None)
    assert open_from(r1, lost=True)["body"] == [["opening", first]]
    before = path.read_bytes()
    # Exact same assertion is intentionally an idempotent replay, not a new open.
    opened = open_from(r1)
    o1 = opened["result"]["opening_record_digest"]
    assert not opened["body"] and not opened["decisions"] and path.read_bytes() == before
    assert opened["result"]["record_digest"] == o1
    r2 = report(first, "closing", first, None, o1)
    assert close_from(r2, lost=True)["body"][0] == ["closing", first]
    before = path.read_bytes()
    replay_close = close_from(r2)
    assert replay_close["result"]["next_day"] == second
    assert not replay_close["body"] and not replay_close["decisions"] and path.read_bytes() == before
    first_rows = _rows(path)
    assert _counts(first_rows) == (1, 1, 1, 1)
    head1 = first_rows["sessions"][0][1]
    r3 = report(second, "opening", second, head1, None)
    # Stale report head is not a transferable authority for another date.
    denied = invoke("opening", day=r3["next_day"], prior_head=r1["last_complete_digest"], error="next calendar day")
    assert not denied["body"] and not denied["decisions"] and path.read_bytes() == before
    opened2 = open_from(r3)
    o2 = opened2["result"]["opening_record_digest"]
    assert o2 != o1 and opened2["body"] == [["opening", second]]
    r4 = report(second, "closing", second, head1, o2)
    before = path.read_bytes()
    denied = invoke("closing", day=r4["next_day"], opening_digest=r2["opening_digest"], error="next calendar day")
    assert not denied["body"] and not denied["decisions"] and path.read_bytes() == before
    closed2 = close_from(r4)
    assert closed2["body"] == [["closing", second]] and closed2["result"]["next_day"] == third
    final = _rows(path)
    assert _counts(final) == (1, 2, 2, 2)
    assert all(final[table][:len(rows)] == rows for table, rows in first_rows.items())
    for _, _, raw in final["real_forward_openings"][-1:]:
        assert all(len(book["fills"]) == 2 for book in json.loads(raw)["economic"]["accounts"].values())
    report(third, "opening", third, final["sessions"][-1][1], None)
    before = path.read_bytes()
    again = close_from(r4)
    assert again["result"] == closed2["result"] and not again["body"] and path.read_bytes() == before
    retired = invoke("revoke")
    assert retired["result"]["status"] == "revoked" and not retired["body"]
    before = path.read_bytes()
    denied = invoke("opening", day=third, prior_head=final["sessions"][-1][1], error="revoked")
    assert not denied["body"] and not denied["decisions"] and path.read_bytes() == before
    denied = invoke("closing", day=second, opening_digest=o2, error="revoked")
    assert not denied["body"] and not denied["decisions"] and path.read_bytes() == before
    denied = invoke("report", day=third, error="revoked")
    assert not denied["body"] and not denied["decisions"] and path.read_bytes() == before
    assert _rows(path) == final and counts(store) == (1, 1, 1, 1) and not state["body"]
    assert len(pids) == 21
