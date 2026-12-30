from dataclasses import replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from prajna_core.data.event_visibility import Revision, visible

T = datetime(2026, 1, 12, 9, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
NOW = T + timedelta(minutes=10)
KEY = ("financials", "600001.XSHG", date(2025, 9, 30))
BASE = Revision(
    KEY,
    1,
    T - timedelta(days=30),
    T - timedelta(days=30),
    T - timedelta(days=29),
    T - timedelta(days=29),
)
NEW = Revision(KEY, 2, T, T, NOW, NOW)


def test_latest_published_first_no_receipt_fallback():
    revisions = [NEW, BASE]
    assert visible(revisions, KEY, T - timedelta(seconds=1), forward=True) == BASE
    assert visible(revisions, KEY, T, forward=False) == NEW
    with pytest.raises(ValueError, match="received"):
        visible(revisions, KEY, T, forward=True)
    assert visible(revisions, KEY, NOW, forward=True) == NEW
    with pytest.raises(ValueError):
        visible([BASE, replace(NEW, approved=NOW + timedelta(seconds=1))], KEY, NOW, forward=True)
    with pytest.raises(ValueError):
        visible([BASE, NEW, NEW], KEY, NOW, forward=False)
    with pytest.raises(ValueError):
        visible([BASE, replace(NEW, key=("dividends", *KEY[1:]))], KEY, NOW, forward=True)


def test_effective_and_public_are_both_required():
    late = replace(NEW, effective=NOW)
    assert visible([late, BASE], KEY, T, forward=False) == BASE
    assert visible([late, BASE], KEY, NOW, forward=True) == late
    with pytest.raises(ValueError):
        visible([replace(NEW, received=None, approved=None)], KEY, NOW, forward=True)


def test_dividend_progress_distinct_and_no_announcement_day():
    from prajna_core.data.event_visibility import quark_revision

    row = dict(
        symbol=KEY[1],
        report_period=KEY[2],
        progress="预案",
        version_seq=0,
        announcement_date=date(2026, 1, 9),
        available_date=T.date(),
    )
    proposal = quark_revision("dividends", row)
    implementation = quark_revision("dividends", {**row, "progress": "实施"})
    assert proposal.key != implementation.key
    assert visible([proposal], proposal.key, T, forward=False) == proposal
    with pytest.raises(ValueError):
        visible([proposal], proposal.key, T - timedelta(seconds=1), forward=False)
    with pytest.raises(ValueError):
        quark_revision("dividends", {**row, "available_date": row["announcement_date"]})
    with pytest.raises(ValueError):
        quark_revision("financials", {**row, "revision_date": T.date()})
