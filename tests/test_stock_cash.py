"""Cash-only personal history. Real matching and settlement, invented input."""

from datetime import date, datetime

import pytest

from prajna_core.adapters import legacy_v1 as engine

pytest.importorskip("duckdb")
from prajna_core.data.stock_terms import publish, read  # noqa: E402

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
    from prajna_core.data.daily_lake import DailyLake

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


def test_cash_paid_once_and_late_correction(tmp_path):
    fix = dict(
        FACT,
        stage="correction",
        date=DAYS[9],
        available_at=DAYS[9] + "T14:00:00+08:00",
        amount=3,
        availability_evidence="c" * 64,
    )
    orig = admission(tmp_path, [FACT])
    w = admission(tmp_path, [FACT, fix])
    assert w != orig
    assert (
        project(
            tmp_path, w, [S], DAYS[-1:], as_of=datetime.fromisoformat(DAYS[9] + "T13:59:59+08:00")
        )
        == []
    )
    assert project(tmp_path, w, [S], DAYS[-1:]) == [FACT, fix]
    assert project(tmp_path, orig, [S], DAYS[-1:]) == []
    evening = dict(fix, date=DAYS[8], available_at=DAYS[8] + "T17:00:00+08:00")
    after = admission(tmp_path, [FACT, evening])
    assert project(tmp_path, after, [S], DAYS[8:9]) == [FACT]
    assert project(tmp_path, after, [S], DAYS[-1:]) == [FACT, evening]
    assert (
        project(
            tmp_path, after, [S], DAYS[-1:], since=datetime.fromisoformat(evening["available_at"])
        )
        == []
    )
    assert project(tmp_path, orig, [S], DAYS) == [FACT]
    since = datetime.fromisoformat(DAYS[8] + "T16:00:00+08:00")
    assert project(tmp_path, after, [S], DAYS[-1:], since=since) == [FACT, evening]
    assert project(tmp_path, w, [S], DAYS[:-1]) == [FACT]
    bars = []
    derived = []
    for d, v in zip(DAYS, (9, 10, 11, 12, 13, 12, 11, 10, 9, 8), strict=True):
        base = dict(
            date=d,
            symbol=S,
            available_at=d + "T15:31:00+08:00",
            availability_evidence="synthetic",
            personal_history_assumption="dated_daily_after_close",
            personal_available_at=d + "T15:31:00+08:00",
        )
        bars.append(
            dict(
                base,
                open=v,
                volume=1000000,
                close=v,
                trading_status="trading",
                close_available_at=None,
                personal_close_available_at=base["available_at"],
            )
        )
        derived.append(dict(base, value=v))
    data = dict(
        raw_bars=bars,
        derived=derived,
        corporate_actions=[],
        dividend_facts=project(tmp_path, w, [S], DAYS),
        calendar=[dict(date=d) for d in DAYS],
    )

    def run(reinvest=False, slip=0, fee=5.0):
        # Fixed test inputs for the public executor. No additional portfolio algorithm.
        def fixture(history, state):
            if state["signal_date"] == DAYS[1]:
                amount = 57000
            elif reinvest and state["dividends"]["payments"]:
                amount = state["dividends"]["payments"][0]["amount"]
            else:
                return None
            return {"purpose_orders": {S: dict(purpose="core", side="buy", amount=amount)}}

        rule = engine.ACTUAL_OPEN_LOT_RULES
        return engine.run_partition_strategy(
            data,
            "test",
            "sample",
            fixture,
            partition_name="personal-history",
            signal_window_sessions=1,
            scoring_start=DAYS[1],
            decision_policy=engine.normalize_decision_policy(
                engine.AFTER_CLOSE_COMMON_POLICY, signal_cutoff="16:00"
            ),
            history_requirements=[dict(id="close", observations=1, mode="valid_observations")],
            slippage_bps=slip,
            transaction_cost_bps=fee,
            execution_rule_version=rule,
            valuation_policy_version=engine.CARRY_FORWARD_SUSPENDED_VALUATION,
            lot_sizes={S: 100},
            symbol_order=(S,),
            schema_version=3,
            stock_pool=dict(
                version="test",
                execution_policy=rule,
                securities=[dict(symbol=S, lot_size=100, exchange="SSE")],
            ),
            personal_history=True,
            daily_stock_selection=True,
        )

    account = run()
    assert len(account["fills"]) == 1
    series = {v["date"]: v for v in account["equity_curve"]}
    q = series[DAYS[4]]["dividends"]["record_entitlements"][0]["quantity"]
    assert q > 0 and q % 100 == 0
    for i, d in enumerate(DAYS[2:], 2):
        assert series[d]["cash"] == pytest.approx(
            series[DAYS[2]]["cash"] + q * (0 if i < 8 else 0.2 if i == 8 else 0.3)
        )
        assert series[d]["dividend_receivables"] == pytest.approx(q * 0.2 if 5 <= i < 8 else 0)
    data["dividend_facts"] = [FACT]
    b = run(reinvest=True)
    assert len(b["fills"]) == 2 and b["fills"][-1]["date"] == DAYS[9]
    data["dividend_facts"] = []
    bars[2].update(open=30, price_limits=dict(lower=25.0, upper=30.01, evidence="verified"))
    capped = run(slip=5, fee=3)
    assert project(tmp_path, orig, [S], DAYS) == [FACT]
    since = datetime.fromisoformat(DAYS[8] + "T16:00:00+08:00")
    assert project(tmp_path, after, [S], DAYS[-1:], since=since) == [FACT, evening]
    assert capped["fills"][0]["price"] == 30.01


def test_named_coverage_requires_current_authority(tmp_path, capsys):
    from test_stock_year import annual_sample

    from prajna_core.data.stock_month import refresh_year
    from prajna_core.discovery import main
    from prajna_core.market.stock_discovery import bind_stocks
    from prajna_core.workspace.roots import resolve_workspace

    roots = resolve_workspace(tmp_path)
    args = annual_sample(tmp_path, more=True)
    roots.state_path.parent.mkdir(mode=0o700)
    roots.strategies.mkdir(mode=0o700)
    refresh_year(*args, permit=lambda *_: True)
    args[0].root.rename(roots.data)
    s = "000001.XSHE"
    days = [date(2025, 1, 2), date(2025, 1, 3)]
    kw = dict(terms={(s, d): (9, 11) for d in days}, evidence="a" * 64, check=lambda: True)
    base = [roots, "pool", [s], days[:1], days[1:]]
    review = {s: "b" * 64}
    with pytest.raises(PermissionError):
        bind_stocks(
            *base, **kw, cash_coverage=review, permit=lambda source, *_: source != "cash-coverage"
        )
    import json

    control = bind_stocks(
        *base, **kw, cash_coverage=review, permit=lambda *_: True, retain_limits=True
    )
    w = json.loads(control.read_bytes())

    def get():
        return read(
            roots.data,
            w,
            [s],
            [str(days[1])],
            as_of=datetime.fromisoformat("2025-01-03T16:00:00+08:00"),
            forward=False,
            check=lambda: json.loads(control.read_bytes()) == w,
        )

    limits, notices = get()
    assert list(limits) == [(s, str(days[1]))] and not notices
    assert limits[s, str(days[1])] == dict(lower=9, upper=11, evidence="a" * 64)
    command = [
        "stock",
        "--workspace",
        str(tmp_path),
        "run",
        "--dataset",
        "pool",
        "--strategy",
        "momentum",
        "--parameters",
        '{"lookback":1}',
        "--run",
        "trial",
    ]
    assert main(command) == 0
    response = json.loads(capsys.readouterr().out)
    resume = [
        "stock",
        "--workspace",
        str(tmp_path),
        "resume",
        "--dataset",
        "pool",
        "--run",
        "trial",
        "--verify-inputs",
    ]
    assert main(resume) == 0
    assert json.loads(capsys.readouterr().out) == response and get() == (limits, [])
    control.write_text(json.dumps(dict(w, active=False)))
    with pytest.raises(PermissionError):
        get()
    assert main(resume) == 2


def test_relocation_and_visible_revisions(tmp_path):
    from prajna_core.data.daily_lake import DailyLake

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
