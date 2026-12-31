"""Cash-only personal history. Real matching and settlement, invented input."""

from datetime import date, datetime

import pytest

from prajna.data.stock_terms import publish, read  # noqa: E402

S = "600001.XSHG"
DAYS = ["2024-03-" + d for d in ("04", "05", "06", "07", "08", "11", "12", "13", "14", "15")]
DATES = tuple(map(date.fromisoformat, DAYS))
FACT = dict(
    symbol=S,
    event_id="event",
    source_role="issuer_announcement",
    implementation_reference="issuer-1",
    stage="implementation",
    date=DAYS[2],
    available_at=DAYS[2] + "T14:00:00+08:00",
    collected_at="2026-01-01T00:00:00+08:00",
    availability_evidence="a" * 64,
    source="fixture",
    security_class="A_share",
    currency="CNY",
    amount=2,
    amount_unit="per_10_shares",
    record_date=DAYS[4],
    ex_date=DAYS[5],
    pay_date=DAYS[8],
)


def project(root, info, symbols, days, *, as_of=None, forward=False, since=None):
    window = dict(
        approved="2026-01-02T00:00:00+08:00",
        scope="development",
        active=True,
        symbols=[S],
        warmup=DAYS[:1],
        development=DAYS[1:],
        stock_terms=info["id"],
        snapshot=info["snapshot"],
    )
    return read(
        root / "lake",
        window,
        symbols,
        days,
        as_of=as_of or datetime.fromisoformat(days[-1] + "T16:00:00+08:00"),
        forward=forward,
        since=since,
        check=lambda: True,
        limits=False,
    )[1]


def admission(tmp, facts, permit=lambda *_: True, *, proof="b", limits=None):
    from prajna.data.daily_lake import DailyLake

    root = tmp / "lake"
    lake = (DailyLake if root.exists() else DailyLake.create)(root, lambda *_: True)
    with lake.writer():
        return publish(
            lake, [S], DATES, {S: proof * 64}, facts, permit, limits=limits, evidence="a" * 64
        )


def test_cash_evidence_boundary(tmp_path):
    for k, v in [
        ("source_role", "vendor"),
        ("event_id", "   "),
        ("event_id", 1),
        ("pay_date", DAYS[8].replace("-", "")),
        ("implementation_reference", "  "),
        ("amount", 0),
        ("currency", "USD"),
        ("record_date", DAYS[6]),
        ("amount_unit", "unknown"),
        ("availability_evidence", "x"),
    ]:
        with pytest.raises(ValueError):
            admission(tmp_path, [dict(FACT, **{k: v})])
    with pytest.raises(PermissionError):
        admission(tmp_path, [FACT], lambda *_: False)
    with pytest.raises(ValueError):
        publish(None, [S], DATES, {}, [], lambda *_: True)
    w = admission(tmp_path, [FACT])
    assert w == admission(tmp_path, [FACT, FACT])

    def get(days):
        return project(tmp_path, w, [S], days)

    assert get(DAYS[:4]) == [] and get(DAYS) == [FACT]
    with pytest.raises(PermissionError):
        project(tmp_path, w, [S], DAYS, forward=True)
    p = next(tmp_path.rglob("*.json"))
    p.chmod(0o600)
    p.write_bytes(p.read_bytes().replace(b'"amount":2', b'"amount":3'))
    p.chmod(0o400)
    with pytest.raises(ValueError):
        get(DAYS)


def test_relocation_and_visible_revisions(tmp_path):
    from prajna.data.daily_lake import DailyLake

    original = dict(FACT, pay_date=DAYS[5])
    change = dict(
        original,
        stage="correction",
        amount=3,
        date=DAYS[8],
        available_at=DAYS[8] + "T17:00:00+08:00",
        availability_evidence="d" * 64,
    )
    old = admission(tmp_path, [original], limits={(S, d): (9, 11) for d in DATES})
    new = admission(tmp_path, [change, original], limits={(S, d): (8, 12) for d in DATES})
    lake = DailyLake(tmp_path / "lake", lambda *_: True)
    with pytest.raises(PermissionError):
        lake.backup(tmp_path / "denied", annual_permit=lambda *_: False)
    backup = tmp_path / "backup"
    lake.backup(backup, annual_permit=lambda *_: True)
    target = tmp_path / "elsewhere"
    target.mkdir()
    DailyLake.restore(backup, target / "lake", lambda *_: True, annual_permit=lambda *_: True)
    for ref, lower in ((old, 9), (new, 8)):
        w = dict(
            snapshot=ref["snapshot"],
            stock_terms=ref["id"],
            active=True,
            scope="development",
            approved="2026-01-02T00:00:00+08:00",
            symbols=[S],
            warmup=DAYS[:1],
            development=DAYS[1:],
            evidence="a" * 64,
        )
        bands, _ = read(
            target / "lake",
            w,
            [S],
            DAYS[-1:],
            as_of=datetime.fromisoformat(DAYS[-1] + "T16:00:00+08:00"),
            forward=False,
            check=lambda: True,
        )
        assert bands[S, DAYS[-1]]["lower"] == lower
    assert project(target, old, [S], DAYS) == [original]
    assert project(target, new, [S], DAYS) == [original, change]
    cutoff = datetime.fromisoformat(DAYS[8] + "T16:00:00+08:00")
    assert project(target, new, [S], DAYS[-1:], since=cutoff) == [original, change]
    assert project(
        target, new, [S], DAYS[8:], since=datetime.fromisoformat(DAYS[7] + "T16:00:00+08:00")
    ) == [original, change]
    with pytest.raises(PermissionError):
        project(target, new, ["600002.XSHG"], DAYS)

    # A hidden later correction cannot invalidate an earlier decision. Once
    # visible it must be checked, including during recovery of the archive.
    from prajna.contracts.schema import digest

    corrected = next(target.rglob(digest(change) + ".json"))
    corrected.chmod(0o600)
    corrected.write_bytes(corrected.read_bytes().replace(b'"amount":3', b'"amount":4'))
    corrected.chmod(0o400)
    assert project(target, new, [S], DAYS[:9], as_of=cutoff) == [original]
    with pytest.raises(ValueError, match="Changed issuer notice"):
        project(target, new, [S], DAYS)
    with pytest.raises(ValueError, match="Changed stock term object"):
        DailyLake.restore(target / "lake", target / "damaged", lambda *_: True, annual_permit=lambda *_: True)
    assert not (target / "damaged").exists()


def test_forward_never_uses_superseded_or_cancelled_event(tmp_path):
    from datetime import UTC

    original = admission(tmp_path, [FACT])
    cancellation = dict(
        FACT,
        stage="cancellation",
        amount=0,
        date=DAYS[9],
        available_at=DAYS[9] + "T14:00:00+08:00",
        availability_evidence="d" * 64,
    )
    latest = admission(tmp_path, [FACT, cancellation])
    stale = admission(tmp_path, [FACT], proof="f")
    now = datetime.now(UTC)
    with pytest.raises(PermissionError, match="Newer"):
        project(tmp_path, original, [S], DAYS, as_of=now, forward=True)
    with pytest.raises(PermissionError, match="Newer"):
        project(tmp_path, stale, [S], DAYS, as_of=now, forward=True)
    with pytest.raises(ValueError, match="Cancelled"):
        project(tmp_path, latest, [S], DAYS, as_of=now, forward=True)
    assert project(tmp_path, original, [S], DAYS) == [FACT]
    assert project(tmp_path, latest, [S], DAYS[:-1]) == [FACT]


def test_increment_across_weekend_uses_actual_cutoff(tmp_path, monkeypatch):
    import sys

    module = sys.modules[__name__]
    extended = [*DAYS, "2024-03-18", "2024-03-19"]
    monkeypatch.setattr(module, "DAYS", extended)
    monkeypatch.setattr(module, "DATES", tuple(map(date.fromisoformat, extended)))
    original = dict(FACT, pay_date=DAYS[5])
    correction = dict(
        original,
        stage="correction",
        date=DAYS[8],
        available_at=DAYS[8] + "T17:00:00+08:00",
        amount=3,
        availability_evidence="c" * 64,
    )
    version = admission(tmp_path, [original, correction])
    previous = datetime.fromisoformat(DAYS[8] + "T16:00:00+08:00")
    whole = project(tmp_path, version, [S], DAYS[9:], since=previous)
    seen = []
    for day, clock in zip(DAYS[9:], ("17:15", "16:30", "15:56"), strict=True):
        now = datetime.fromisoformat(day + "T" + clock + ":00+08:00")
        seen.extend(project(tmp_path, version, [S], [day], as_of=now, since=previous))
        previous = now
    assert whole == seen == [original, correction]


def test_generated_terms_retry_after_interrupted_inspection(tmp_path):
    from hashlib import sha256

    from prajna.data.daily_lake import DailyLake

    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    body = b'{"version":1}'
    sha = sha256(body).hexdigest()
    path = lake.data / "main" / "stock_terms_objects" / (sha + ".json")

    def interrupted(candidate):
        assert candidate.read_bytes() == body
        raise InterruptedError

    with pytest.raises(InterruptedError):
        lake.store_object(path, body, len(body), sha, interrupted)
    assert not path.exists()
    with pytest.raises(ValueError, match="digest"):
        lake.store_object(path, b'{"version":2}', len(body), sha, interrupted)
    assert not path.exists()
    for _ in range(2):
        assert lake.store_object(path, body, len(body), sha, lambda p: p.read_bytes()) == (path, body)
