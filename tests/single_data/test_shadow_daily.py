"""Offline named daily gap recovery, no service or user data."""
import json
from datetime import timedelta

import pytest
from test_single_stock_year import annual_sample
from test_single_tdx_daily import AT, A, B, build_tdx_zip, packet

from prajna.data import maintenance
from prajna.data.daily_lake import file_digest
from prajna.shadow import daily


def test_named_backoff_reopens_only_missing_delivery(tmp_path, monkeypatch):
    home = tmp_path / ".prajna"
    home.mkdir(mode=0o700)
    inbox = home / "intake"
    inbox.mkdir(mode=0o700)
    year = inbox / "year"
    year.mkdir()
    _, _, _, sha, _, stamp = annual_sample(year, more=True)
    day = "2025-01-06"
    archive = inbox / "received"
    archive.write_bytes(build_tdx_zip(day, packet()))
    plan = dict(name="track", active=True, etf=False, universe=[A, B],
                admission=dict(data_kind="synthetic", approved=AT.isoformat(), symbols=[B],
                               study={"mode": "shadow"}, warmup=["2025-01-02", "2025-01-03"], development=[day]),
                deliveries=[dict(kind="quark", path="year", year=2025, sha256=sha,
                                 received=stamp.isoformat(), approved=stamp.isoformat()),
                            dict(kind="tdx", path="packet.zip", sha256=file_digest(archive),
                                 day=day, previous_session="2025-01-03", evidence="e"*64,
                                 received=AT.isoformat(), approved=AT.isoformat(), stocks=[A, B])])
    control = inbox / "track.json"
    control.touch(mode=0o600)
    control.write_text(json.dumps(plan))
    with pytest.raises(FileNotFoundError):
        daily.prepare_day(tmp_path, "unknown")
    reads = []
    local = maintenance._local

    def observe(control, item, *args):
        reads.append(item["kind"])
        return local(control, item, *args)

    monkeypatch.setattr(maintenance, "_local", observe)
    with pytest.raises(daily.PendingDay) as first:
        daily.prepare_day(tmp_path, "track")
    assert first.value.source == "tdx" and reads == ["quark", "tdx"]
    year.rename(inbox / "archived")
    control.write_text(json.dumps(dict(plan, active=False)))
    with pytest.raises(PermissionError):
        daily.prepare_day(tmp_path, "track")
    control.write_text(json.dumps(plan))
    with pytest.raises(daily.PendingDay) as restarted:
        daily.prepare_day(tmp_path, "track")
    assert restarted.value.retry_at == first.value.retry_at
    assert reads == ["quark", "tdx"]
    monkeypatch.setattr(daily, "_now", lambda: first.value.retry_at + timedelta(seconds=1))
    with pytest.raises(daily.PendingDay) as later:
        daily.prepare_day(tmp_path, "track")
    assert later.value.retry_at > first.value.retry_at + timedelta(seconds=30)
    archive.rename(inbox / "packet.zip")
    window = daily.prepare_day(tmp_path, "track")
    assert reads == ["quark", "tdx", "tdx", "tdx"]
    (inbox / "packet.zip").rename(archive)
    assert daily.prepare_day(tmp_path, "track").identity == window.identity
    assert len(reads) == 4
    control.write_text(json.dumps(dict(plan, active=False)))
    with pytest.raises(PermissionError):
        daily.prepare_day(tmp_path, "track")
