"""Shared synthetic universe CLI and isolated daily Build fixtures."""

import json


def universe_cli(capsys):
    from prajna_core.universe.cli import main

    def call(ws, action, *args, code=0):
        status = main([action, "--workspace", str(ws), *map(str, args)])
        result = capsys.readouterr()
        assert status == code, result.out or result.err
        return json.loads(result.out)
    return call


def selection_build(ws, *, fields=("st", "suspended", "delisting_period"), warmup=0, sample=None):
    from datetime import date, timedelta
    from hashlib import sha256

    from cli_helpers import repo_root

    from prajna_core.data.daily_builds import build_daily
    from prajna_core.data.market_versions import import_daily

    if sample is None:
        sample = json.loads((repo_root() / "examples/directory-synthetic.json").read_text())
    start = date(2024, 4, 29)
    while warmup:
        start -= timedelta(days=1)
        opened = start.weekday() < 5
        sample["calendar"][start.isoformat()] = ["SSE", "SZSE"] if opened else []
        warmup -= opened
    if start < date(2024, 4, 29):
        sample["securities"]["600083"].update(listing=start.isoformat(), listing_announced_at="2023-12-01")
        sample["status"][1]["delisting_period"] = False
        sample["status"][3].update(st=False, suspended=False)
        # Keep both boundary dates inside the first 70% of this invented calendar.
        for offset in range(1, 46):
            day = date(2024, 5, 8) + timedelta(days=offset)
            sample["calendar"][day.isoformat()] = ["SSE", "SZSE"] if day.weekday() < 5 else []
        sample["collected_at"] = "2024-06-23T17:00:00+08:00"
    path = ws / "directory.json"
    path.write_text(json.dumps(sample))
    data = ws / "PrajnaData"
    market = import_daily(data, path, sha256(path.read_bytes()).hexdigest())
    return build_daily(data, market["version_id"], symbols=list(sample["securities"]),
                       fields=list(fields), start=start.isoformat(), end=max(sample["calendar"]),
                       as_of=sample["collected_at"])["build_id"]


def bind_selection(ws, invoke, build, name, *options, clock="15:31"):
    pool = invoke(ws, "create", "--universe", name, *options)
    cycle = invoke(ws, "bind", "--universe", name, "--version", pool["version"],
                   "--build", build, "--name", name, "--signal-cutoff", clock)
    return ["export", "--name", name, "--cycle", cycle["cycle_id"]]


B_FILTER = {"market": "cn_main_board_filtered", "exclude": ["st", "suspended"], "min_listing_days": 0}
SMALL = {"id": "small", "from": "base", "field": "total_market_cap", "order": "asc", "take": 30}
