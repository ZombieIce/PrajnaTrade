import pytest
from test_snapshot_cli import _fixture  # noqa: PLC2701

from prajnatrade.snapshot import _hash, _prepare  # noqa: PLC2701


def test_synthetic_stock_pool_is_sealed_and_content_addressed() -> None:
    payload = _fixture()
    symbols = ("600001", "000001")
    mapping = dict(zip(("511260", "518880"), symbols, strict=True))
    payload["stock_pool"] = {
        "version": "synthetic-stocks-v1",
        "securities": [
            {"symbol": symbols[0], "exchange": "SSE", "lot_size": 100},
            {"symbol": symbols[1], "exchange": "SZSE", "lot_size": 100},
        ],
        "execution_policy": "actual-open-lot-v1",
    }
    payload["raw_price_basis"] = "unadjusted"
    payload["symbol_coverage"] = {
        mapping[symbol]: interval for symbol, interval in payload["symbol_coverage"].items()
        if symbol in mapping
    }
    for kind in ("raw_bars", "derived"):
        payload[kind] = [
            {**row, "symbol": mapping[row["symbol"]]}
            for row in payload[kind] if row["symbol"] in mapping
        ]
    manifest, _ = _prepare(payload)
    first = _hash(manifest)
    assert _hash(_prepare(payload)[0]) == first
    assert manifest["symbols"] == sorted(symbols)
    assert manifest["stock_pool"] == payload["stock_pool"]
    assert manifest["raw_price_basis"] == "unadjusted"
    assert set(manifest["coverage"]) == set(symbols)
    payload["raw_bars"][0]["symbol"] = "600999"
    with pytest.raises(ValueError, match="600999.*outside the pool"):
        _prepare(payload)
    payload["raw_bars"][0]["symbol"] = symbols[0]
    payload["stock_pool"]["version"] = "synthetic-stocks-v2"
    assert _hash(_prepare(payload)[0]) != first
    payload["raw_price_basis"] = "adjusted"
    with pytest.raises(ValueError, match="unadjusted"):
        _prepare(payload)


def test_legacy_etf_snapshot_fingerprint_is_unchanged() -> None:
    manifest, _ = _prepare(_fixture())
    assert _hash(manifest) == "f8946afab7ab9f17d396830619941433d39b03105833d64e7d917aef2299d3b6"


def test_development_fingerprint_excludes_facts_first_available_after_cutoff():
    from test_stock_discovery_cli import stock_snapshot

    from prajnatrade.decision_window import normalize_decision_policy
    from prajnatrade.snapshot import discovery_split

    content = stock_snapshot()
    content = {key: content[key] for key in ("calendar", "raw_bars", "corporate_actions", "derived")}
    original = discovery_split(content)
    last_day = original["development"]["end"]
    late = {
        "date": last_day, "available_at": f"{last_day}T17:00:00+08:00",
        "availability_evidence": "verified local disclosure",
        "symbol": "600001", "event_id": "test", "stage": "implementation",
    }
    amended = discovery_split({**content, "dividend_facts": [late]})
    assert amended["development"] == original["development"]
    assert amended["trailing"]["content_hash"] != original["trailing"]["content_hash"]
    assert discovery_split({**content, "dividend_facts": []})["development"] == original["development"]
    timely = {**late, "available_at": f"{last_day}T15:00:00+08:00"}
    assert discovery_split({**content, "dividend_facts": [timely]})["development"] != original["development"]
    policy = normalize_decision_policy("after-close-common-v1", signal_cutoff="17:00")
    assert discovery_split(
        {**content, "dividend_facts": [late]}, decision_policy=policy,
    )["development"] != original["development"]

def test_local_real_stock_schema_seals_and_replays_without_opening_protected_partitions(tmp_path):
    from cli_helpers import cli, ok, write_json
    from test_actual_open_cli import schema_v3_fixture
    from test_discovery_split_cli import v2_round_input
    from test_research_loop_cli import version_input
    from test_stock_discovery_cli import stock_snapshot

    payload = schema_v3_fixture()
    pool = stock_snapshot()["stock_pool"]
    symbols = {"511260": "600001", "518880": "000001"}
    payload["stock_pool"] = pool
    payload["symbol_coverage"] = {symbol: payload["symbol_coverage"][key] for key, symbol in symbols.items()}
    for kind in ("raw_bars", "derived"):
        payload[kind] = [row for row in payload[kind] if row["symbol"] in symbols]
        for row in payload[kind]:
            row["symbol"] = symbols[row["symbol"]]
    payload["corporate_actions"] = []
    payload["dividend_facts"] = [{
        "symbol": "600001", "event_id": "fixture-proposal", "stage": "proposal",
        "date": "2024-01-08", "available_at": "2024-01-08T16:00:00+08:00",
        "collected_at": "2024-01-09T12:00:00+08:00", "availability_evidence": "fixture only",
        "source": "synthetic issuer", "security_class": "A_share", "currency": "CNY",
        "amount": 1, "amount_unit": "per_10_shares",
    }]

    def run(*args, **kwargs):
        return cli(*args, use_subprocess=True, **kwargs)

    store = ("--store", str(tmp_path / "snapshots"))
    sealed = ok(run("snapshot", "seal", *store, "--input",
                    str(write_json(tmp_path / "local-input.json", payload))))
    sid = sealed["snapshot_id"]
    receipt = ok(run("snapshot", "read", *store, "--id", sid, "--partition", "discovery"))
    assert receipt["data_kind"] == "real"
    assert {row["symbol"] for row in receipt["data"]["raw_bars"]} == set(symbols.values())
    assert len(receipt["data"]["calendar"]) == 9
    for partition in ("validation", "final_holdout"):
        denied = run("snapshot", "read", *store, "--id", sid, "--partition", partition)
        assert denied.returncode == 2 and "limited to Discovery" in denied.stderr

    project = ("--project", str(tmp_path / "project"))
    ok(run("project", "init", *project))
    (tmp_path / "allocation.py").write_text(
        "def make(params):\n"
        "    return lambda history, state: {'600001': 0.5, '000001': 0.5}\n",
        encoding="utf-8",
    )
    config = write_json(tmp_path / "plugins.json", {
        "plugins": [{"family": "stock_allocation", "entrypoint": "allocation.py:make"}],
    })
    ok(run("plugin", "register", *project, "--plugin-config", str(config)))
    campaign = ok(run(
        "campaign", "create", *project, *store, "--snapshot-id", sid,
        "--attempts", "2", "--max-seconds", "30", "--initial-cash", "10000",
    ))
    assert campaign["execution_rules"]["stock_universe"]["stock_pool"] == pool
    experiments = []
    for submission_id in ("first", "replay"):
        experiments.append(ok(run("experiment", "submit", *project, "--input", str(write_json(
            tmp_path / "experiment.json", {
                "schema_version": 1, "campaign_id": campaign["campaign_id"],
                "submission_id": submission_id, "hypothesis": "Replay synthetic prices in the real schema.",
                "strategy": {"family": "stock_allocation"}, "parameters": {},
            },
        )), agent=True)))
    assert experiments[0]["status"] == experiments[1]["status"] == "succeeded"
    assert experiments[0]["discovery"] == experiments[1]["discovery"]
    assert {fill["symbol"] for fill in experiments[0]["discovery"]["fills"]} == set(symbols.values())
    assert all(fill["open_evidence"]["evidence_id"] == "prices-2024"
               for fill in experiments[0]["discovery"]["fills"])

    authorized = ok(run(
        "snapshot", "seal", *store, "--input", str(tmp_path / "local-input.json"),
        "--full-history", "--authorization-id", "stock-real-schema-fixture",
        "--authorized-start", "2024-01-02", "--authorized-end", "2024-01-11",
    ))["snapshot_id"]
    development = ok(run("snapshot", "read", *store, "--id", authorized, "--partition", "discovery"))
    assert [row["date"] for row in development["data"]["calendar"]] == [
        f"2024-01-{day:02d}" for day in range(2, 9)
    ]
    assert "dividend_facts" not in development["data"]
    create = (
        "campaign", "create", *project, *store, "--snapshot-id", authorized, "--attempts", "2",
        "--max-seconds", "30", "--initial-cash", "10000", "--discovery-split", "70/30",
    )
    refused = run(*create)
    assert refused.returncode == 2 and "researcher-confirmed" in refused.stderr
    configured = ok(run(
        *create, "--plugin-config", str(config), "--dividend-baseline-strategy",
        str(write_json(tmp_path / "baseline.json", {"family": "stock_allocation"})),
    ))
    trusted = ("--store", str(tmp_path / "trusted"))
    candidate = ok(run("experiment", "submit", *project, "--input", str(write_json(
        tmp_path / "split-experiment.json", {
            "schema_version": 1, "campaign_id": configured["campaign_id"], "submission_id": "split",
            "hypothesis": "Replay only authorized development prices.",
            "strategy": {"family": "stock_allocation"}, "parameters": {},
        },
    )), agent=True))
    assert candidate["status"] == "succeeded"
    assert candidate["discovery"]["end_date"] == "2024-01-08"
    opened = ok(run(
        "round", "open", *project, *trusted, "--campaign-id", configured["campaign_id"],
        "--name", "Real-schema fixture", "--direction-key", "real-schema-fixture",
        "--authorization-id", "stock-real-schema-fixture",
        "--input", str(write_json(tmp_path / "round.json", v2_round_input(limit=1))),
    ))
    round_args = ("--round-id", opened["round_id"])
    version = ok(run(
        "round", "submit", *project, *round_args, "--submission-id", "split", "--input",
        str(write_json(tmp_path / "version.json", version_input(candidate["experiment_id"]))),
        agent=True,
    ))
    validation_args = (
        "round", "validate", *project, *trusted, *round_args, "--version-id", version["version_id"],
        "--snapshot-store", store[1], "--plugin-config", str(config),
    )
    assert run(*validation_args, agent=True).returncode == 2
    validation = ok(run(*validation_args))
    assert validation["outcome"] == "passed", validation["checks"]
    assert validation["scoring"]["start"] == "2024-01-09"
    assert validation["summary"]["delta"]["total_return"] == 0
