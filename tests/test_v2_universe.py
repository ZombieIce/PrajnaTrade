"""Independent universe operator and Discovery export over synthetic local inputs."""

import json

import pytest
from cli_helpers import assert_hex, module_cli, offline_env

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.fixture
def invoke(tmp_path, capsys):
    from prajna_core.universe.cli import main

    def call(ws, action, *args, code=0):
        status = main([action, "--workspace", str(ws), *map(str, args)])
        result = capsys.readouterr()
        assert status == code, result.out or result.err
        return json.loads(result.out)
    return call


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
