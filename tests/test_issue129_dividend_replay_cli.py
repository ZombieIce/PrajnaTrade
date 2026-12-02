"""Offline point-in-time stock data replay through the operator CLI."""

import json
from pathlib import Path

from cli_helpers import cli, ok, write_json
from test_discovery_split_cli import v2_round_input
from test_formal_validation_cli import trusted_receipt
from test_issue127_data_golden_cli import CORE, OTHER, write_market_response
from test_research_loop_cli import version_input


def _add_evidence(incoming, name, kind, payload, available_at):
    spec = json.loads(incoming.read_bytes())
    path = write_json(incoming.with_name(name + ".json"), payload)
    spec["evidence"].append({
        "path": path.name, "kind": kind, "source": "synthetic:" + name,
        "available_at": available_at, "collected_at": "2024-07-01T10:00:00+08:00",
    })
    write_json(incoming, spec)


def _export(incoming, root, name):
    data = ("--data-root", str(root))
    build = ok(cli("data", "sync", *data, "--input", str(incoming)))
    output = root.parent / (name + ".json")
    ok(cli("data", "export-snapshot", *data, "--build-id", build["build_id"], "--output", str(output)))
    return json.loads(output.read_bytes()), build["build_id"]


def test_dividend_disclosures_keep_source_terms_and_share_one_event(tmp_path: Path) -> None:
    incoming, sessions = write_market_response(tmp_path / "incoming")
    implementation = incoming.with_name("implementation.json")
    terms = json.loads(implementation.read_bytes())
    del terms["pay_date"]
    write_json(implementation, terms)
    for name, extra, day in (
        ("proposal", {"stage": "proposal", "amount": 15}, sessions[10]),
        ("vendor", {"amount": 1, "amount_unit": "per_share"}, sessions[14]),
        ("foreign", {"amount": 2, "currency": "HKD", "amount_unit": "per_share"}, sessions[14]),
        ("conflict", {"amount": 2, "amount_unit": "per_share"}, sessions[18]),
    ):
        _add_evidence(incoming, name, "dividend_announcement", {**terms, **extra}, day + "T10:00:00+08:00")

    root = tmp_path / "data"
    snapshot, build_id = _export(incoming, root, "observations")
    manifest = ok(cli("data", "verify", "--data-root", str(root), "--build-id", build_id))
    gap, = manifest["quality"]["gaps"]
    assert (gap["symbol"], gap["date"], gap["conflict_fields"]) == (CORE, sessions[16], ["cash_per_share"])
    facts = {row["source"]: row for row in snapshot["dividend_facts"]}
    assert len(facts) == 5
    assert {row["event_id"] for row in facts.values()} == {"synthetic-cash-1"}
    assert facts["synthetic:proposal"]["stage"] == "proposal"
    assert facts["synthetic:implementation"]["cash_per_share_cny"] == 1
    assert facts["synthetic:vendor"]["cash_per_share_cny"] == 1
    foreign = facts["synthetic:foreign"]
    assert (foreign["currency"], foreign["amount"], foreign["amount_unit"]) == ("HKD", 2, "per_share")
    assert foreign.get("cash_per_share_cny") is None
    assert snapshot["corporate_actions"] == []
    derived = {(row["symbol"], row["date"]): row for row in snapshot["derived"]}
    ex_point = derived[CORE, sessions[16]]
    assert ex_point["value"] == 10
    assert set(ex_point["evidence_ids"]).isdisjoint(facts["synthetic:conflict"]["evidence_ids"])
    assert derived[OTHER, sessions[16]]["value"] == 5


def _combined_event(incoming, sessions, **changes):
    path = incoming.with_name(CORE + ".json")
    prices = json.loads(path.read_bytes())
    for index, bar in enumerate(prices["bars"][16:], 16):
        bar.update(open=4.5, high=4.5, low=4.5, close=4.5, previous_close=10 if index == 16 else 4.5)
        if index == 16:
            bar["ex_right_reference"] = 4.5
    write_json(path, prices)
    path = incoming.with_name("implementation.json")
    cash_terms = {**json.loads(path.read_bytes()), **changes}
    write_json(path, cash_terms)
    _add_evidence(incoming, "share-adjustment", "share_adjustment_announcement", {
        "symbol": CORE, "event_id": cash_terms["event_id"], "ex_date": sessions[16],
        "ratio": 2, "ratio_unit": "new_shares_per_old_share",
    }, sessions[14] + "T10:00:00+08:00")
    return cash_terms


def test_combined_cash_and_shares_recognize_late_correction_at_next_close(tmp_path: Path) -> None:
    incoming, sessions = write_market_response(tmp_path / "incoming")
    terms = _combined_event(incoming, sessions)
    root = tmp_path / "data"
    original, build_id = _export(incoming, root, "original")
    _add_evidence(incoming, "correction", "dividend_announcement", {
        "symbol": CORE, "event_id": terms["event_id"], "stage": "correction",
        "security_class": "A_share", "currency": "CNY", "amount_unit": "per_share", "amount": 1.2,
    }, sessions[17] + "T15:31:00+08:00")
    corrected, corrected_id = _export(incoming, root, "corrected")
    assert corrected_id != build_id
    assert corrected["derivation_rule_version"] == "stock-cash-share-pit-total-return-v1"
    cash, shares = corrected["corporate_actions"]
    assert (cash["sequence"], cash["cash_per_share"], shares["sequence"], shares["ratio"]) == (1, 1, 2, 2)
    assert corrected["corporate_actions"] == original["corporate_actions"]
    correction, = [row for row in corrected["dividend_facts"] if row["stage"] == "correction"]
    for before, after in zip(original["derived"], corrected["derived"], strict=True):
        if before["date"] < sessions[18] or before["symbol"] == OTHER:
            assert before == after
        else:
            assert before["value"] == 10
            assert after["value"] == 10.2
            assert set(correction["evidence_ids"]) <= set(after["evidence_ids"])
    pinned = tmp_path / "pinned.json"
    ok(cli("data", "export-snapshot", "--data-root", str(root), "--build-id", build_id, "--output", str(pinned)))
    assert pinned.read_bytes() == (tmp_path / "original.json").read_bytes()


def test_formal_replay_uses_cash_and_share_terms_available_to_each_decision(tmp_path: Path) -> None:
    incoming, sessions = write_market_response(tmp_path / "incoming")
    terms = _combined_event(incoming, sessions, pay_date=sessions[17])
    _add_evidence(incoming, "pending-implementation", "dividend_announcement", {
        **terms, "symbol": OTHER, "event_id": "late-pay-proof", "record_date": sessions[11],
        "ex_date": sessions[12], "pay_date": None,
    }, sessions[10] + "T10:00:00+08:00")
    root = tmp_path / "data"
    _export(incoming, root, "original")
    _add_evidence(incoming, "correction", "dividend_announcement", {
        "symbol": CORE, "event_id": terms["event_id"], "stage": "correction",
        "security_class": "A_share", "currency": "CNY", "amount_unit": "per_share", "amount": 1.2,
    }, sessions[17] + "T15:31:00+08:00")
    _add_evidence(incoming, "late-pay-proof", "dividend_announcement", {
        "symbol": OTHER, "event_id": "late-pay-proof", "stage": "correction",
        "pay_date": sessions[19],
    }, sessions[17] + "T15:31:00+08:00")
    latest, _ = _export(incoming, root, "corrected")
    late_cash, = [row for row in latest["corporate_actions"] if row["symbol"] == OTHER]
    assert late_cash["date"] == sessions[12] and late_cash["pay_date"] == sessions[19]

    plugin = tmp_path / "dividend_strategies.py"
    plugin.write_text("""
def candidate(params):
    def strategy(history, state):
        core = history.loc[history["symbol"] == "600001", "close"].iloc[-1]
        correction = any(
            row["stage"] == "correction" and row["symbol"] == "600001"
            for row in state["dividend_facts"]
        )
        assert (core > 10.1) == correction
        if not state["shares"]["600001"]:
            return {"purpose_orders": {"600001": {"purpose": "core", "side": "buy", "amount": 1000}}}
        if correction and not state["shares"]["000001"]:
            return {"purpose_orders": {"000001": {"purpose": "core", "side": "buy", "amount": 500}}}
        return None
    return strategy

def baseline(params):
    def strategy(history, state):
        if not state["shares"]["600001"]:
            return {"purpose_orders": {"600001": {"purpose": "core", "side": "buy", "amount": 1000}}}
        return None
    return strategy
""", encoding="utf-8")
    config = ("--plugin-config", str(write_json(tmp_path / "plugins.json", {"plugins": [
        {"family": "synthetic129_candidate", "entrypoint": f"{plugin.name}:candidate"},
        {"family": "synthetic129_baseline", "entrypoint": f"{plugin.name}:baseline"},
    ]})))
    baseline = str(write_json(tmp_path / "baseline.json", {"family": "synthetic129_baseline"}))
    snapshots = ("--store", str(tmp_path / "snapshots"))
    project = ("--project", str(tmp_path / "project"))
    trusted = ("--store", str(tmp_path / "trusted"))
    auth = ("--authorization-id", "synthetic-129")
    ok(cli("project", "init", *project))
    ok(cli("plugin", "register", *project, *config))
    round_input = write_json(tmp_path / "round.json", v2_round_input(limit=1))

    def validate(name):
        sealed = ok(cli(
            "snapshot", "seal", *snapshots, "--input", str(tmp_path / (name + ".json")), "--full-history", *auth,
            "--authorized-start", sessions[0], "--authorized-end", sessions[-1],
        ))
        campaign = ok(cli(
            "campaign", "create", *project, *snapshots, "--snapshot-id", sealed["snapshot_id"],
            "--attempts", "1", "--max-seconds", "30", "--initial-cash", "1400",
            "--transaction-cost-bps", "0", "--discovery-split", "70/30",
            "--decision-policy", "after-close-common-v1", "--discovery-warmup-sessions", "1",
            "--dividend-baseline-strategy", baseline, *config,
        ))
        experiment_input = write_json(tmp_path / f"experiment-{name}.json", {
            "schema_version": 1, "campaign_id": campaign["campaign_id"], "submission_id": name,
            "hypothesis": "Invest the cash received once a revised dividend is observable.",
            "strategy": {"family": "synthetic129_candidate"}, "parameters": {},
        })
        experiment = ok(cli("experiment", "submit", *project, "--input", str(experiment_input), agent=True))
        assert experiment["status"] == "succeeded", experiment.get("error")
        opened = ok(cli(
            "round", "open", *project, *trusted, *auth, "--campaign-id", campaign["campaign_id"],
            "--direction-key", name, "--name", name, "--input", str(round_input),
        ))
        round_id = ("--round-id", opened["round_id"])
        locked_input = write_json(tmp_path / f"version-{name}.json", version_input(experiment["experiment_id"]))
        locked = ok(cli(
            "round", "submit", *project, *round_id, "--submission-id", name,
            "--input", str(locked_input), agent=True,
        ))
        args = (
            "round", "validate", *project, *trusted, *round_id, "--version-id", locked["version_id"],
            "--snapshot-store", snapshots[1], *config,
        )
        formal = ok(cli(*args))
        assert formal["outcome"] == "passed", formal["checks"]
        receipt = trusted_receipt({"store": Path(trusted[1])}, formal["validation_id"])
        return formal, receipt, args

    old, before, old_args = validate("original")
    new, after, _ = validate("corrected")
    assert old["development"] == new["development"]
    for side in ("candidate", "benchmark"):
        original, corrected = before["curves"][side], after["curves"][side]
        assert original[:4] == corrected[:4]
        assert (corrected[2]["holdings"][CORE]["quantity"], corrected[2]["dividend_receivables"],
                corrected[2]["cash"], corrected[2]["nav"]) == (200, 100, 400, 1400)
        payment, = corrected[3]["dividends"]["payments"]
        assert payment["quantity"] == 100 and payment["amount"] == 100
        delta, = corrected[4]["dividends"]["corrections"]
        assert delta["target"] == "cash" and delta["amount"] == 20
        assert corrected[4]["cash"] == 520
        assert corrected[5]["dividends"]["corrections"] == []
        assert corrected[5]["nav"] == 1420
        assert original[5]["nav"] == 1400
    fills = new["runs"]["candidate"]["fills"]
    assert [(row["date"], row["symbol"], row["quantity"]) for row in fills] == [
        (sessions[15], CORE, 100), (sessions[19], OTHER, 100),
    ]
    assert after["curves"]["candidate"][-1]["cash"] == 20
    assert after["curves"]["benchmark"][-1]["cash"] == 520
    replay = ok(cli(*old_args))
    assert replay["reused"] and replay["receipt_hash"] == old["receipt_hash"]
    assert replay["allowance"]["automatic_used"] == 1


def test_stock_series_names_base_exclusion_and_bridges_confirmed_suspension(tmp_path: Path) -> None:
    incoming, sessions = write_market_response(tmp_path / "incoming")
    spec = json.loads(incoming.read_bytes())
    spec["evidence"] = [row for row in spec["evidence"] if row["kind"] != "dividend_announcement"]
    write_json(incoming, spec)
    _add_evidence(incoming, "base-share-adjustment", "share_adjustment_announcement", {
        "symbol": CORE, "event_id": "synthetic-base", "ex_date": sessions[0],
        "ratio": 2, "ratio_unit": "new_shares_per_old_share",
    }, sessions[0] + "T08:00:00+08:00")
    _add_evidence(incoming, "later-share-adjustment", "share_adjustment_announcement", {
        "symbol": CORE, "event_id": "synthetic-split", "ex_date": sessions[3],
        "ratio": 2, "ratio_unit": "new_shares_per_old_share",
    }, sessions[2] + "T08:00:00+08:00")
    path = incoming.with_name(CORE + ".json")
    prices = json.loads(path.read_bytes())
    prices["bars"][2].update(
        trading_status="suspended", open=None, high=None, low=None, close=None, volume=0,
        status_evidence="synthetic confirmed whole-session suspension",
    )
    for index, bar in enumerate(prices["bars"][3:], 3):
        bar.update(open=5, high=5, low=5, close=5, previous_close=10 if index == 3 else 5)
        if index == 3:
            bar["ex_right_reference"] = 5
        else:
            bar.pop("ex_right_reference", None)
    write_json(path, prices)

    snapshot, _ = _export(incoming, tmp_path / "data", "halted")
    first, ordinary, halted, resumed, *_ = [row for row in snapshot["derived"] if row["symbol"] == CORE]
    assert (first["value"], first["derivation_status"]) == (10, "base_excludes_effective_actions")
    assert (halted["value"], halted["derivation_status"]) == (None, "confirmed_suspension")
    assert ordinary["value"] == resumed["value"] == 10
    assert halted["evidence_ids"]


def test_unsupported_share_action_fails_with_security_and_effective_date(tmp_path: Path) -> None:
    incoming, sessions = write_market_response(tmp_path / "incoming")
    _add_evidence(incoming, "unsupported-adjustment", "share_adjustment_announcement", {
        "symbol": CORE, "event_id": "unsupported", "ex_date": sessions[16],
        "type": "rights_issue", "ratio": 2, "ratio_unit": "new_shares_per_old_share",
    }, sessions[14] + "T10:00:00+08:00")
    root = tmp_path / "data"
    result = cli("data", "sync", "--data-root", str(root), "--input", str(incoming))
    assert result.returncode == 2
    assert f"{CORE} {sessions[16]}" in result.stderr
    assert "Unsupported share adjustment type" in result.stderr
    assert not (root / "current").exists()
