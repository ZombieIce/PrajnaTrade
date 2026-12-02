"""Operator-only data replay and formal Validation with offline synthetic stocks."""

import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from cli_helpers import assert_hex, cli, digest, ok, write_json
from cli_helpers import subprocess_cli as run
from test_discovery_split_cli import v2_round_input
from test_formal_validation_cli import trusted_receipt
from test_research_loop_cli import version_input

CORE, OTHER = "600001", "000001"
START = date(2024, 6, 3)

def write_market_response(directory: Path) -> tuple[Path, list[str]]:
    dates = (START + timedelta(days=offset) for offset in range(28))
    sessions = [day.isoformat() for day in dates if day.weekday() < 5]
    evidence = []

    def write(name, kind, payload, available_at):
        path = write_json(directory / f"{name}.json", payload)
        evidence.append({
            "path": path.name, "kind": kind, "source": f"synthetic:{name}",
            "available_at": available_at, "collected_at": "2024-07-01T10:00:00+08:00",
        })

    write("calendar", "exchange_calendar", {"sessions": sessions}, "2024-06-01T09:00:00+08:00")
    securities = []
    for symbol, exchange, regular in ((CORE, "SSE", 10), (OTHER, "SZSE", 5)):
        bars = []
        previous = regular
        for index, day in enumerate(sessions):
            ex_day = symbol == CORE and index == 16
            price = 9 if ex_day or (symbol == CORE and index == 17) else regular
            if symbol == CORE and index >= 18:
                price = 9.5
            bars.append({
                "date": day, "open": price, "high": price, "low": price, "close": price,
                "volume": 100000, "previous_close": previous,
                **({"ex_right_reference": 9} if ex_day else {}),
            })
            previous = price
        write(symbol, "price_archive", {
            "symbol": symbol, "exchange": exchange, "price_basis": "unadjusted",
            "volume_unit": "shares", "bars": bars,
        }, sessions[-1] + "T15:00:00+08:00")
        securities.append({"symbol": symbol, "exchange": exchange, "lot_size": 100})
    write("implementation", "dividend_announcement", {
        "symbol": CORE, "event_id": "synthetic-cash-1", "stage": "implementation",
        "security_class": "A_share", "currency": "CNY", "amount_unit": "per_10_shares", "amount": 10,
        "record_date": sessions[15], "ex_date": sessions[16], "pay_date": sessions[18],
    }, sessions[14] + "T10:00:00+08:00")
    return write_json(directory / "input.json", {
        "schema_version": 1, "data_kind": "synthetic", "evidence": evidence,
        "stock_pool": {
            "version": "synthetic-data-golden-v1", "execution_policy": "actual-open-lot-v1",
            "securities": securities,
        },
    }), sessions


def test_operator_data_commands_archive_and_export_the_build(tmp_path: Path) -> None:
    input_path, sessions = write_market_response(tmp_path / "incoming")
    data_root = tmp_path / "data"
    data = ("--data-root", str(data_root))
    agent_commands = cli("--help", agent=True).stdout.split("{", 1)[1].split("}", 1)[0].split(",")
    assert "data" not in agent_commands
    for command in ("sync", "verify", "export-snapshot"):
        assert cli("data", command, "--help", agent=True).returncode == 2

    sync_args = ("data", "sync", *data, "--input", str(input_path))
    synced = ok(cli(*sync_args))
    build_id = synced["build_id"]
    assert_hex(build_id)
    assert ok(cli(*sync_args))["build_id"] == build_id
    manifest = ok(cli("data", "verify", *data, "--build-id", build_id))
    assert manifest["data_kind"] == "synthetic"
    assert manifest["quality"]["common_range"] == {"start": sessions[0], "end": sessions[-1]}
    assert manifest["quality"]["sessions"] == 20
    assert set(manifest["tables"]) == {"calendar", "raw_bars", "dividend_facts", "corporate_actions", "derived"}
    announcement, = [row for row in manifest["evidence"] if row["kind"] == "dividend_announcement"]
    raw = input_path.with_name("implementation.json").read_bytes()
    assert announcement["sha256"] == hashlib.sha256(raw).hexdigest()
    assert announcement["source"] == "synthetic:implementation"
    assert announcement["available_at"] == sessions[14] + "T10:00:00+08:00"
    assert announcement["collected_at"] == "2024-07-01T10:00:00+08:00"
    assert (data_root / announcement["archive_path"]).read_bytes() == raw
    for item in input_path.parent.iterdir():
        item.unlink()

    output = tmp_path / "snapshot.json"
    exported = ok(cli("data", "export-snapshot", *data, "--output", str(output)))
    assert exported["build_id"] == build_id
    assert exported["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
    snapshot = json.loads(output.read_bytes())
    assert snapshot["schema_version"] == 1 and snapshot["data_kind"] == "synthetic"
    fact, = snapshot["dividend_facts"]
    action, = snapshot["corporate_actions"]
    assert fact["amount_unit"] == "per_10_shares" and fact["cash_per_share_cny"] == 1
    assert action["cash_per_share"] == 1 and action["event_id"] == fact["event_id"]
    assert action["evidence_ids"] == fact["evidence_ids"] == [announcement["id"]]
    parquet = data_root / manifest["tables"]["raw_bars"]["path"]
    assert pq.ParquetFile(parquet).read(columns=["close"], use_threads=False).column("close").to_pylist().count(9) == 2
    assert hashlib.sha256(parquet.read_bytes()).hexdigest() == manifest["tables"]["raw_bars"]["sha256"]


def test_original_announcement_bytes_are_verified_after_local_inputs_disappear(tmp_path: Path) -> None:
    source, _ = write_market_response(tmp_path / "incoming")
    descriptor = json.loads(source.read_bytes())
    original = b"%PDF-1.7\n% Synthetic issuer notice\n\x00\xff"
    original_path = source.with_name("notice.pdf")
    original_path.write_bytes(original)
    descriptor["evidence"][-1]["original_path"] = original_path.name
    write_json(source, descriptor)
    data_root = tmp_path / "data"
    data = ("--data-root", str(data_root))
    built = ok(cli("data", "sync", *data, "--input", str(source)))
    verify = ("data", "verify", *data, "--build-id", built["build_id"])
    for item in source.parent.iterdir():
        item.unlink()
    announcement, = [row for row in ok(cli(*verify))["evidence"] if row["kind"] == "dividend_announcement"]
    archived = announcement["original"]
    assert archived["sha256"] == hashlib.sha256(original).hexdigest()
    assert archived["sha256"] != announcement["sha256"]
    archived_path = data_root / archived["archive_path"]
    assert archived_path.read_bytes() == original
    archived_path.write_bytes(original + b"changed")
    failed = cli(*verify)
    assert failed.returncode != 0 and "original evidence" in failed.stderr + failed.stdout


def test_two_stock_data_to_formal_validation_receipt(tmp_path: Path) -> None:
    incoming, sessions = write_market_response(tmp_path / "incoming")
    trailing = sessions[14:]
    data = ("--data-root", str(tmp_path / "data"))
    snapshot_path = tmp_path / "snapshot.json"
    export = ("data", "export-snapshot", *data, "--output", str(snapshot_path))
    synced = ok(run("data", "sync", *data, "--input", str(incoming)))
    build = ("--build-id", synced["build_id"])
    verified = ok(run("data", "verify", *data, *build))
    assert ok(run(*export, *build))["build_id"] == verified["build_id"]
    snapshot = json.loads(snapshot_path.read_bytes())
    assert [row["value"] for row in snapshot["derived"] if row["symbol"] == CORE] == [
        *([10] * 18), 95 / 9, 95 / 9,
    ]

    snapshots = ("--store", str(tmp_path / "snapshots"))
    project = ("--project", str(tmp_path / "project"))
    trusted = ("--store", str(tmp_path / "trusted"))
    auth = ("--authorization-id", "synthetic-golden-127")
    seal = (
        "snapshot", "seal", *snapshots, "--input", str(snapshot_path), "--full-history", *auth,
        "--authorized-start", sessions[0], "--authorized-end", sessions[-1],
    )
    sealed = ok(run(*seal))
    snapshot_id = sealed["snapshot_id"]
    assert_hex(snapshot_id)
    manifest = ok(run("snapshot", "manifest", *snapshots, "--id", snapshot_id))
    assert manifest["authorized_history"]["range"]["sessions"] == 20

    plugin = tmp_path / "synthetic_strategies.py"
    plugin.write_text("""
def candidate(params):
    def strategy(history, state):
        day = state["signal_date"]
        known = {item["event_id"] for item in state["dividend_facts"]}
        assert ("synthetic-cash-1" in known) == (day >= "2024-06-21")
        if any(state["shares"].values()):
            return None
        return {"purpose_orders": {
            "600001": {"purpose": "core", "side": "buy", "amount": 2000},
            "000001": {"purpose": "core", "side": "buy", "amount": 500},
        }}
    return strategy

def baseline(params):
    def strategy(history, state):
        if any(state["shares"].values()):
            return None
        return {"purpose_orders": {
            "600001": {"purpose": "core", "side": "buy", "amount": 1000},
        }}
    return strategy
""", encoding="utf-8")
    config = ("--plugin-config", str(write_json(tmp_path / "plugins.json", {"plugins": [
        {"family": "synthetic127_candidate", "entrypoint": f"{plugin.name}:candidate"},
        {"family": "synthetic127_baseline", "entrypoint": f"{plugin.name}:baseline"},
    ]})))
    baseline = write_json(tmp_path / "baseline.json", {"family": "synthetic127_baseline"})
    ok(run("project", "init", *project))
    ok(run("plugin", "register", *project, *config))
    campaign = ok(run(
        "campaign", "create", *project, *snapshots, "--snapshot-id", snapshot_id,
        "--attempts", "1", "--max-seconds", "30", "--initial-cash", "3000",
        "--transaction-cost-bps", "0", "--discovery-split", "70/30",
        "--decision-policy", "after-close-common-v1", "--discovery-warmup-sessions", "1",
        "--dividend-baseline-strategy", str(baseline), *config,
    ))
    assert campaign["dividend_baseline"]["kind"] == "researcher_confirmed_plugin"
    experiment_input = write_json(tmp_path / "experiment.json", {
        "schema_version": 1, "campaign_id": campaign["campaign_id"], "submission_id": "golden-127",
        "hypothesis": "Reconcile a gross cash dividend on twice the baseline position.",
        "strategy": {"family": "synthetic127_candidate"}, "parameters": {},
    })
    experiment = ok(run("experiment", "submit", *project, "--input", str(experiment_input), agent=True))
    assert experiment["status"] == "succeeded", experiment.get("error")
    assert experiment["discovery"]["end_date"] == sessions[13]
    round_input = write_json(tmp_path / "round.json", v2_round_input(limit=1))
    opened = ok(run(
        "round", "open", *project, *trusted, *auth, "--campaign-id", campaign["campaign_id"],
        "--direction-key", "synthetic-127", "--name", "Synthetic data replay #127",
        "--input", str(round_input),
    ))
    round_id = ("--round-id", opened["round_id"])
    locked_input = write_json(tmp_path / "version.json", version_input(experiment["experiment_id"]))
    locked = ok(run(
        "round", "submit", *project, *round_id, "--submission-id", "golden-127",
        "--input", str(locked_input), agent=True,
    ))
    status = ("round", "status", *project, *round_id)
    validation = (
        "round", "validate", *project, *trusted, *round_id, "--version-id", locked["version_id"],
        "--snapshot-store", snapshots[1], *config,
    )

    # The three operator data commands are independent of the locked round.
    for command in (
        ("data", "sync", *data, "--input", str(incoming)), ("data", "verify", *data, *build), (*export, *build),
    ):
        assert run(*command, agent=True).returncode == 2
        assert ok(run(*command))["build_id"] == synced["build_id"]
    assert run(*validation, agent=True).returncode == 2
    assert ok(run(*status, agent=True))["validation_allowance"]["automatic_used"] == 0

    formal = ok(run(*validation))
    assert formal["outcome"] == "passed", formal["checks"]
    assert formal["validation_kind"] == "trailing_validation"
    assert formal["allowance"]["automatic_used"] == 1
    assert formal["scoring"]["start"] == formal["warmup"]["first_ready_date"] == trailing[0]
    assert formal["development"]["sessions"] == 14 and formal["trailing"]["sessions"] == 6
    assert formal["provenance"]["snapshot_id"] == snapshot_id
    assert formal["provenance"]["dividend_baseline"] == campaign["dividend_baseline"]
    execution_pool = formal["provenance"]["execution_rules"]["stock_universe"]["stock_pool"]
    assert execution_pool == snapshot["stock_pool"] and "dividend_tax_policy" not in execution_pool
    assert_hex(formal["validation_id"])
    assert_hex(formal["receipt_hash"])
    receipt = trusted_receipt({"store": Path(trusted[1])}, formal["validation_id"])
    assert receipt["receipt_hash"] == formal["receipt_hash"] == digest({
        key: value for key, value in receipt.items() if key != "receipt_hash"
    })

    # Independently worked balances in CNY: (cash, receivable, NAV, payment).
    ledger = {
        "candidate": [
            (3000, 0, 3000, 0), (500, 0, 3000, 0), (500, 200, 3000, 0),
            (500, 200, 3000, 0), (700, 0, 3100, 200), (700, 0, 3100, 0),
        ],
        "benchmark": [
            (3000, 0, 3000, 0), (2000, 0, 3000, 0), (2000, 100, 3000, 0),
            (2000, 100, 3000, 0), (2100, 0, 3050, 100), (2100, 0, 3050, 0),
        ],
    }
    for side, core, other in (("candidate", 200, 100), ("benchmark", 100, 0)):
        points = receipt["curves"][side]
        assert [point["date"] for point in points] == trailing
        for index, (point, expected) in enumerate(zip(points, ledger[side], strict=True)):
            dividends = point["dividends"]
            assert (point["cash"], point["dividend_receivables"], point["nav"],
                    sum(row["amount"] for row in dividends["payments"])) == expected
            assert point["holdings"][CORE]["quantity"] == (core if index else 0)
            assert point["holdings"][OTHER]["quantity"] == (other if index else 0)
            assert dividends["cash_total"] == (core if index >= 4 else 0)
        fills = formal["runs"][side]["fills"]
        assert {(fill["date"], fill["symbol"], fill["side"], fill["quantity"], fill["price"]) for fill in fills} == {
            (trailing[1], CORE, "buy", core, 10),
            *({(trailing[1], OTHER, "buy", other, 5)} if other else set()),
        }
    assert formal["summary"]["delta"]["total_return"] == pytest.approx(50 / 3000)
    repeat = ok(run(*validation))
    assert repeat["reused"] and repeat["receipt_hash"] == formal["receipt_hash"]
    assert repeat["allowance"]["automatic_used"] == 1
    published = ok(run(*status, agent=True))["submissions"][0]["validation"]
    assert published["validation_id"] == formal["validation_id"]
    assert not {"curves", "runs", "signals"} & published.keys()
    print(f"Snapshot {snapshot_id} | Validation {formal['validation_id']} | receipt {formal['receipt_hash']}")
