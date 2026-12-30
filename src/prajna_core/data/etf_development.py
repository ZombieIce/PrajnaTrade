"""Resolve existing ETF Development bounds before issuing a live Discovery view."""

from contextlib import contextmanager

from prajna_core.adapters import legacy_v1
from prajna_core.data.etf_personal_dataset import open_price_portfolio, personal_development_choices
from prajna_core.data.etf_research_cycles import (
    NATIVE_CYCLE,
    narrow_native_etf_discovery,
    native_etf_discovery,
)
from prajna_core.data.etf_research_grants import (
    ResearchBuildError,
    discovery_grants,
    permitted,
    prior_development_grant,
    research_grant_lock,
)
from prajna_core.data.market_versions import market_lake
from prajna_core.data.native_cycle_guard import (
    dedicated_personal_dataset_lake,
    shared_native_cycle_records,
)


def _matches_development(record, *, name, symbols, start, end, data_kind):
    days = record["development"]
    selection = record["authorization"]["selection"]
    label = record["name"]
    return (record["data_kind"] == data_kind and (name is None or name == label)
            and (symbols is None or set(symbols) <= set(selection["symbols"]))
            and all(day is None or day in days for day in (start, end)))


def _one_development(matches):
    if not matches:
        raise ResearchBuildError("No current ETF Development scope for the requested members and score interval")
    if len(matches) > 1:
        choices = sorted({f"{name} ({row['development'][0]} to {row['development'][-1]})"
                          for name, row in matches.values()})
        raise ResearchBuildError("Multiple authorized frozen datasets fit. Select --dataset and dates: "
                                 + ", ".join(choices))
    return next(iter(matches.values()))


def select_development_scope(roots, *, name, symbols, start, end, data_kind, fields):
    """Identify an existing Development scope. Only the live reader can authorize a read."""
    prices = ["etf_close", "suspended"]
    volumes = ["etf_close", "etf_volume", "suspended"]
    grants = {}
    for key in discovery_grants(roots, prices, covering=True):
        try:
            grant = permitted(roots, key, portfolio=True)
        except (OSError, ValueError):
            continue
        if grant["data_kind"] == data_kind:
            grants[key] = grant
    if not grants:
        raise ResearchBuildError("No current ETF Development permission for these price fields")
    lake = market_lake(roots.data)
    with legacy_v1.writer_lock(lake):
        records = shared_native_cycle_records(lake)
    matches = {}
    choices = {}
    missing_volume = False
    for row in records:
        if row.get("scope") != NATIVE_CYCLE or not _matches_development(
                row, name=name, symbols=symbols, start=start, end=end, data_kind=data_kind):
            continue
        auth = row["authorization"]
        days = row["warmup"] + row["development"]
        if not days or not set(prices) <= set(auth["selection"]["fields"]):
            continue
        axis = {**auth["selection"], "start": days[0], "end": days[-1]}
        for key, grant in grants.items():
            if (auth["workspace_ref"] != grant["workspace_ref"] or auth["version_id"] != grant["version_id"]
                    or any(auth[k] != grant[k] for k in ("purpose", "allow_l3"))):
                continue
            direct = auth["grant_id"] == key
            if direct:
                if not set(fields) <= set(auth["selection"]["fields"]):
                    missing_volume = True
                    continue
            elif ("inherit_cycle" in auth or grant["selection"] != {**axis, "fields": prices}
                  and not (data_kind == "real" and grant["selection"] == {**axis, "fields": volumes})):
                continue
            if not set(fields) <= set(grant["selection"]["fields"]):
                missing_volume = True
                continue
            if not direct:
                try:
                    with research_grant_lock(roots):
                        prior_development_grant(roots, auth["grant_id"], auth["workspace_ref"], grant)
                except ResearchBuildError:
                    continue
            identity = (grant["version_id"], row["frozen_id"], auth["build_id"], row["dev_snapshot_id"],
                        tuple(axis["symbols"]))
            rank = (direct, -len(grant["selection"]["fields"]), grant["issued_at"], key)
            if identity not in choices or rank >= choices[identity][0]:
                choices[identity] = rank, key
                matches[identity] = row["name"], row
    if not matches and missing_volume:
        raise ResearchBuildError("Missing current etf_volume coverage for this version and Development interval")
    _label, row = _one_development(matches)
    key = choices[next(iter(matches))][1]
    identity = {k: row[k] for k in ("name", "cycle_id", "frozen_id", "dev_snapshot_id")}
    return key, {**identity, "version_id": row["authorization"]["version_id"],
                 "direct": key == row["authorization"]["grant_id"]}


@contextmanager
def open_etf_development(roots, *, name, symbols, start, end, data_kind, fields):
    """Share the original Discovery readers. Never pass an authorization from a result."""
    if not {"etf_close", "suspended"} <= set(fields) <= {"etf_close", "etf_volume", "suspended"}:
        raise ResearchBuildError("Unsupported ETF Development fields")
    query = dict(name=name, symbols=symbols, start=start, end=end, data_kind=data_kind)
    if dedicated_personal_dataset_lake(roots.data):
        label, row = _one_development(personal_development_choices(roots, **query))
        with open_price_portfolio(roots, label, preview=False, version_id=row["dataset_id"]) as view:
            if "etf_volume" in fields:
                view = view.factor_volume_view()
            meta = view.metadata
            if meta["data_kind"] != data_kind or not set(fields) <= set(meta["selection"]["fields"]):
                raise ResearchBuildError("Missing etf_volume permission on this named ETF freeze")
            yield label, None, view
        return

    key, record = select_development_scope(roots, fields=fields, **query)
    direct = record["direct"]
    label = record["name"]
    if direct:
        scope = native_etf_discovery(roots, label, record["cycle_id"], key,
                                     allow_real_prices=data_kind == "real", portfolio=True)
    else:
        scope = narrow_native_etf_discovery(roots, label, record["cycle_id"], key,
                                            allow_real_prices=data_kind == "real", requested_fields=fields)
    with scope as view:
        meta = view.metadata
        if (meta["data_kind"] != data_kind or meta["version_id"] != record["version_id"]
                or any(meta[k] != record[k] for k in ("frozen_id", "dev_snapshot_id", "cycle_id"))
                or not set(fields) <= set(meta["selection"]["fields"])):
            raise ResearchBuildError("Changed ETF Development scope")
        yield label, key, view
