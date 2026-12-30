"""Private price-only intake for an explicitly authorized Development calendar."""

import json
import os
import re
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.etf_events import share_events
from prajna_core.data.local_evidence import PRICE_FIELDS, read_local_packet_at
from prajna_core.data.local_evidence import price_version as price_version
from prajna_core.market.pit import observed_signal_clock
from prajna_core.workspace.storage import open_existing_directory, validate_private_directory
from prajna_core.workspace.upgrade import atomic_write, safe_directory

SOURCE = "archive-etf-price"


def require_current(check):
    if check() is not True:
        raise PermissionError("Price intake is no longer authorized")


def admit(lake, window, records, *, check):
    """Only the intake operator receives the sealed source batch. No old runtime inputs."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from prajna_core.data.daily_lake import Shard, file_digest
    from prajna_core.data.daily_parquet import PRICE_SCHEMA, qualified

    require_current(check)
    if digest(records) != window["origin"]:
        raise ValueError("Changed source batch")
    symbols = window["symbols"]
    calendar = window["warmup"] + window["development"]
    if (
        not window["warmup"]
        or not window["development"]
        or not symbols
        or calendar != sorted(set(calendar))
        or symbols != sorted(set(symbols))
    ):
        raise ValueError("Invalid Development scope")
    days = tuple(map(date.fromisoformat, calendar))
    cells = {(r["symbol"], r["session"], r["field"]): r for r in records}
    if len(cells) != len(records) or len(cells) != len(days) * len(symbols) * len(PRICE_FIELDS):
        raise ValueError("Incomplete or duplicate observations")
    if window["events"] != share_events(symbols, calendar, data_kind="real"):
        raise ValueError("Unexpected share events")
    approved = datetime.fromisoformat(window["approved"])
    with tempfile.TemporaryDirectory(dir=lake.root) as stage:
        items = []
        for symbol in symbols:
            code = qualified(symbol)
            data = []
            received = []
            for day in calendar:
                row = {"symbol": code, "session": date.fromisoformat(day)}
                for field in PRICE_FIELDS:
                    cell = cells[symbol, day, field]
                    if (
                        "system" in cell
                        and datetime.fromisoformat(cell["system"]["queryable_observed_by"])
                        > approved
                    ):
                        raise ValueError("Not yet queryable")
                    if "system" in cell:
                        received.append(datetime.fromisoformat(cell["system"]["received_at"]))
                    row[field] = canonical_json(cell)
                data.append(row)
            path = Path(stage) / (symbol + ".parquet")
            pq.write_table(
                pa.Table.from_pylist(data, schema=PRICE_SCHEMA),
                path,
                compression="zstd",
                row_group_size=1,
                write_statistics=False,
                use_dictionary=False,
            )
            part = Shard(
                SOURCE,
                window["name"] + "/" + symbol,
                code,
                days,
                path.stat().st_size,
                file_digest(path),
                None,
                max(received),
                approved,
                window["origin"],
            )
            items.append((part, path))

        def current(*_):
            require_current(check)
            return True

        return lake.publish_batch(items, permit=current)


def active(path):
    fd = open_existing_directory(path.parent)
    try:
        data = json.loads(
            read_local_packet_at(
                fd, path.name, "price-only authorization", limit=2**20, private=True
            )
        )
    finally:
        os.close(fd)
    return _checked(path, data)


def _checked(path, data):
    now = datetime.now(UTC)
    if (
        data.get("active") is not True
        or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", data["name"])
        or not data["warmup"]
        or not data["development"]
        or data["warmup"] + data["development"] != sorted(set(data["warmup"] + data["development"]))
        or not data["symbols"]
        or data["symbols"] != sorted(set(data["symbols"]))
        or data["scope"] != "development"
        or data["source"] != SOURCE
        or datetime.fromisoformat(data["approved"]) > now
        or (
            data["expires"] is not None
            and (not data["expires"] or datetime.fromisoformat(data["expires"]) <= now)
        )
        or path.name != data["name"] + ".json"
        or data["fields"] != list(PRICE_FIELDS)
    ):
        raise PermissionError("Inactive Development authorization")
    return data


def ensure_prices(root, control, window, *, acquire, check):
    """Trusted first-use preparation. The source supplies a checked Development selection."""
    require_current(check)
    _checked(control, window)
    safe_directory(control.parent)
    validate_private_directory(control.parent)
    pending = control.exists() or control.is_symlink()
    if pending:
        saved = active(control)
        if any(saved[k] != v for k, v in window.items()):
            raise PermissionError("Changed price selection")
        require_current(check)
        if "snapshot" in saved:
            return saved
        if saved != window:
            raise PermissionError("Expected exact source authorization")
    safe_directory(root)
    validate_private_directory(root)
    if not (root / "catalog.sqlite").exists() and root.exists() and any(root.iterdir()):
        raise FileExistsError("Refusing an unknown data root")
    records = acquire()
    require_current(check)
    _checked(control, window)
    if not (root / "catalog.sqlite").exists():
        from prajna_core.data.daily_lake import PriceLake

        PriceLake.create(root, open_prices(root.parent, window).scope)
    lake = open_prices(root, window)
    snapshot = admit(lake, window, records, check=check)
    with lake.writer(), lake.connect() as conn:
        parts = conn.execute(
            f"select distinct sha from {lake.coverage_table} at (version => {snapshot}) where origin=?",
            [window["origin"]],
        ).fetchall()
        if len(parts) != len(window["symbols"]):
            raise ValueError("Unexpected price shards")
        saved = dict(window, snapshot=snapshot, objects=sorted(h for (h,) in parts))
        control.parent.mkdir(mode=0o700, exist_ok=True)
        if (not pending and (control.is_symlink() or control.exists())) or (
            pending and active(control) != window
        ):
            raise PermissionError("Price selection already registered")
        require_current(check)
        _checked(control, saved)
        atomic_write(control, canonical_json(saved).encode())
    return active(control)


def first_use(root, control, window):
    """The trusted source has staged approved observations for this name only."""

    def acquire():
        fd = open_existing_directory(control.parent)
        try:
            return json.loads(
                read_local_packet_at(
                    fd,
                    control.with_suffix(".observations").name,
                    "approved ETF observations",
                    private=True,
                )
            )
        finally:
            os.close(fd)

    return ensure_prices(
        root, control, window, acquire=acquire, check=lambda: active(control) == window
    )


def open_prices(root, window):
    from prajna_core.data.daily_lake import PriceLake
    from prajna_core.data.daily_parquet import qualified

    allowed = {qualified(s) for s in window["symbols"]}
    dates = set(map(date.fromisoformat, window["warmup"] + window["development"]))

    def scope(src, code, day, fields):
        return (
            src == SOURCE
            and code in allowed
            and day in dates
            and set(fields) <= set(window["fields"])
        )

    return PriceLake(root, scope)


def projection(lake, window, plan, *, before_read=None):
    from prajna_core.data.daily_parquet import qualified

    days = plan["warmup"] + plan["development"]
    selected = tuple(map(date.fromisoformat, days))
    request = {qualified(s): selected for s in plan["symbols"]}
    table = lake.read_pool(
        request,
        PRICE_FIELDS,
        as_of=datetime.now(UTC),
        version=window["snapshot"],
        before_read=before_read,
    )
    if set(table["origin"].unique().to_pylist()) != {window["origin"]}:
        raise ValueError("Input version changed")
    records, gaps = [], []
    for row in table.to_pylist():
        for key in PRICE_FIELDS:
            cell = json.loads(row[key])
            (gaps if "presence" in cell else records).append(cell)

    def order(r):
        return r["session"], r["symbol"], r["field"]

    return dict(
        scope="native_etf_discovery_projection_v1",
        status="completed",
        purpose="historical_discovery",
        clock=observed_signal_clock(),
        data_kind="real",
        version_id=plan["version_id"],
        exploration_only=True,
        formal_validation_eligible=False,
        shadow_eligible=False,
        selection=dict(
            symbols=plan["symbols"], fields=sorted(PRICE_FIELDS), start=days[0], end=days[-1]
        ),
        warmup=plan["warmup"],
        dev_calendar=plan["development"],
        observations=sorted(records, key=order),
        gaps=sorted(gaps, key=order),
        share_events=plan["share_events"],
    )
