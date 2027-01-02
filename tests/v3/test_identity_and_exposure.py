"""T5–T8. Drive the current owner, registry and named App boundaries with synthetic stores."""
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, timedelta

import pytest
from rebuild_fixture import STOCK_ACCOUNT
from test_rebuild_etf_window import typed_window
from test_rebuild_stock_window import control
from test_rebuild_stock_window import sample as sample

from prajna import app, etf_window
from prajna.contracts import MonthlyEqualWeightBenchmark
from prajna.contracts.schema import digest
from prajna.portfolio import frozen_package
from prajna.registry.runner import IsolationUnavailable, PluginExecutionError, RestrictedRunner


@pytest.fixture(autouse=True)
def trusted_owner(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("PRAJNA_DATA_DIR", str(tmp_path_factory.mktemp("owner")))


DAYS = [str(d) for i in range(140) if (d := date(2025, 1, 6) + timedelta(days=i)).weekday() < 5]
A, B = "000001.XSHE", "000002.XSHE"


def grant(days, symbols=(A,), period=0, version=1):
    return dict(calendar=days, symbols=list(symbols), period=period, fields=["open_e4", "close_e4"],
                source="invented-daily", version=version)


def reserve(root, name, mode, scope):
    with closing(app._open(root)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        app._reserve(db, (name, mode), scope, digest(scope))
        return db.execute("SELECT kind FROM main.runs WHERE name=? AND mode=?", (name, mode)).fetchone()[0]


def test_exposure_durable_after_account_transaction_failure_and_new_workspace(tmp_path):
    original, restored = tmp_path / "first", tmp_path / "restored"
    for root in (original, restored):
        root.mkdir(mode=0o700)
        app._initialize(root)
    with closing(app._open(original)) as db, db:
        db.execute("CREATE TRIGGER interrupt BEFORE INSERT ON runs BEGIN SELECT RAISE(ABORT,'interrupted'); END")
    scope = grant(DAYS[70:72])
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        reserve(original, "first", "validation", scope)
    with closing(app._open(original)) as db:
        assert db.execute("SELECT count(*) FROM main.runs").fetchone() == (0,)
    # Fresh connection and independent SQLite file, after the original account transaction rolled back.
    with closing(sqlite3.connect(app._owner(restored))) as owner:
        assert owner.execute("SELECT count(*) FROM requests").fetchone() == (1,)
        assert owner.execute("SELECT symbol,day,fields FROM usage ORDER BY day").fetchall() == [
            (A, d, 3) for d in scope["calendar"]]
    assert reserve(restored, "again", "validation", scope) == "revalidation"


@pytest.mark.parametrize("prior,validation,expected", [
    pytest.param(grant(DAYS[:70]), grant(DAYS[50:], period=20), "revalidation", id="no-frozen-proof"),
    pytest.param(grant([DAYS[70]]), grant(DAYS[70:]), "revalidation", id="day-71"),
    pytest.param(grant([DAYS[70]], (A, B)), grant(DAYS[70:], (B,)), "revalidation", id="shared-member"),
    pytest.param(grant([DAYS[70]]), grant(DAYS[70:], version=2), "revalidation", id="revised-snapshot"),
])
def test_owner_reads_intersect_on_fields_symbols_and_dates(tmp_path, prior, validation, expected):
    app._initialize(tmp_path)
    reserve(tmp_path, "dev", "discovery", prior)
    assert reserve(tmp_path, "holdout", "validation", validation) == expected
    with closing(app._open(tmp_path)) as db:
        assert app._registered(db, "validation", validation["symbols"][0], validation["calendar"][0], ["close_e4"])


def test_owner_can_verify_the_pure_warmup_against_the_frozen_cut(tmp_path):
    # The owner freezes a fixed, non-fitting momentum recipe and its complete development calendar.
    # Validation uses the final 20 preceding closes, then scores and can trade only on days 71–100.
    common = dict(kind="synthetic", expires="2099-01-01T00:00:00+00:00", strategy="momentum",
                  origin=digest(["invented daily", DAYS]), modes=["discovery", "validation"])
    development = dict(grant(DAYS[:70], period=20), **common)
    validation = dict(grant(DAYS[50:], period=20), **common)
    app.provision(tmp_path, "development", development)
    app.provision(tmp_path, "holdout", validation)
    with closing(app._open(tmp_path)) as db:
        saved_dev = app._grant(db, "development", "discovery")
        saved_validation = app._grant(db, "holdout", "validation")
        score_days = saved_validation["calendar"][saved_validation["period"]:]
        assert score_days == DAYS[70:] and saved_dev["calendar"][-1] < score_days[0]
        assert {day for _, day, mask in app._scope(saved_validation) if mask == 2} == set(DAYS[50:70])
        assert saved_dev["strategy"] == saved_validation["strategy"] == "momentum"
        assert db.execute("SELECT COUNT(*) FROM main.phases").fetchone() == (0,)
    reserve(tmp_path, "development", "discovery", saved_dev)
    assert reserve(tmp_path, "holdout", "validation", saved_validation) == "unverified"


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_label_overlap_is_exposure_even_without_a_trade(tmp_path, tmp_path_factory, sample):
    control(tmp_path, data_kind="synthetic")
    root = tmp_path_factory.mktemp("reports") / "comparison"
    report = app.execute(root, "three", workspace=tmp_path, period=1, compare=True, horizons=[1])
    endpoint = report["development"][-1]
    symbol, = sample["symbols"]
    with closing(app._open(root)) as db:
        assert app._registered(db, "discovery", symbol, endpoint, ["close_e4"])
        assert db.execute("SELECT count(*) FROM phases").fetchone() == (0,)
    assert reserve(root, "scored", "validation", grant([endpoint], (symbol,))) == "revalidation"


def test_legacy_untracked_field_is_unknown(tmp_path):
    app._initialize(tmp_path)
    with closing(app._open(tmp_path)) as db, db:
        db.execute("INSERT INTO owner.usage VALUES ('discovery',?,?,?)", (A, DAYS[70], 1))
    assert reserve(tmp_path, "new", "validation", dict(grant([DAYS[70]]), fields=["dividends"])) == "unverified"


@pytest.fixture
def named_etf(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    window = typed_window(workspace, DAYS[:5])
    window.path.write_text(json.dumps(dict(window, study=dict(account=STOCK_ACCOUNT, pricing="raw", strategy="allocation"))))
    package = workspace / "PrajnaStrategies" / "allocation"
    package.mkdir(parents=True)
    pool = window["symbols"]
    manifest = dict(strategy_id="allocation", market="cn_etf", warmup_sessions=1, history_requirements={"bars": 1},
                    benchmark=MonthlyEqualWeightBenchmark(constituents=pool).to_json(),
                    execution_policy="actual-open-lot-v1", plugin_entrypoint="decision:decide", schedule_policy={},
                    parameter_schema=dict(type="object", properties=dict(share=dict(type="number", default=0.5))),
                    data_requirements=[dict(universe=pool, market="cn_etf", data_kinds=["bars", "status"],
                                            frequency="1d", price_basis="unadjusted", history_range="auto")])
    (package / "manifest.yaml").write_text(json.dumps(manifest))
    (package / "decision.py").write_text(
        "from prajna.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        "    return TargetAllocationIntent(weights={'510300': params['share'], 'CASH': 1-params['share']}), state\n"
    )
    return workspace, window


def test_defaults_normalize_at_registry_before_execution(named_etf):
    workspace, window = named_etf
    package, params, _ = frozen_package(workspace, window["symbols"], "allocation")
    assert params == {"share": .5}
    assert package.identity() == package.identity(params) != package.identity({"share": 1})


@pytest.mark.parametrize("stage", ["preflight", "load"])
def test_registry_failure_before_any_market_read_or_exposure(tmp_path, named_etf, monkeypatch, stage):
    workspace, window = named_etf
    root = tmp_path / "account"
    calls, reads = [], []
    read = etf_window.read_window

    def count_reads(*args, **kwargs):
        reads.append(tuple(kwargs["days"]))
        return read(*args, **kwargs)

    class RejectedLoad:
        def exchange(self, request):
            assert request == {"operation": "load"}
            calls.append("load")
            return {"status": "error"}

    @contextmanager
    def rejected_channel(self, package, request):
        if stage == "preflight":
            calls.append(stage)
            raise IsolationUnavailable("synthetic unavailable")
        yield RejectedLoad()

    monkeypatch.setattr(etf_window, "read_window", count_reads)
    monkeypatch.setattr(RestrictedRunner, "_replay_channel", rejected_channel)
    with pytest.raises((IsolationUnavailable, PluginExecutionError)):
        app.execute(root, "other", etf_workspace=workspace)
    assert calls == [stage]
    with closing(sqlite3.connect(app._owner(root))) as owner:
        counts = [owner.execute("SELECT count(*) FROM " + table).fetchone()[0]
                  for table in ("usage", "requests")]
    assert (len(reads), *counts) == (0, 0, 0)


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_authority_precedes_cached_report_and_cold_read_needs_no_market(tmp_path_factory, tmp_path, sample, monkeypatch):
    control(tmp_path, data_kind="synthetic")
    root = tmp_path_factory.mktemp("account") / "report"
    opts = dict(workspace=tmp_path, period=1)
    result = app.execute(root, "three", **opts)
    projected = []
    monkeypatch.setattr(app, "_stock_panel", lambda *args, **kw: projected.append(1))
    assert app.execute(root, "three", show=True, **opts) == result
    control(tmp_path, active=False)
    with pytest.raises(PermissionError):
        app.execute(root, "three", show=True, **opts)
    assert projected == []


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_comparison_cold_read_needs_no_build_or_market(tmp_path_factory, tmp_path, sample, monkeypatch):
    from prajna.features import reports

    control(tmp_path, data_kind="synthetic")
    root = tmp_path_factory.mktemp("cold") / "comparison"
    opts = dict(workspace=tmp_path, period=1, compare=True, horizons=[1, 2])
    result = app.execute(root, "three", **opts)
    calls = []
    build = reports.code_build

    def count_build():
        calls.append("build")
        return build()

    monkeypatch.setattr(reports, "code_build", count_build)
    monkeypatch.setattr(app, "_stock_panel", lambda *args, **kw: pytest.fail("cold read requested market"))
    assert app.execute(root, "three", show=True, **opts) == result
    assert calls == []


def test_changed_snapshot_or_length_recomputes_from_day_one_and_has_separate_identity(tmp_path, monkeypatch):
    from test_characterization import TRACE_DAYS as SESSIONS
    from test_characterization import named_run

    starts = []
    books = app.books

    def trace(prior, opening, day, phase, *args, **kwargs):
        if phase == "open":
            starts.append(day)
        return books(prior, opening, day, phase, *args, **kwargs)

    monkeypatch.setattr(app, "books", trace)
    runs = []
    for i, (days, changes) in enumerate(((SESSIONS[:4], {}), (SESSIONS, {}), (SESSIONS, {"late_price": True}))):
        starts.clear()
        report, _ = named_run(tmp_path / "accounts", tmp_path / str(i), days, **changes)
        assert starts == list(days[1:])
        runs.append(report)
    assert len({r["head"] for r in runs}) == 3
    for field in ("spec_id", "run_id"):
        assert all(r.get(field) for r in runs), f"named run does not expose {field}"
        assert len({r[field] for r in runs}) == 3


def test_ten_daily_ledgers_survive_restart_after_fifth_close(tmp_path, monkeypatch):
    from test_characterization import named_run, normalized_days

    # This is an admitted synthetic v2 stock study. Re-enter through App with new SQLite connections.
    days = [str(d) for i in range(17) if (d := date(2025, 1, 2) + timedelta(days=i)).weekday() < 5][:11]
    first, work = tmp_path / "continuous", tmp_path / "prices"
    expected, _ = named_run(first, work, days)
    restarted = tmp_path / "restarted"
    books = app.books

    def interrupt(prior, opening, day, phase, *args, **kwargs):
        if day == days[6] and phase == "open":
            raise InterruptedError("after fifth close")
        return books(prior, opening, day, phase, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(app, "books", interrupt)
        with pytest.raises(InterruptedError, match="after fifth close"):
            app.execute(restarted, "three", workspace=work)
    with closing(app._open(restarted)) as db:
        assert db.execute("SELECT count(*) FROM phases").fetchone() == (10,)
    rebuilt = app.execute(restarted, "three", workspace=work)
    daily = normalized_days(expected, days[-1])
    assert list(daily) == days[1:] and normalized_days(rebuilt, days[-1]) == daily


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_named_unauthorized_cache_does_not_recompute_or_disclose(tmp_path_factory, tmp_path, sample, monkeypatch):
    control(tmp_path, data_kind="synthetic")
    root = tmp_path_factory.mktemp("cache") / "comparison"
    opts = dict(workspace=tmp_path, period=1, compare=True)
    assert app.execute(root, "three", **opts)["reports"]
    control(tmp_path, active=False)
    with pytest.raises(PermissionError):
        app.execute(root, "three", **opts)


def test_registry_delivers_detached_causal_inputs_and_refuses_future(named_etf):
    from prajna.contracts import DecisionContext
    from prajna.registry.runner import inject_history

    workspace, window = named_etf
    package, _, _ = frozen_package(workspace, window["symbols"], "allocation")
    context = DecisionContext(signal_date=DAYS[1], cash=100, equity=100, shares={}, month_session=1,
                              week_start=True, rebalance_anchor_date=None, previous_order_attempted=None,
                              last_filled_target=None, last_monthly_filled_target=None, prior_close_weights=None)
    rows = [{"session": DAYS[0], "rows": [{"symbol": "510300", "close": 10}]}]
    frozen = inject_history(package, context, {"bars": rows})
    rows[0]["rows"][0]["close"] = 900
    assert frozen.warmup_windows["bars"][0]["rows"][0]["close"] == 10
    with pytest.raises(TypeError):
        frozen.warmup_windows["bars"][0]["rows"][0]["close"] = 900
    rows[0]["session"] = DAYS[2]
    with pytest.raises(ValueError, match="strictly before"):
        inject_history(package, context, {"bars": rows})


@pytest.mark.isolation
@pytest.mark.parametrize("seq", [1, 3], ids=["duplicate", "gap"])
def test_out_of_sequence_worker_frame_terminates_batch(named_etf, seq):
    from prajna.contracts import DecisionContext
    from prajna.registry.runner import inject_history

    workspace, window = named_etf
    package, params, _ = frozen_package(workspace, window["symbols"], "allocation")
    context = DecisionContext(signal_date=DAYS[1], cash=100, equity=100, shares={}, month_session=1,
                              week_start=True, rebalance_anchor_date=None, previous_order_attempted=None,
                              last_filled_target=None, last_monthly_filled_target=None, prior_close_weights=None)
    frame = inject_history(package, context, {"bars": [{"session": DAYS[0], "rows": []}]}).to_json()
    runner = RestrictedRunner()
    with runner._replay_channel(package, {"parameters": params}) as channel:
        assert channel.exchange({"operation": "load"})["status"] == "ok"
        request = {"context": frame, "state": None, "seq": 1}
        assert channel.exchange(request, day=DAYS[1])["status"] == "ok"
        # The same native worker must reject the next out-of-order message and end the batch.
        with pytest.raises((PluginExecutionError, BrokenPipeError)):
            result = channel.exchange(dict(request, seq=seq), day=DAYS[1])
            if result["status"] != "ok":
                channel.exchange(dict(request, seq=2), day=DAYS[1])


@pytest.mark.isolation
def test_default_and_explicit_default_share_spec_and_exposure(tmp_path, named_etf):
    workspace, _ = named_etf
    root = tmp_path / "report"
    opts = dict(etf_workspace=workspace, strategy="allocation")
    default = app.execute(root, "other", **opts)
    with closing(sqlite3.connect(app._owner(root))) as owner:
        usage = owner.execute("SELECT * FROM usage ORDER BY mode,symbol,day").fetchall()
    explicit = app.execute(root, "other", parameters={"share": .5}, **opts)
    changed = app.execute(root, "other", parameters={"share": 1}, **opts)
    assert default["rows"] == explicit["rows"] != changed["rows"]
    with closing(sqlite3.connect(app._owner(root))) as owner:
        assert owner.execute("SELECT * FROM usage ORDER BY mode,symbol,day").fetchall() == usage
    assert default.get("spec_id") and default["spec_id"] == explicit["spec_id"] != changed["spec_id"]


@pytest.mark.isolation
def test_top_three_and_five_reuse_fixed_scores_but_open_distinct_accounts(tmp_path, monkeypatch):
    import test_rebuild_basic438 as fixture

    from prajna import factor
    from prajna.features import definition

    workspace, root = tmp_path / "prices", tmp_path / "accounts"
    symbols = ["510300", "510500", "511260", "512100", "513300", "518880"]
    calendar = [str(d) for i in range(35) if (d := date(2024, 3, 1) + timedelta(days=i)).weekday() < 5][:23]
    encode = fixture.encode

    def timely(row):
        stamp = row["session"] + "T15:01:00+08:00"
        return encode(dict(row, system=dict(received_at=stamp, queryable_observed_by=stamp)))

    monkeypatch.setattr(fixture, "encode", timely)
    recipe = """from prajna.contracts import TargetAllocationIntent
def decide(context, state, params):
    scores = context.calendar_cursors['observed_inputs']['factor']['values']
    selected = sorted(scores, key=lambda s: (-scores[s], s))[:params['top']]
    return TargetAllocationIntent(weights={s: 1 / len(selected) for s in selected}), state
"""
    fixture.prepare(workspace, symbols, calendar, recipe, params={"top": dict(type="integer", enum=[3, 5])})
    manifest = workspace / "PrajnaStrategies/basic/manifest.yaml"
    manifest.write_text(json.dumps(dict(json.loads(manifest.read_text()), warmup_sessions=20,
                                        history_requirements={"bars": 20})))
    control_file = workspace / ".prajna/price-windows/basic_window.json"
    window = json.loads(control_file.read_text())
    spec = definition("momentum", 20, etf=True)
    window.update(warmup=calendar[:20], development=calendar[20:],
                  study=dict(window["study"], factor=spec, factor_id=digest(spec)))
    control_file.write_text(json.dumps(window))
    computed = []
    score = factor.fixed_scores

    def count(definition, sessions, panels):
        computed.append((sessions[-1], tuple(sorted(panels))))
        return score(definition, sessions, panels)

    monkeypatch.setattr(factor, "fixed_scores", count)
    def run(top):
        return app.execute(root, "basic_window", etf_workspace=workspace, parameters={"top": top},
                           strategy="basic", factor_id=digest(spec))

    three = run(3)
    first = tuple(computed)
    assert first and sorted(three["rows"][2]["state"]["positions"]) == symbols[:3]
    five = run(5)
    assert sorted(five["rows"][2]["state"]["positions"]) == symbols[:5]
    assert three["head"] != five["head"] and tuple(computed) == first
