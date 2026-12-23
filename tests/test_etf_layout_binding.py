"""Pinned metadata on a synthetic lake only."""

import pytest
from layout_test_host import native_layout_host

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.etf_frozen_layout import binding, frozen_layout
from prajna_core.data.market_versions import market_lake


def test_missing_confirmed_link_rejects_before_payload(tmp_path):
    data = tmp_path / "PrajnaData"
    lake = market_lake(data, create=True)
    record = {k: digest(k) for k in ("dataset_id", "version_id", "build_id", "frozen_id", "dev_snapshot_id")}
    record["projection_reference"] = {"selection": {"symbols": ["AAA"]}}
    assert frozen_layout(data, record) is None
    body = {"schema": "etf_frozen_layout_v1", "binding": binding(record), "member_indexes": {"AAA": digest("pin")}}
    key = digest(body)

    def write(group, name, value):
        path = lake / group / name[:2] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
        return path

    write("etf_layouts", key, canonical_json(body))
    write("etf_frozen_commits", record["dataset_id"], key)
    with pytest.raises(ValueError):
        frozen_layout(data, record)
    link = write("etf_frozen_links", record["dataset_id"], digest("wrong"))
    with pytest.raises(ValueError):
        frozen_layout(data, record)
    link.write_text(key)
    assert frozen_layout(data, record) == body["member_indexes"]
    with pytest.raises(ValueError):
        frozen_layout(data, {**record, "version_id": digest("other")})


def test_identical_members_share_objects_across_baskets(tmp_path):
    from prajna_core.adapters import legacy_v1
    from prajna_core.data.etf_layout_component import supported_target
    from prajna_core.data.etf_members import write_frozen_member

    lake = market_lake(tmp_path / "PrajnaData", create=True)
    days = {f"2025-01-0{i}": {"status": {"suspended": False, "available_at": "09:15"},
                             "daily": {"open": i, "close": i + 1, "available_at": "15:05"}}
            for i in (6, 7, 8)}

    def publish(symbol, selected):
        with legacy_v1.writer_lock(lake):
            return write_frozen_member(lake, symbol, selected, lambda: None)

    def files():
        return {p: (p.stat().st_ino, p.stat().st_mtime_ns) for group in ("etf_indexes", "etf_members")
                for p in (lake / group).glob("*/*")}

    native = native_layout_host()
    assert supported_target() is native
    if not native:
        with pytest.raises(ValueError, match="Missing or incompatible ETF layout component"):
            publish("A", days)
        assert files() == {}
        return

    pin = publish("A", days)
    publish("B", days)
    original = files()
    assert len(original) == 4
    assert publish("A", days) == pin
    publish("C", days)
    assert len(files()) == 6
    assert publish("A", dict(list(days.items())[:2])) != pin
    assert len(files()) == 8
    assert original.items() <= files().items()
