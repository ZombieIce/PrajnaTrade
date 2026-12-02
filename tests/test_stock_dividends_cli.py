"""Verify point-in-time stock dividend research through the public CLI (#118)."""

import json
from functools import partial
from pathlib import Path

import pytest
from cli_helpers import cli, ok, write_json
from test_stock_discovery_cli import stock_snapshot


def test_stock_plugin_replays_disclosed_dividend_features_from_frozen_snapshots(
    tmp_path: Path,
) -> None:
    run = partial(cli, use_subprocess=True)
    store = ("--store", str(tmp_path / "snapshots"))
    project = ("--project", str(tmp_path / "project"))
    payload = stock_snapshot()
    notice = {
        "symbol": "600001", "event_id": "600001-2023-results", "stage": "proposal",
        "date": "2024-01-02", "available_at": "2024-01-02T15:31:00+08:00",
        "collected_at": "2024-01-20T08:00:00+08:00",
        "availability_evidence": "synthetic issuer release 1",
        "source": "issuer", "security_class": "A_share", "currency": "USD",
        "amount": 5.0, "amount_unit": "per_10_shares", "record_date": None,
    }
    proposal = [
        notice,
        {**notice, "source": "exchange", "amount": 0.5, "amount_unit": "per_share"},
        {**notice, "source": "vendor", "amount": 6.0, "available_at": "2024-01-03T15:31:00+08:00"},
        {**notice, "source": "foreign-filing", "currency": "HKD", "amount": 39.0},
    ]
    implementation = {
        **notice, "stage": "implementation", "date": "2024-01-05",
        "available_at": "2024-01-05T15:30:00+08:00",
        "availability_evidence": "synthetic issuer release 2",
        "record_date": "2024-01-15", "ex_date": "2024-01-16", "pay_date": None,
        "cash_per_share_cny": 0.30,
    }
    correction = {
        **implementation, "stage": "correction", "date": "2024-01-08",
        "available_at": "2024-01-08T07:31:00+00:00",
        "availability_evidence": "synthetic issuer release 3", "cash_per_share_cny": 0.40,
        "pay_date": "2024-01-19",
    }
    unproven = {**notice, "event_id": "no-evidence", "availability_evidence": None}
    protected = {
        **notice, "event_id": "not-in-discovery", "date": "2024-01-13",
        "available_at": "2024-01-13T10:00:00+08:00",
    }

    def seal(name: str, facts: list[dict]) -> str:
        source = write_json(tmp_path / f"{name}.json", {**payload, "dividend_facts": facts})
        return ok(run("snapshot", "seal", *store, "--input", str(source)))["snapshot_id"]

    old_snapshot = seal("old", [*proposal, implementation, unproven])
    ok(run("project", "init", *project))
    plugin = tmp_path / "dividend_yield.py"
    plugin.write_text(
        """
def make(params):
    def strategy(history, state):
        assert set(history["symbol"]) == {"600001", "000001"}
        groups = state["dividend_facts"]
        rows = {group["stage"]: group["observations"] for group in groups}
        final = rows.get("correction", rows.get("implementation", []))
        cny = final[0].get("cash_per_share_cny") if final else None
        closing = float(history.loc[history["symbol"] == "600001", "close"].iloc[-1])
        progress = state["plugin_state"]
        progress[state["signal_date"]] = {
            "facts": groups,
            "cash_yield": None if cny is None else cny / closing,
        }
        return {"weights": None, "plugin_state": progress}
    return strategy
""",
        encoding="utf-8",
    )
    config = write_json(tmp_path / "plugin.json", {
        "plugins": [{"family": "stock_dividend_yield", "entrypoint": f"{plugin}:make"}],
    })
    registered = ok(run("plugin", "register", *project, "--plugin-config", str(config)))
    plugin_id = registered["plugins"][0]["plugin_id"]

    def campaign(snapshot_id: str) -> str:
        return ok(run(
            "campaign", "create", *project, *store, "--snapshot-id", snapshot_id,
            "--attempts", "2", "--max-seconds", "30",
            "--decision-policy", "after-close-common-v1", "--signal-cutoff", "15:30",
        ))["campaign_id"]

    def observe(campaign_id: str, submission: str) -> dict:
        request = write_json(tmp_path / f"{submission}.json", {
            "schema_version": 1, "campaign_id": campaign_id, "submission_id": submission,
            "hypothesis": "Build a stock cash yield from evidenced disclosures only",
            "strategy": {"family": "stock_dividend_yield"}, "parameters": {},
        })
        submitted = ok(run("experiment", "submit", *project, "--input", str(request), agent=True))
        receipt = ok(run(
            "experiment", "status", *project, "--campaign-id", campaign_id,
            "--submission-id", submission, agent=True,
        ))
        assert receipt["status"] == "succeeded", receipt.get("error")
        assert receipt["experiment_id"] == submitted["experiment_id"]
        assert receipt["strategy"]["plugin"]["plugin_id"] == plugin_id
        return receipt

    old_campaign = campaign(old_snapshot)
    original = observe(old_campaign, "original")
    new_snapshot = seal("updated", [*proposal, implementation, correction, unproven, protected])
    assert new_snapshot != old_snapshot
    updated = observe(campaign(new_snapshot), "updated")
    replay = observe(old_campaign, "original-replay")
    assert replay["fingerprints"] == original["fingerprints"]
    assert replay["discovery"] == original["discovery"]

    discovery = updated["discovery"]
    assert discovery["snapshot_id"] == new_snapshot
    assert discovery["stock_pool"] == payload["stock_pool"]
    assert not discovery["fills"]  # This is disclosure research, not a settlement sample.
    history = discovery["strategy_state"]["plugin_state"]
    old_history = original["discovery"]["strategy_state"]["plugin_state"]
    visibility = {
        "2024-01-01": [], "2024-01-02": [],
        "2024-01-03": ["proposal"], "2024-01-04": ["proposal"],
        "2024-01-05": ["implementation", "proposal"],
        "2024-01-06": ["implementation", "proposal"],
        "2024-01-07": ["implementation", "proposal"],
        "2024-01-08": ["implementation", "proposal"],
        "2024-01-09": ["correction", "implementation", "proposal"],
        "2024-01-10": ["correction", "implementation", "proposal"],
        "2024-01-11": ["correction", "implementation", "proposal"],
    }
    assert {
        day: [group["stage"] for group in point["facts"]] for day, point in history.items()
    } == visibility
    assert all(
        group["symbol"] == "600001" and group["event_id"] == "600001-2023-results"
        for point in history.values() for group in point["facts"]
    )
    assert {day: history[day] for day in visibility if day <= "2024-01-08"} == {
        day: point for day, point in old_history.items() if day <= "2024-01-08"
    }

    early_proposal, = history["2024-01-03"]["facts"]
    assert early_proposal["conflict_fields"] == ["currency"]
    assert {item["source"] for item in early_proposal["observations"]} == {
        "issuer", "exchange", "foreign-filing",
    }
    proposal_view, = history["2024-01-04"]["facts"]
    by_source = {item["source"]: item for item in proposal_view["observations"]}
    assert {
        source: (item["currency"], item["amount_per_share"]) for source, item in by_source.items()
    } == {
        "issuer": ("USD", 0.5), "exchange": ("USD", 0.5),
        "vendor": ("USD", 0.6), "foreign-filing": ("HKD", 3.9),
    }
    assert proposal_view["conflict_fields"] == ["currency", "amount_per_share"]
    issuer = by_source["issuer"]
    assert issuer["missing_fields"] == ["record_date", "ex_date", "pay_date"]
    assert issuer["availability_evidence"] == "synthetic issuer release 1"
    assert history["2024-01-03"]["cash_yield"] is None

    issued, = history["2024-01-05"]["facts"][0]["observations"]
    assert issued == {**implementation, "amount_per_share": 0.5, "missing_fields": ["pay_date"]}
    revised, = history["2024-01-09"]["facts"][0]["observations"]
    assert revised == {**correction, "amount_per_share": 0.5, "missing_fields": []}
    assert history["2024-01-05"]["cash_yield"] == pytest.approx(0.30 / 13.1)
    assert history["2024-01-09"]["cash_yield"] == pytest.approx(0.40 / 13.1)
    assert old_history["2024-01-09"]["cash_yield"] == pytest.approx(0.30 / 13.1)

    receipts = {
        name: {
            "experiment_id": receipt["experiment_id"],
            "campaign_id": receipt["campaign_id"],
            "snapshot_id": receipt["discovery"]["snapshot_id"],
            "partition_content_hash": receipt["fingerprints"]["partition"],
            "file": str(write_json(tmp_path / f"{name}-receipt.json", receipt)),
        }
        for name, receipt in (("original", original), ("updated", updated), ("replay", replay))
    }
    print(json.dumps({
        "plugin_id": plugin_id,
        "receipts": receipts,
        "cash_yields": {
            day: history[day]["cash_yield"] for day in ("2024-01-03", "2024-01-05", "2024-01-09")
        },
    }))
