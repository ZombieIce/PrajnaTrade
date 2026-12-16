"""Independent universe operator and Discovery export over synthetic local inputs."""

import json

import pytest
from cli_helpers import assert_hex, module_cli, offline_env
from universe_helpers import B_FILTER, SMALL, bind_selection, selection_build, universe_cli

invoke = pytest.fixture(universe_cli)
pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_fixed_versions_reusable_without_strategy_and_no_implicit_latest(tmp_path, invoke):
    base = ["--universe", "pair"]
    create = ["create", *base, "--symbols"]
    first = invoke(tmp_path, *create, "513300", "000066")
    assert_hex(first["version"])
    assert first == invoke(tmp_path, *create, "000066", "513300")
    second = invoke(tmp_path, *create, "000066")
    assert second["version"] != first["version"]
    assert invoke(tmp_path, "version", *base, "--version", first["version"]) == first
    assert "duplicate" in invoke(tmp_path, *create, "000066", "000066", code=2)["error"]
    assert "error" in invoke(tmp_path, "create", "--universe", "../pool", "--symbols", "000066", code=2)
    assert not (tmp_path / "PrajnaStrategies").exists()


def make_build(ws, *, narrow=False):
    from hashlib import sha256

    from cli_helpers import repo_root

    from prajna_core.data.daily_builds import build_daily
    from prajna_core.data.market_versions import import_daily

    sample = json.loads((repo_root() / "examples/daily-synthetic.json").read_text())
    stock = sample["securities"]["000066"]
    sample["securities"].update({
        "600083": {**stock, "delisting": "2026-11-26", "delisting_announced_at": "2026-11-25T17:30:00+08:00"},
        "000004": {**stock, "listing": "2026-11-26"},
        "000540": {**stock, "listing": "2026-11-27"},
    })
    sample["securities"]["600083"]["exchange"] = "SSE"
    if narrow:
        sample["calendar"]["2026-11-26"] = ["SZSE"]
        sample["status"] = sample["status"][:-1]
    path = ws / "sample.json"
    path.write_text(json.dumps(sample))
    data = ws / "PrajnaData"
    market = import_daily(data, path, sha256(path.read_bytes()).hexdigest())
    return build_daily(data, market["version_id"], symbols=list(sample["securities"]),
                       fields=["volume", "etf_volume"], start="2026-11-25",
                       end="2026-11-27", as_of=sample["collected_at"])["build_id"]


def test_market_keeps_missing_retired_and_st_but_not_future_members(tmp_path, capsys, invoke):
    from cli_helpers import data_report

    build = make_build(tmp_path)
    pool = invoke(tmp_path, "create", "--universe", "main", "--market", "cn_main_board")
    bind = ["bind", "--universe", "main", "--version", pool["version"], "--build", build, "--name", "pilot"]
    cycle = invoke(tmp_path, *bind)
    assert cycle["development"] == ["2026-11-25", "2026-11-26"]
    assert cycle["validation"] == ["2026-11-27"]
    assert invoke(tmp_path, *bind) == cycle
    grant = ["--name", "pilot", "--cycle", cycle["cycle_id"]]
    run = module_cli("prajna_core.universe", "export", *grant, cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0, run.stderr or run.stdout
    result = json.loads(run.stdout)
    assert result["data_kind"] == "synthetic" and result["scope"] == "development"
    assert [[r["symbol"] for r in day["members"]] for day in result["days"]] == [
        ["000066", "600083"], ["000004", "000066"],
    ]
    for item in ("000540", "513300", "2026-11-27", build, pool["version"], cycle["cycle_id"], str(tmp_path)):
        assert item not in json.dumps(result)
    assert "error" in invoke(tmp_path, "export", *grant, "--date", "2026-11-27", code=2)
    assert "error" in invoke(tmp_path, "export", *grant[:-1], build, code=2)
    assert "error" in data_report(tmp_path, capsys, "project-daily", *grant, code=2)


def history_args(tmp_path, rows, fmt="csv"):
    from hashlib import sha256

    import pyarrow as pa
    import pyarrow.parquet as pq

    fields = ["symbol", "exchange", "effective_from", "effective_to", "available_at"]
    source = tmp_path / f"members.{fmt}"
    if fmt == "csv":
        source.write_text("\n".join(",".join(r) for r in [fields, *rows]))
    else:
        pq.write_table(pa.Table.from_pylist([dict(zip(fields, row, strict=True)) for row in rows]), source)
    return ["create", "--universe", "outside", "--history", source, "--data-kind", "synthetic",
            "--license", "fixture", "--source", "fixture", "--collected-at", "2026-11-28T09:00:00+08:00",
            "--sha256", sha256(source.read_bytes()).hexdigest()]


@pytest.mark.parametrize("fmt", ["csv", "parquet"])
def test_imported_members_must_be_both_effective_and_known_at_cutoff(tmp_path, invoke, fmt):
    build = make_build(tmp_path)
    rows = [
        ("000066", "SZSE", "2026-11-25", "", "2026-11-25T07:31:01Z"),
        ("600083", "SSE", "2026-11-25", "2026-11-26", "2026-11-25T15:31:00+08:00"),
        ("000004", "SZSE", "2026-11-26", "", "2026-11-25"),
        ("000540", "SZSE", "2026-11-27", "", "2026-11-25"),
    ]
    args = history_args(tmp_path, rows, fmt)
    version = invoke(tmp_path, *args)["version"]
    args[4].unlink()
    bind = ["bind", "--universe", "outside", "--version", version, "--build", build, "--name", "external"]
    cycle = invoke(tmp_path, *bind)
    export = ["export", "--name", "external", "--cycle", cycle["cycle_id"]]
    result = invoke(tmp_path, *export)
    assert [[r["symbol"] for r in day["members"]] for day in result["days"]] == [
        ["600083"], ["000004", "000066"],
    ]
    assert result["days"][1]["members"][1]["available_at"] == "2026-11-25T15:31:01+08:00"
    assert "000540" not in json.dumps(result)
    assert "2026-11-26" not in json.dumps(invoke(tmp_path, *export, "--date", "2026-11-25"))
    assert "frozen" in invoke(tmp_path, *bind, "--signal-cutoff", "15:32", code=2)["error"]
    changed = invoke(tmp_path, *bind[:-1], "late", "--signal-cutoff", "15:32")
    assert invoke(tmp_path, "export", "--name", "late", "--cycle", changed["cycle_id"])["days"][0]["count"] == 2
    assert invoke(tmp_path, *export) == result


@pytest.mark.parametrize(("patch", "diagnostic"), [
    ({"effective_to": "2026-11-25"}, "interval"),
    ({"effective_to": "2026-11-24"}, "interval"),
    ({"exchange": "SSE"}, "exchange"),
    ({"symbol": "66"}, "six-digit"),
    ({"available_at": "2026-11-26T15:31:00"}, "timezone"),
    ({"available_at": "2026-11-29"}, "after collection"),
    ({}, "duplicate"),
])
def test_import_never_silently_coerces_or_resolves_conflicts(tmp_path, invoke, patch, diagnostic):
    row = dict(symbol="000066", exchange="SZSE", effective_from="2026-11-25", effective_to="",
               available_at="2026-11-25")
    args = history_args(tmp_path, [tuple(row.values()), tuple({**row, **patch}.values())])
    assert diagnostic in invoke(tmp_path, *args, code=2)["error"]
    assert not (tmp_path / "PrajnaUniverse").exists()


def test_definitions_reject_aliased_roots_and_unsafe_sources(tmp_path, invoke):
    destination = tmp_path / "assets"
    destination.mkdir(mode=0o700)
    base = ["create", "--universe", "one", "--symbols", "000066"]
    root = tmp_path / "PrajnaUniverse"
    assert "error" in invoke(tmp_path, *base, "--data-root", root / "data", code=2)
    root.symlink_to(destination)
    assert "error" in invoke(tmp_path, *base, code=2)
    assert not list(destination.iterdir())
    root.unlink()
    args = history_args(tmp_path, [("000066", "SZSE", "2026-11-25", "", "2026-11-25")])
    link = tmp_path / "link.csv"
    link.symlink_to(args[4])
    assert "error" in invoke(tmp_path, *args[:4], link, *args[5:], code=2)
    assert "SHA-256" in invoke(tmp_path, *args[:-1], "f" * 64, code=2)["error"]
    assert not root.exists()


def test_fixed_grant_rejects_widening_other_cycle_and_modified_definition(tmp_path, invoke, capsys):
    from cli_helpers import data_report

    build = make_build(tmp_path)
    create = ["create", "--universe", "pair", "--symbols"]
    bind = ["bind", "--universe", "pair", "--name", "bound", "--build", build, "--version"]
    invalid = invoke(tmp_path, *create, "600000")
    assert "outside" in invoke(tmp_path, *bind, invalid["version"], code=2)["error"]
    version = invoke(tmp_path, *create, "000066", "513300")["version"]
    cycle = invoke(tmp_path, *bind, version)
    result = invoke(tmp_path, "export", "--name", "bound", "--cycle", cycle["cycle_id"])
    assert [day["count"] for day in result["days"]] == [2, 2]
    other = data_report(tmp_path, capsys, "cycle-daily", "--build", build, "--name", "quotes",
                        "--symbols", "000066", "--fields", "volume")
    for name, key in (("quotes", other["cycle_id"]), ("quotes", cycle["cycle_id"]),
                      ("bound", other["cycle_id"]), ("bound", cycle["dev_snapshot_id"])):
        assert "error" in invoke(tmp_path, "export", "--name", name, "--cycle", key, code=2)
    before = invoke(tmp_path, "version", "--universe", "pair", "--version", version)
    path, = (tmp_path / "PrajnaUniverse").rglob(before["version"])
    path.write_text("tampered")
    blocked = invoke(tmp_path, "export", "--name", "bound", "--cycle", cycle["cycle_id"], code=2)
    assert "days" not in blocked and str(tmp_path) not in json.dumps(blocked)


def test_import_archived_and_checked_across_external_migration(tmp_path, capsys, invoke):
    from cli_helpers import data_report

    build = make_build(tmp_path)
    args = history_args(tmp_path, [("000066", "SZSE", "2026-11-25", "", "2026-11-25")])
    version = invoke(tmp_path, *args)["version"]
    cycle = invoke(tmp_path, "bind", "--universe", "outside", "--version", version, "--name", "imported",
                   "--build", build)
    query = ["export", "--name", "imported", "--cycle", cycle["cycle_id"]]
    expected = invoke(tmp_path, *query)
    assert [day["count"] for day in expected["days"]] == [0, 1]
    target = tmp_path / "external"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", target)
    assert invoke(tmp_path, *query, "--data-root", target) == expected
    path, = target.rglob(args[-1])
    path.write_text("tampered")
    assert "days" not in invoke(tmp_path, *query, "--data-root", target, code=2)
    assert invoke(tmp_path, *query) == expected


def test_ambiguous_or_conflicting_workspace_and_grant_options_fail_before_writes(tmp_path):
    from prajna_core.universe.cli import main

    with pytest.raises(SystemExit, match="2"):
        main(["create", "--workspace", str(tmp_path), "--universe", "one", "--symbols", "000066",
              "--symbols", "513300"])
    assert not (tmp_path / "PrajnaUniverse").exists()


def test_market_day_never_gives_a_closed_venue_a_session(tmp_path, invoke):
    build = make_build(tmp_path, narrow=True)
    create = invoke(tmp_path, "create", "--universe", "funds", "--market", "cn_etf")
    cycle = invoke(tmp_path, "bind", "--universe", "funds", "--version", create["version"],
                   "--name", "etf", "--build", build)
    result = invoke(tmp_path, "export", "--name", "etf", "--cycle", cycle["cycle_id"])
    assert [day["count"] for day in result["days"]] == [1, 0]


def test_create_cannot_import_from_protected_workspace_even_with_a_hash(tmp_path, invoke):
    protected = tmp_path / "PrajnaData"
    protected.mkdir(mode=0o700)
    args = history_args(protected, [("000066", "SZSE", "2026-11-25", "", "2026-11-25")])
    assert "error" in invoke(tmp_path, *args, code=2)
    assert not (tmp_path / "PrajnaUniverse").exists()


def test_filtered_main_board_explains_overlaps_unknowns_and_closed_grant(tmp_path, invoke, capsys):
    from cli_helpers import data_report

    build = selection_build(tmp_path)
    query = bind_selection(tmp_path, invoke, build, "filtered", "--market", "cn_main_board_filtered")
    result = invoke(tmp_path, *query, "--date", "2024-04-30")
    day, = result["days"]
    assert day["count"] == 0 and day["selection"]["scope_count"] == 2
    step, = day["selection"]["steps"]
    assert step["excluded_by"] == {"st": ["000004"], "suspended": ["000004", "600083"],
                                    "listing_days": ["600083"]}
    assert step["missing"] == {"delisting_period": ["000004"], "st": ["600083"],
                               "listing_days": ["000004"]}
    assert step["excluded_count"] == 2 and step["overlap_count"] == 2
    for token in ("002001", "2024-05-06", "2024-05-07", query[-1], build, str(tmp_path)):
        assert token not in json.dumps(result)
    assert "days" not in invoke(tmp_path, *query, "--date", "2024-05-07", code=2)
    assert "error" in data_report(tmp_path, capsys, "project-daily", *query[1:], code=2)


def test_sixtieth_open_session_and_explicit_status_only_filter(tmp_path, invoke):
    build = selection_build(tmp_path, warmup=58)
    query = bind_selection(tmp_path, invoke, build, "filtered", "--market", "cn_main_board_filtered")
    first, = invoke(tmp_path, *query, "--date", "2024-04-29")["days"]
    assert first["count"] == 0 and first["selection"]["steps"][0]["excluded_by"]["listing_days"] == [
        "000004", "600083",
    ]
    second, = invoke(tmp_path, *query, "--date", "2024-04-30")["days"]
    # No current bar; listing day counts, as do open sessions without quotes.
    assert [m["symbol"] for m in second["members"]] == ["600083"]
    rule = {"market": "cn_main_board_filtered", "exclude": ["st", "suspended"], "min_listing_days": 0}
    basic = bind_selection(tmp_path, invoke, build, "basic", "--selection", json.dumps(rule))
    assert invoke(tmp_path, *basic, "--date", "2024-04-29")["days"][0]["count"] == 2
    assert invoke(tmp_path, *basic, "--date", "2024-04-30")["days"][0]["count"] == 1
    assert invoke(tmp_path, *basic, "--date", "2024-05-06")["days"][0]["count"] == 0


def test_set_operations_bound_to_visible_identities_and_decision_clock(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("close", "st"))
    market = {"market": "cn_main_board"}
    low = {"field": "close", "op": "le", "value": "10"}
    risk = {"field": "st", "op": "eq", "value": True}
    expression = {"difference": [
        {"intersection": [market, {"union": [low, risk]}]},
        {"complement": low, "within": market},
    ]}
    query = bind_selection(tmp_path, invoke, build, "mixed", "--selection", json.dumps(expression))
    first, = invoke(tmp_path, *query, "--date", "2024-04-29")["days"]
    assert [r["symbol"] for r in first["members"]] == ["000004"]
    assert [step["members"] for step in first["selection"]["steps"]][-2] == ["600083"]
    # At 15:30 close is not yet available. Negation must not promote unknown to true.
    negative = {"complement": low, "within": market}
    query = bind_selection(tmp_path, invoke, build, "early", "--selection", json.dumps(negative), clock="15:30")
    early, = invoke(tmp_path, *query, "--date", "2024-04-29")["days"]
    assert early["members"] == [] and early["selection"]["unknown"] == ["000004", "600083"]
    assert "days" not in invoke(tmp_path, *query, code=2)
    ungranted = invoke(tmp_path, "create", "--universe", "hidden", "--selection",
                       '{"field":"volume","op":"gt","value":"0"}')
    assert "error" in invoke(tmp_path, "bind", "--universe", "hidden", "--name", "hidden",
                             "--version", ungranted["version"], "--build", build, code=2)


def test_external_members_join_visible_index_and_industry_without_expanding_scope(tmp_path, invoke):
    from hashlib import sha256

    from cli_helpers import repo_root

    from prajna_core.data.membership import import_membership

    build = selection_build(tmp_path)
    src = repo_root() / "examples/membership-synthetic.json"
    key = import_membership(tmp_path / "PrajnaData", src, sha256(src.read_bytes()).hexdigest())["snapshot_id"]
    args = history_args(tmp_path, [
        ("000004", "SZSE", "2024-04-29", "", "2024-04-30T16:01:00+08:00"),
        ("600083", "SSE", "2024-04-29", "", "2024-04-30T16:01:01+08:00"),
    ])
    ref = invoke(tmp_path, *args)
    group = {"intersection": [{"index": "hs300", "snapshots": key, "max_age_days": 1},
                              {"industry": "旧行业", "snapshots": key}]}
    expr = {"intersection": [group, {"universe": "outside", "version": ref["version"]}]}
    query = bind_selection(tmp_path, invoke, build, "mixed", "--selection", json.dumps(expr), clock="16:01")
    run = module_cli("prajna_core.universe", *query, "--date", "2024-04-30",
                     cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0, run.stderr or run.stdout
    day, = json.loads(run.stdout)["days"]
    assert [m["symbol"] for m in day["members"]] == ["000004"]
    index, industry, _, external, _ = day["selection"]["steps"]
    assert (index["source_count"], index["excluded_count"], index["outside_main_board_count"]) == (5, 3, 2)
    assert index["coverage"] == "STALE" and "incomplete_index_roster" in index["issues"]
    assert industry["members"] == ["000004", "600083"] and industry["taxonomy_version"] == "v1"
    assert external["members"] == ["000004"]
    for token in (key, ref["version"], "600999", "688001", "300001", "002001", "2024-05-06", "16:01:01"):
        assert token not in run.stdout
    prior, = invoke(tmp_path, *query, "--date", "2024-04-29")["days"]
    assert prior["count"] == 0 and prior["selection"]["steps"][1]["quality"] == "BLOCKED"
    future, = invoke(tmp_path, *query, "--date", "2024-05-06")["days"]
    assert future["selection"]["steps"][0]["quality"] == "BLOCKED"
    assert future["selection"]["steps"][1]["unknown"] == ["000004", "002001"]
    path, = (tmp_path / "PrajnaData").rglob(key)
    path.write_text("corrupted")
    assert "days" not in invoke(tmp_path, *query, "--date", "2024-04-30", code=2)


def test_omitted_liquidation_evidence_not_false_and_disabled_exclusions_preserve_missing_bars(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended"))
    rule = {"market": "cn_main_board_filtered", "min_listing_days": 0}
    query = bind_selection(tmp_path, invoke, build, "guarded", "--selection", json.dumps(rule))
    day, = invoke(tmp_path, *query, "--date", "2024-04-29")["days"]
    assert day["selection"]["unknown"] == ["000004", "600083"] and day["members"] == []
    assert day["selection"]["quality"] == "WARNING"
    assert day["selection"]["steps"][0]["missing"] == {"delisting_period": ["000004", "600083"]}
    query = bind_selection(tmp_path, invoke, build, "explicit", "--selection", json.dumps({**rule, "exclude": []}))
    day, = invoke(tmp_path, *query, "--date", "2024-05-06")["days"]
    assert [m["symbol"] for m in day["members"]] == ["000004", "002001", "600083"]
    assert not day["selection"]["unknown"]


@pytest.mark.parametrize("bad", [
    '{"market":"cn_main_board_filtered","exclude":["st","st"]}',
    '{"market":"cn_main_board_filtered","min_listing_days":true}',
    '{"market":"cn_main_board_filtered","exclude":["price"]}',
    '{"market":"cn_main_board","market":"cn_all"}',
    '{"complement":{"market":"cn_etf"}}',
    '{"union":[{"market":"cn_all"}]}',
    '{"field":"future_open","op":"gt","value":"0"}',
    '{"field":"st","op":"eq","value":0}',
    '{"field":"amount","op":"ge","value":0.1}',
    '{"index":"hs300","snapshots":"latest"}',
    '{"universe":"outside","version":"latest"}',
])
def test_ambiguous_or_unbounded_selection_rejected(tmp_path, invoke, bad):
    assert "error" in invoke(tmp_path, "create", "--universe", "bad", "--selection", bad, code=2)
    assert not (tmp_path / "PrajnaUniverse").exists()


def pipeline_args(name, stages, **policy):
    return ["create", "--universe", name, "--selection", json.dumps(B_FILTER),
            "--pipeline", json.dumps({"stages": stages, **policy})]


def test_pipeline_cycle_is_diagnostic_only_and_draft_is_never_a_grant(tmp_path, invoke):
    cycle = [dict(SMALL, **{"from": "liquid"}), {"id": "liquid", "from": "small", "field": "volume",
                                                 "op": "gt", "value": "0"}]
    assert "cycle" in invoke(tmp_path, *pipeline_args("bad", cycle), code=2)["error"]
    draft = invoke(tmp_path, *pipeline_args("plan", cycle, state="draft"))
    assert draft["rule"]["pipeline"]["issues"] == ["dependency_cycle"]
    assert invoke(tmp_path, "version", "--universe", "plan", "--version", draft["version"]) == draft
    assert "draft" in invoke(tmp_path, "bind", "--universe", "plan", "--version", draft["version"],
                             "--build", "a"*64, "--name", "plan", code=2)["error"]


def bind_plan(ws, invoke, build, name, stages, *extra, **policy):
    definition = invoke(ws, *pipeline_args(name, stages, **policy))
    bound = invoke(ws, "bind", "--name", name, "--universe", name, "--version", definition["version"],
                   "--build", build, *extra)
    return ["export", "--name", name, "--cycle", bound["cycle_id"]]


def test_stages_rank_against_named_reference_without_resurrecting_exclusions(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended", "close", "volume"))
    expensive = {"id": "expensive", "from": "base", "field": "close", "op": "gt", "value": "10"}
    low = dict(SMALL, field="volume", take=1)
    wide = bind_plan(tmp_path, invoke, build, "wide", [expensive, low])
    narrow = bind_plan(tmp_path, invoke, build, "narrow", [expensive, {**low, "from": "expensive"}])
    first, = invoke(tmp_path, *wide, "--date", "2024-04-29")["days"]
    base, condition, ranking = first["selection"]["steps"]
    assert base["members"] == ["000004", "600083"]
    assert condition["excluded_by"] == {"condition": ["000004"]}
    assert ranking["ranks"] == {"000004": 1, "600083": 2} and first["count"] == 0
    second, = invoke(tmp_path, *narrow, "--date", "2024-04-29")["days"]
    assert second["selection"]["steps"][-1]["ranks"] == {"600083": 1}
    assert [m["symbol"] for m in second["members"]] == ["600083"]
    assert second["selection"]["status"] == "completed"


@pytest.mark.parametrize(("options", "blocked"), [
    ({}, False), ({"missing": "strict"}, True),
    ({"missing": "custom", "max_missing": 0}, True), ({"missing": "custom", "max_missing": 1}, False),
])
def test_frozen_missing_budget_propagates_through_complete_downstream_fields(tmp_path, invoke, options, blocked):
    build = selection_build(tmp_path, fields=("st", "suspended", "delisting_period", "close"))
    condition = {"id": "guard", "from": "base", "field": "delisting_period", "op": "eq", "value": False}
    rank = {**SMALL, "from": "guard", "field": "close"}
    query = bind_plan(tmp_path, invoke, build, "plan", [condition, rank], **options)
    report = invoke(tmp_path, *query, "--date", "2024-04-29")
    day, = report["days"]
    selection = day["selection"]
    assert selection["policy"]["missing"] == options.get("missing", "available")
    assert selection["unknown"] == ["600083"] and not report["full_market_verified"]
    assert selection["steps"][1]["missing"] == {"delisting_period": ["600083"]}
    if blocked:
        assert selection["status"] == "blocked" and selection["quality"] == "BLOCKED"
        assert not day["members"] and all("ranks" not in s for s in selection["steps"])
    else:
        assert selection["steps"][-1]["rank_scope"] == "available_only"
        assert selection["steps"][-1]["ranks"] == {"000004": 1}
    empty, = invoke(tmp_path, *query, "--date", "2024-04-30")["days"]
    # Known ST/halt vetoes both names; no remaining missing decision input.
    assert empty["count"] == 0 and empty["selection"]["status"] == "completed"
    unknown, = invoke(tmp_path, *query, "--date", "2024-05-06")["days"]
    assert unknown["selection"]["unknown"] == ["002001"]
    assert unknown["selection"]["status"] == "blocked"


def capital_args(path):
    from hashlib import sha256

    return ["--capital", path, "--capital-sha256", sha256(path.read_bytes()).hexdigest()]


def test_synthetic_b_two_session_top30_and_st_exit_over_exact_grant(tmp_path, capsys, invoke):
    from hashlib import sha256

    from cli_helpers import data_report, repo_root

    directory = json.loads((repo_root() / "examples/directory-synthetic.json").read_text())
    packet = json.loads((repo_root() / "examples/capital-synthetic.json").read_text())
    # Independent invented 40-name cross-section: 6 caps below 600083,
    # two overlapping vetoes and a tie for last place. No real source.
    stock = directory["securities"]["600083"]
    bar, flag, event = directory["daily"][1], directory["status"][1], packet["events"][0]
    names = [f"600{i:03d}" for i in range(1, 40)]
    directory.update(securities={"600083": stock}, daily=[], status=[])
    packet["events"] = []
    for i, symbol in reversed(list(enumerate(names + ["600083"], 1))):
        directory["securities"][symbol] = dict(stock, first_trade=None)
        shares = i if i <= 6 or i > 37 else 10001 + (29 if i == 30 else i)
        if symbol == "600083":
            shares = 10001
        packet["events"].append(dict(event, symbol=symbol, value=shares))
        for day in ("2024-04-29", "2024-05-06"):
            later = day == "2024-05-06"
            if i not in (38, 39):
                directory["daily"].append(dict(bar, date=day, symbol=symbol, available_at=day + "T15:31:00+08:00"))
            directory["status"].append(dict(flag, date=day, symbol=symbol, available_at=day + "T09:00:00+08:00",
                                             st=i == 38 or (later and i in (1, 40)), suspended=i in (38, 39)))
    path = tmp_path / "daily.json"
    path.write_text(json.dumps(directory))
    version = data_report(tmp_path, capsys, "import-daily", "--file", path, "--sha256",
                          sha256(path.read_bytes()).hexdigest())["version_id"]
    build = data_report(tmp_path, capsys, "build-daily", "--version", version, "--symbols", *names, "600083",
                        "--fields", "close", "st", "suspended", "--start", "2024-04-29",
                        "--end", "2024-05-08", "--as-of", directory["collected_at"])["build_id"]
    path = tmp_path / "capital.json"
    path.write_text(json.dumps(packet))
    pin = capital_args(path)
    query = bind_plan(tmp_path, invoke, build, "small", [SMALL], *pin)
    path.unlink()
    run = module_cli("prajna_core.universe", *query, "--date", "2024-04-29",
                     cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0, run.stderr or run.stdout
    result = json.loads(run.stdout)
    assert result["data_kind"] == "synthetic" and not result["full_market_verified"]
    first, = result["days"]
    base, ranking = first["selection"]["steps"]
    assert first["selection"]["scope_count"] == 40 and base["member_count"] == 38
    assert ranking["reference_count"] == 38 and ranking["ranks"]["600083"] == 7
    assert ranking["ranks"]["600029"] == 30 and ranking["ranks"]["600030"] == 31
    assert ranking["members"] == names[:29] + ["600083"] and first["count"] == 30
    assert ranking["basis"] == "unadjusted_A_close * total_shares" and ranking["unit"] == "CNY"
    for token in (pin[-1], version, build, query[-1], "2024-05-06", "new-listing", "10001", str(tmp_path)):
        assert token not in run.stdout
    second, = invoke(tmp_path, *query, "--date", "2024-05-06")["days"]
    assert second["selection"]["scope_count"] == 40
    base, ranking = second["selection"]["steps"]
    assert base["member_count"] == 36 and "600083" in base["excluded_by"]["st"]
    assert "600083" not in ranking["ranks"] and ranking["members"] == names[1:31]
    assert "days" not in invoke(tmp_path, *query, "--date", "2024-05-07", code=2)
    source, = (tmp_path / "PrajnaData").rglob(pin[-1])
    source.write_text("corrupt")
    assert "days" not in invoke(tmp_path, *query, "--date", "2024-04-29", code=2)


def test_stages_only_reuse_explicit_dated_signal_not_future_or_unknown_rows(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended", "close"))
    signal = invoke(tmp_path, *history_args(tmp_path, [
        ("000004", "SZSE", "2024-04-29", "", "2024-04-29T15:31:01+08:00"),
        ("600083", "SSE", "2024-04-29", "", "2024-04-29T15:31:00+08:00"),
    ]))
    positive = {"id": "picked", "from": "base",
                "signal": {"universe": "outside", "version": signal["version"]}}
    steps = [positive, {**SMALL, "from": "picked", "field": "close"}]
    query = bind_plan(tmp_path, invoke, build, "signal", steps)
    result = invoke(tmp_path, *query, "--date", "2024-04-29")
    base, filtered, ranked = result["days"][0]["selection"]["steps"]
    assert base["member_count"] == 2 and filtered["missing"] == {"signal": ["000004"]}
    assert ranked["ranks"] == {"600083": 1} and ranked["rank_scope"] == "available_only"
    assert signal["version"] not in json.dumps(result) and "15:31:01" not in json.dumps(result)
    late = bind_plan(tmp_path, invoke, build, "late", steps, "--signal-cutoff", "15:32")
    assert invoke(tmp_path, *late, "--date", "2024-04-29")["days"][0]["count"] == 2
    source, = (tmp_path / "PrajnaData").rglob(signal["rule"]["sha256"])
    source.write_bytes(b"changed")
    assert "days" not in invoke(tmp_path, *query, "--date", "2024-04-29", code=2)


def test_cap_stages_use_same_exact_event_chain_cutoff_and_close_authority(tmp_path, invoke):
    from cli_helpers import repo_root

    build = selection_build(tmp_path, fields=("st", "suspended", "close"))
    sample = json.loads((repo_root() / "examples/capital-synthetic.json").read_text())
    first = dict(sample["events"][0], value=500000000000000000)
    second = dict(sample["events"][3], value=1000000000000000001)
    correction = dict(first, version=2, published="2024-04-29T15:31:01+08:00", value=500000000000000010,
                      document="late")
    sample["events"] = [correction, second, first]
    src = tmp_path / "capital.json"
    src.write_text(json.dumps(sample))
    price = {"id": "cap", "from": "base", "field": "total_market_cap", "op": "lt",
             "value": "10000000000000000010"}
    early = bind_plan(tmp_path, invoke, build, "early", [SMALL, {**price, "from": "small"}], *capital_args(src))
    day, = invoke(tmp_path, *early, "--date", "2024-04-29")["days"]
    assert day["selection"]["steps"][1]["ranks"] == {"600083": 1, "000004": 2}
    assert [m["symbol"] for m in day["members"]] == ["600083"]
    late = bind_plan(tmp_path, invoke, build, "late", [SMALL], *capital_args(src), "--signal-cutoff", "15:32")
    rank = invoke(tmp_path, *late, "--date", "2024-04-29")["days"][0]["selection"]["steps"][-1]
    assert rank["ranks"] == {"000004": 1, "600083": 2}
    sample["events"] = [first, dict(second, published="2024-04-29", received_at=None)]
    src.write_text(json.dumps(sample))
    missing = bind_plan(tmp_path, invoke, build, "missing", [SMALL], *capital_args(src))
    rank = invoke(tmp_path, *missing, "--date", "2024-04-29")["days"][0]["selection"]["steps"][-1]
    assert rank["rank_scope"] == "available_only" and rank["ranks"] == {"600083": 1}
    assert rank["missing_reasons"] == {"000004": {"total_shares": "missing_effective_public_event"}}
    assert invoke(tmp_path, *early, "--date", "2024-04-29")["days"] == [day]


def test_unconfirmed_directory_identity_never_creates_a_complete_rank_or_leaks_name(tmp_path, capsys, invoke):
    from hashlib import sha256

    from cli_helpers import data_report, repo_root

    sample = json.loads((repo_root() / "examples/directory-synthetic.json").read_text())
    sample["securities"]["600083"]["listing_announced_at"] = None
    path = tmp_path / "daily.json"
    path.write_text(json.dumps(sample))
    version = data_report(tmp_path, capsys, "import-daily", "--file", path, "--sha256",
                          sha256(path.read_bytes()).hexdigest())["version_id"]
    build = data_report(tmp_path, capsys, "build-daily", "--version", version, "--symbols", "000004", "600083",
                        "--fields", "close", "st", "suspended", "--start", "2024-04-29",
                        "--end", "2024-05-08", "--as-of", sample["collected_at"])["build_id"]
    stages = [dict(SMALL, field="close")]
    query = bind_plan(tmp_path, invoke, build, "test", stages)
    report = invoke(tmp_path, *query, "--date", "2024-04-29")
    assert "600083" not in json.dumps(report)
    section = report["days"][0]["selection"]
    assert section["directory_unknown_count"] == 1
    check = ["--date", "2024-04-29", "--coverage", "declared"]
    assessment = invoke(tmp_path, "assess", *query[1:], *check)
    assert assessment["evidence_level"] == "L3" and "600083" not in json.dumps(assessment)
    fixed = bind_selection(tmp_path, invoke, build, "subset", "--symbols", "000004")
    assert invoke(tmp_path, "assess", *fixed[1:], *check)["evidence_level"] == "L1"
    assert section["steps"][-1]["rank_scope"] == "available_only"
    strict = bind_plan(tmp_path, invoke, build, "strict", stages, missing="strict")
    assert invoke(tmp_path, *strict, "--date", "2024-04-29")["days"][0]["selection"]["status"] == "blocked"


@pytest.mark.parametrize(("stages", "options"), [
    ([dict(SMALL, take=True)], {}), ([dict(SMALL, take=0)], {}),
    ([dict(SMALL, order="up")], {}), ([dict(SMALL, field="st")], {}),
    ([dict(SMALL, field="next_open")], {}), ([dict(SMALL, **{"from": "unknown"})], {}),
    ([SMALL, SMALL], {}), ([SMALL], {"missing": "custom"}),
    ([SMALL], {"missing": "custom", "max_missing": False}),
    ([SMALL], {"missing": "available", "max_missing": 0}),
    ([SMALL], {"missing": "impute"}), ([SMALL], {"state": "active"}),
])
def test_invalid_pipeline_never_creates_a_version(tmp_path, invoke, stages, options):
    assert "error" in invoke(tmp_path, *pipeline_args("bad", stages, **options), code=2)
    assert not (tmp_path / "PrajnaUniverse").exists()


def test_cap_grant_requires_close_exact_source_and_frozen_policy(tmp_path, invoke, capsys):
    from cli_helpers import data_report, repo_root

    ungranted = selection_build(tmp_path)
    build = selection_build(tmp_path, fields=("st", "suspended", "close", "volume"))
    pool = invoke(tmp_path, *pipeline_args("cap", [SMALL]))
    strict = invoke(tmp_path, *pipeline_args("cap", [SMALL], missing="strict"))
    assert pool["version"] != strict["version"]
    args = ["bind", "--universe", "cap", "--name", "cap", "--version", pool["version"], "--build"]
    pin = capital_args(repo_root() / "examples/capital-synthetic.json")
    assert "error" in invoke(tmp_path, *args, ungranted, *pin, code=2)
    assert "error" in invoke(tmp_path, *args, build, code=2)
    assert "error" in invoke(tmp_path, *args, build, *pin[:-1], "a"*64, code=2)
    assert "settled" in invoke(tmp_path, *args, build, *pin, "--signal-cutoff", "15:30", code=2)["error"]
    bound = invoke(tmp_path, *args, build, *pin)
    assert bound["authorization"]["selection"]["fields"] == ["close", "st", "suspended"]
    assert bound["authorization"]["capital_sha256"] == pin[-1]
    assert "frozen" in invoke(tmp_path, *args[:-2], strict["version"], "--build", build, *pin, code=2)["error"]
    grant = ["--name", "cap", "--cycle", bound["cycle_id"]]
    assert "error" in data_report(tmp_path, capsys, "project-daily", *grant, code=2)
    grade = invoke(tmp_path, "assess", *grant, "--date", "2024-04-29", "--coverage", "declared")
    assert grade["evidence_level"] == "L3" and "event_coverage_unverified" in json.dumps(grade)
    assert "days" not in invoke(tmp_path, "export", *grant, code=2)
    day, = invoke(tmp_path, "export", *grant, "--date", "2024-04-29")["days"]
    assert day["selection"]["steps"][-1]["ranks"] == {"000004": 1, "600083": 2}
    assert day["selection"]["steps"][-1]["rank_scope"] == "declared_reference"
    changed = tmp_path / "new.json"
    changed.write_bytes(pin[1].read_bytes() + b" ")
    new_pin = capital_args(changed)
    assert "frozen" in invoke(tmp_path, *args, build, *new_pin, code=2)["error"]
    assert not list((tmp_path / "PrajnaData").rglob(new_pin[-1]))


def test_assess_rank_bound_is_for_declared_reference_not_full_market(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("close",))
    rule = invoke(tmp_path, "create", "--universe", "rank", "--selection", '{"market":"cn_main_board"}',
                  "--pipeline", json.dumps({"stages": [dict(SMALL, field="close", take=1)]}))
    cycle = invoke(tmp_path, "bind", "--name", "rank", "--universe", "rank", "--version", rule["version"],
                   "--build", build)
    query = ["assess", "--name", "rank", "--cycle", cycle["cycle_id"], "--date", "2024-04-30", "--coverage"]
    result = invoke(tmp_path, *query, "declared")
    assert result["evidence_level"] == "L2" and result["data_kind"] == "synthetic"
    assert not result["full_market_verified"] and not result["formal_validation_eligible"]
    assert result["affected_symbols"] == ["000004", "600083"]
    assert result["affected_decisions"] == ["small"]
    gap, = result["assessments"][0]["findings"]
    assert gap["missing"] == ["600083"] and gap["max_entrants"] == 1
    assert gap["possible_displacements"] == ["000004"]
    broader = invoke(tmp_path, *query, "full_market")
    assert broader["evidence_digest"] == result["evidence_digest"] and broader["evidence_level"] == "L3"
    assert "unverified_market_denominator" in json.dumps(broader)
    for token in ("002001", "2024-05-07", cycle["cycle_id"], build, str(tmp_path)):
        assert token not in json.dumps(result)
    query[-2] = "2024-05-07"
    assert "assessments" not in invoke(tmp_path, *query, "declared", code=2)


def test_assess_conclusive_exclusions_record_missing_facts_without_penalizing_them(tmp_path, invoke):
    build = selection_build(tmp_path)
    query = bind_selection(tmp_path, invoke, build, "filtered", "--selection", json.dumps(B_FILTER))
    args = [*query[1:], "--coverage", "declared", "--date"]
    result = invoke(tmp_path, "assess", *args, "2024-04-30")
    assert result["evidence_level"] == "L1" and not result["affected_dates"]
    gap, = result["assessments"][0]["findings"]
    assert gap["impact"] == "none" and gap["missing"] == {"st": ["600083"]}
    assert gap["proven_exclusions"] == {"600083": ["suspended"]}
    unresolved = invoke(tmp_path, "assess", *args, "2024-05-06")
    assert unresolved["evidence_level"] == "L3"
    assert unresolved["affected_symbols"] == ["002001"]
    assert not result["formal_validation_eligible"]


def test_assess_no_false_promotion_of_imported_intervals_or_declared_directory(tmp_path, invoke):
    build = make_build(tmp_path)
    rows = [("000066", "SZSE", "2026-11-25", "", "2026-11-25T15:30:00+08:00")]
    pool = invoke(tmp_path, *history_args(tmp_path, rows))
    cycle = invoke(tmp_path, "bind", "--universe", "outside", "--version", pool["version"],
                   "--build", build, "--name", "outside")
    args = ["assess", "--name", "outside", "--cycle", cycle["cycle_id"], "--date", "2026-11-25",
            "--coverage", "declared"]
    result = invoke(tmp_path, *args)
    assert result["evidence_level"] == "L3" and not result["full_market_verified"]
    assert "unverified_external_coverage" in json.dumps(result)


def test_bounded_rank_cannot_bypass_frozen_missing_policy(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("close",))
    rule = invoke(tmp_path, "create", "--universe", "rank", "--selection", '{"market":"cn_main_board"}',
                  "--pipeline", json.dumps({"missing": "strict", "stages": [dict(SMALL, field="close", take=1)]}))
    cycle = invoke(tmp_path, "bind", "--name", "rank", "--universe", "rank", "--version", rule["version"],
                   "--build", build)
    args = ["assess", "--name", "rank", "--cycle", cycle["cycle_id"], "--date", "2024-04-30",
            "--coverage", "declared"]
    result = module_cli("prajna_core.universe", *args, cwd=tmp_path, env=offline_env(tmp_path))
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["evidence_level"] == "L3" and report["policy_inputs"]["missing"] == "strict"
    assert not report["assessments"][0]["available"]
    assert report["assessments"][0]["findings"][0]["reason"] == "missing_limit"
    assert "max_entrants" not in result.stdout


def test_analysis_distinguishes_a_real_empty_set_from_a_blocked_rank(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended", "close"))
    query = bind_plan(tmp_path, invoke, build, "small", [dict(SMALL, field="close")])
    args = ["analyze", *query[1:], "--dates", "2024-04-29", "2024-04-30", "2024-05-06", "--symbol", "600083"]
    run = module_cli("prajna_core.universe", *args, cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0, run.stderr or run.stdout
    report = json.loads(run.stdout)
    assert report["scope"] == "development" and report["data_kind"] == "synthetic"
    assert report["status"] == "partial" and not report["full_market_verified"]
    a, b, c = report["days"]
    assert a["members"] == ["000004", "600083"] and a["count"] == 2 and a["change"] is None
    assert a["stock"]["steps"][1]["rank"] == 2
    assert b["status"] == "completed" and b["members"] == [] and b["count"] == 0
    assert b["change"]["removed"] == ["000004", "600083"] and b["change"]["turnover"] == 1
    assert b["stock"]["event"] == "exit" and b["stock"]["steps"][0]["excluded_by"] == ["suspended"]
    assert c["status"] == "blocked" and c["members"] is None and c["count"] is None
    assert c["reason"] == "no_observations" and c["stock"]["event"] is None and c["change"] is None
    for token in (query[-1], build, str(tmp_path), "2024-05-07", "2024-05-08"):
        assert token not in run.stdout


def test_analysis_compares_only_paired_grants_and_shared_exact_references(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended", "close"))
    definition = invoke(tmp_path, *pipeline_args("shared", [dict(SMALL, field="close", take=1)]))
    common = ["bind", "--build", build, "--universe", "shared", "--version", definition["version"]]
    first = invoke(tmp_path, *common, "--name", "strategy_a")
    second = invoke(tmp_path, *common, "--name", "strategy_b")
    primary = ["analyze", "--name", "strategy_a", "--cycle", first["cycle_id"], "--dates", "2024-04-29"]
    compare = ["--compare-name", "strategy_b", "--compare-cycle", second["cycle_id"]]
    same = invoke(tmp_path, *primary, *compare)
    assert same["days"][0]["comparison"]["overlap"] == 1
    assert same["days"][0]["comparison"]["turnover"] == 0
    assert same["days"][0]["comparison"]["common_count"] == 1
    all_names = bind_selection(tmp_path, invoke, build, "other", "--market", "cn_main_board")
    other = ["--compare-name", "other", "--compare-cycle", all_names[-1]]
    different = invoke(tmp_path, *primary, *other)
    difference = different["days"][0]["comparison"]
    assert difference["added"] == ["600083"] and difference["overlap"] == 0.5
    assert difference["turnover"] == pytest.approx(1/3)
    for token in (first["cycle_id"], second["cycle_id"], definition["version"], "strategy_a", "strategy_b",
                  "2024-04-30", "002001", "600083"):
        assert token not in json.dumps(same)
    later = bind_selection(tmp_path, invoke, build, "later", "--market", "cn_main_board", clock="16:00")
    for args in (compare[:2], compare[2:], [*compare[:-1], first["cycle_id"]], [*compare[:-1], build],
                 ["--compare-name", "later", "--compare-cycle", later[-1]], ["2024-05-07", *other],
                 ["2024-04-29"], ["2024-04-28"]):
        blocked = invoke(tmp_path, *primary, *args, code=2)
        assert blocked == {"status": "blocked", "error": "Unavailable or unauthorized Discovery membership"}


def test_analysis_distributions_require_explicit_grants_and_use_decision_snapshots_only(tmp_path, invoke):
    from hashlib import sha256

    from cli_helpers import repo_root

    from prajna_core.data.membership import import_membership

    build = selection_build(tmp_path, fields=("close", "st", "suspended"))
    path = repo_root() / "examples/membership-synthetic.json"
    key = import_membership(tmp_path / "PrajnaData", path, sha256(path.read_bytes()).hexdigest())["snapshot_id"]
    pin = capital_args(repo_root() / "examples/capital-synthetic.json")
    pool = invoke(tmp_path, "create", "--universe", "main", "--market", "cn_main_board")
    base = ["bind", "--universe", "main", "--version", pool["version"], "--build", build, "--signal-cutoff", "16:01"]
    options = ["--industry-snapshot", key, *pin, "--cap-bands", "50000", "100000"]

    def history(name, *flags):
        record = invoke(tmp_path, *base, "--name", name, *flags)
        return invoke(tmp_path, "analyze", "--name", name, "--cycle", record["cycle_id"],
                      "--dates", "2024-04-29", "2024-04-30", "2024-05-06")

    plain = history("plain")
    for item in plain["days"]:
        assert item["industry"]["reason"] == item["total_market_cap"]["reason"] == "not_granted"
    report = history("with_stats", *options)
    assert report["status"] == "completed"
    before, at, after = report["days"]
    assert before["industry"]["status"] == "blocked" and before["count"] == 2
    assert before["total_market_cap"]["counts"] == [0, 1, 1]  # 50,000 exactly, and 200,020
    assert at["total_market_cap"]["counts"] == [0, 1, 0] and at["total_market_cap"]["missing_count"] == 1
    assert at["industry"]["counts"] == {"旧行业": 2} and at["industry"]["taxonomy_version"] == "v1"
    assert after["industry"]["counts"] == {"新行业": 1} and after["industry"]["missing_count"] == 2
    assert after["total_market_cap"]["status"] == "blocked" and after["count"] == 3
    assert [day["change"] for day in report["days"]] == [day["change"] for day in plain["days"]]
    for token in (key, pin[-1], "200020", "10001", "new-listing", "600999", "688001", "2024-05-07"):
        assert token not in json.dumps(report)
    assert "error" in invoke(tmp_path, *base, "--name", "plain", *options, code=2)
    assert "error" in invoke(tmp_path, *base, "--name", "bad", *pin, "--cap-bands", "2", "1", code=2)
    early = invoke(tmp_path, *base[:-1], "15:31", "--name", "early", *options)
    early_day, = invoke(tmp_path, "analyze", "--name", "early", "--cycle", early["cycle_id"],
                       "--dates", "2024-04-30")["days"]
    assert early_day["industry"]["status"] == "blocked" and early_day["count"] == 2
    source, = (tmp_path / "PrajnaData").rglob(key)
    source.write_text("corrupt")
    damaged, = invoke(tmp_path, "analyze", "--name", "early", "--cycle", early["cycle_id"],
                     "--dates", "2024-04-29")["days"]
    assert damaged["industry"]["reason"] == "restore_pinned_snapshot" and damaged["count"] == 2
    assert damaged["total_market_cap"]["counts"] == [0, 1, 1]


def test_analysis_cross_strategy_reference_is_private_exact_and_never_latest(tmp_path, invoke):
    build = make_build(tmp_path)
    pool = invoke(tmp_path, "create", "--universe", "main", "--market", "cn_main_board")
    common = ["bind", "--universe", "main", "--version", pool["version"], "--build", build]
    a = invoke(tmp_path, *common, "--name", "left", "--for-strategy", "alpha_one")
    newer = invoke(tmp_path, "create", "--universe", "main", "--symbols", "000066")
    b = invoke(tmp_path, *common, "--name", "right", "--for-strategy", "alpha_two")
    assert a["authorization"]["universe_version"] == b["authorization"]["universe_version"] != newer["version"]
    assert b["authorization"]["strategy_id"] == "alpha_two"
    assert "error" in invoke(tmp_path, *common, "--name", "left", "--for-strategy", "alpha_two", code=2)
    args = ["analyze", "--name", "left", "--cycle", a["cycle_id"], "--dates", "2026-11-25", "2026-11-26",
            "--symbol", "000004"]
    assert "days" not in invoke(tmp_path, *args, "--for-strategy", "alpha_two", code=2)
    history = invoke(tmp_path, *args, "--for-strategy", "alpha_one")
    first, last = history["days"]
    assert first["stock"]["state"] == "outside_visible_pool"
    assert "000004" not in json.dumps(first)
    assert last["stock"]["event"] == "entry" and last["stock"]["interval"]["effective_from"] == "2026-11-26"
    assert last["change"]["turnover"] == 0.5 and last["change"]["overlap"] == pytest.approx(1/3)
    peer = invoke(tmp_path, "analyze", "--name", "right", "--cycle", b["cycle_id"], "--dates",
                  "2026-11-25", "2026-11-26", "--symbol", "000004", "--for-strategy", "alpha_two")
    assert peer == history
    for token in ("alpha_one", "alpha_two", pool["version"], newer["version"], "000540", "2026-11-27"):
        assert token not in json.dumps(history)


def test_analysis_keeps_peer_blocks_and_partial_evidence_visible(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended", "close"))
    query = bind_selection(tmp_path, invoke, build, "main", "--market", "cn_main_board")
    rank = bind_plan(tmp_path, invoke, build, "small", [dict(SMALL, field="close")])
    peer = ["--compare-name", "small", "--compare-cycle", rank[-1]]
    result = invoke(tmp_path, "analyze", *query[1:], "--dates", "2024-05-06", *peer)
    day, = result["days"]
    assert result["status"] == "partial" and day["status"] == "completed"
    assert day["comparison"] is None and day["peer"]["status"] == "blocked" and day["peer"]["count"] is None
    st = {"field": "st", "op": "eq", "value": False}
    partial = bind_selection(tmp_path, invoke, build, "partial", "--selection",
                             json.dumps({"union": [st, {"field": "suspended", "op": "eq", "value": True}]}))
    part = invoke(tmp_path, "analyze", *partial[1:], "--dates", "2024-04-29", "2024-05-06", "--symbol", "600083")
    day = part["days"][1]
    assert day["status"] == "partial" and day["unknown"] == ["002001"]
    assert day["change"]["turnover"] is None and day["change"]["overlap"] is None
    assert day["stock"]["event"] == "exit"  # Both predicates are definitively false for 600083.


def test_analysis_strategy_grant_required_on_every_public_read(tmp_path, invoke):
    build = make_build(tmp_path)
    pool = invoke(tmp_path, "create", "--universe", "main", "--market", "cn_main_board")
    record = invoke(tmp_path, "bind", "--universe", "main", "--version", pool["version"], "--build", build,
                    "--name", "stock", "--for-strategy", "tagged")
    grant = ["--name", "stock", "--cycle", record["cycle_id"]]
    grade = ["assess", *grant, "--date", "2026-11-25", "--coverage", "declared"]
    assert "assessments" not in invoke(tmp_path, *grade, code=2)
    assert "assessments" not in invoke(tmp_path, *grade, "--for-strategy", "other", code=2)
    assert invoke(tmp_path, *grade, "--for-strategy", "tagged")["evidence_level"] == "L3"
    assert "days" not in invoke(tmp_path, "export", *grant, code=2)
    assert "days" not in invoke(tmp_path, "export", *grant, "--for-strategy", "other", code=2)
    assert len(invoke(tmp_path, "export", *grant, "--for-strategy", "tagged")["days"]) == 2
    check = ["analyze", *grant, "--dates", "2026-11-25", "--for-strategy", "tagged",
             "--compare-name", "stock", "--compare-cycle", record["cycle_id"]]
    assert "days" not in invoke(tmp_path, *check, code=2)
    assert invoke(tmp_path, *check, "--compare-strategy", "tagged")["days"][0]["comparison"]["overlap"] == 1
    run = module_cli("prajna_core.universe", "analyze", *grant, "--for-strategy", "tagged",
                     "--dates", "2026-11-25", "2026-11-27", cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 2 and set(json.loads(run.stdout)) == {"status", "error"} and not run.stderr


@pytest.mark.parametrize("definition", [
    ["--market", "cn_main_board"], ["--selection", '{"market":"cn_main_board"}'],
    ["--symbols", "600083", "000004", "002001"],
])
def test_analysis_withholds_churn_and_peer_differences_for_unnamed_directory_gaps(tmp_path, invoke, definition):
    from cli_helpers import repo_root

    sample = json.loads((repo_root() / "examples/directory-synthetic.json").read_text())
    # April 30 has only a same-date delisting notice. May 6 has a different, unannounced listing.
    sample["securities"]["000004"]["delisting"] = "2024-04-30"
    sample["securities"]["002001"]["listing_announced_at"] = None
    for table in ("daily", "status"):
        sample[table] = [r for r in sample[table] if r["symbol"] != "000004" or r["date"] == "2024-04-29"]
    build = selection_build(tmp_path, sample=sample)
    whole = bind_selection(tmp_path, invoke, build, "whole", *definition)
    known = bind_selection(tmp_path, invoke, build, "known", "--symbols", "600083")
    dates = ["--dates", "2024-04-29", "2024-04-30", "2024-05-06"]
    report = invoke(tmp_path, "analyze", *whole[1:], *dates, "--symbol", "000004",
                    "--compare-name", "known", "--compare-cycle", known[-1])
    assert report["status"] == "partial" and "002001" not in json.dumps(report)
    first, second, third = report["days"]
    assert first["count"] == 2 and first["comparison"]["overlap"] == 0.5
    assert [day["directory_unknown_count"] for day in report["days"]] == [0, 1, 1]
    for day in (second, third):
        assert day["status"] == "partial" and day["count"] == 1
        assert day["stock"]["event"] is None and day["peer"]["status"] == "completed"
        for delta in (day["change"], day["comparison"]):
            assert delta == {"status": "partial", "added": None, "removed": None, "common_count": 1,
                             "turnover": None, "overlap": None}
    reverse = invoke(tmp_path, "analyze", *known[1:], *dates, "--compare-name", "whole",
                     "--compare-cycle", whole[-1])
    assert reverse["status"] == "partial" and "002001" not in json.dumps(reverse)
    assert reverse["days"][1]["change"]["turnover"] == 0
    assert reverse["days"][1]["comparison"] == second["comparison"]
    assert reverse["days"][2]["peer"]["directory_unknown_count"] == 1


def test_planning_clocks_do_not_overwrite_settled_cap_cutoff(tmp_path, invoke):
    from cli_helpers import repo_root

    build = selection_build(tmp_path, fields=("close", "st", "suspended"))
    sample = json.loads((repo_root() / "examples/capital-synthetic.json").read_text())
    sample["events"][0].update(value=1000, published="2024-04-29T15:32:00+08:00")
    src = tmp_path / "capital.json"
    src.write_text(json.dumps(sample))
    definition = invoke(tmp_path, *pipeline_args("planned", [dict(SMALL, take=1)]))
    bind = ["bind", "--universe", "planned", "--version", definition["version"], "--name", "scheduled",
            "--build", build, *capital_args(src), "--cap-bands", "30000", "--plan-policy", '{"amount":500}',
            "--signal-cutoff"]
    assert "settled" in invoke(tmp_path, *bind, "15:30", code=2)["error"]
    cycle = invoke(tmp_path, *bind, "15:32")
    grant = ["--name", "scheduled", "--cycle", cycle["cycle_id"]]
    plan = invoke(tmp_path, "plan", *grant, "--date", "2024-04-29")
    assert plan["candidates"] == ["600083"]
    report = invoke(tmp_path, "analyze", *grant, "--dates", "2024-04-29")
    assert report["clock"]["signal_cutoff"] == "15:32"
    assert report["days"][0]["total_market_cap"]["counts"] == [1, 0]
