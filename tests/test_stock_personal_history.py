"""Personal stock history must not back-sign a later archive as market evidence."""
from cli_helpers import cli, ok, write_json
from test_issue128_market_cli import request


def _build(tmp_path, *, next_open="10", known_late=False, suspension=False, missing=False, known_status_late=False):
    days = ["2024-07-08", "2024-07-09", "2024-07-10", "2024-07-11", "2024-07-12"]
    add, query, manifest = request(tmp_path / "incoming", days)
    # The local record is invented. BaoStock date-only fields match the real
    # adapter's schema; there is no original publication timestamp.
    manifest["data_kind"] = "real"
    add("profile", "security_profile", "exchange-records-v1", {
        "board": "main_board", "listing_date": "2003-01-02", "listing_type": "ipo",
    }, query)
    add("status", "trading_status", "exchange-records-v1", {"records": [
        ({"date": day, "status": "suspended", **({"available_at": "2026-07-21T10:00:00+08:00"} if known_status_late else {})}
         if suspension and i == 1 else
         {"date": day, "status": "trading", "risk_warning": False,
          "price_reference": 10, "previous_close": 10}) for i, day in enumerate(days)
    ]}, query, available="2026-07-21T10:00:00+08:00" if suspension else "2026-07-20T15:00:00+08:00")
    fields = ["date", "code", "open", "high", "low", "close", "volume", "preclose", "adjustflag", "tradestatus", "isST"]
    add("quotes", "price_archive", "baostock-day-v1", {
        "error_code": "0", "fields": fields, "rows": [
            [day, "sh.600001", next_open if i == 1 else "10", next_open if i == 1 else "10",
             "10", "10", "10000", "10", "3", "1", "0"] for i, day in enumerate(days)
            if not ((suspension or missing) and i == 1)
        ],
    }, query, available="2026-07-21T10:00:00+08:00")
    if known_late:
        add("late_original", "price_archive", "exchange-records-v1", {
            "price_basis": "unadjusted", "volume_unit": "shares", "records": [{
                "date": days[1], "open": 10, "high": 10, "low": 10, "close": 10, "volume": 10000,
                "close_available_at": days[1] + "T16:00:00+08:00",
            }],
        }, query)
    source = write_json(tmp_path / "incoming" / "sync.json", manifest)
    store = ("--data-root", str(tmp_path / "data"))
    build = ok(cli("data", "sync", *store, "--input", str(source)))["build_id"]
    return build, days, store


def test_verified_build_personal_history_is_separate_from_strict(tmp_path):
    build, days, store = _build(tmp_path)
    command = ("data", "verify", *store, "--build-id", build)
    strict = ok(cli(*command))
    assert not strict["stock_research_coverage"]["common_research_ranges"]
    result = ok(cli(*command, "--personal-history"))
    # Existing strict result and immutable archive identity remain unchanged.
    assert result["stock_research_coverage"] == strict["stock_research_coverage"]
    assert result["build_id"] == build
    personal = result["personal_stock_research_coverage"]
    assert personal["common_research_ranges"] == [{"start": days[0], "end": days[-1], "sessions": 5}]
    assert personal["historical_availability_verified"] is False
    assert personal["assumed_price_sessions"] == 5
    assert ok(cli(*command)) == strict


def test_personal_replay_uses_prior_close_not_future_open(tmp_path):
    from prajnatrade.stock_personal_history import replay_personal_stock_history

    def run(folder, opening):
        build, days, _ = _build(folder, next_open=opening)
        seen = []

        def strategy(history, state):
            seen.append(history.to_dict("records"))
            return {"600001": 0.5, "CASH": 0.5} if len(seen) == 1 else None

        report = replay_personal_stock_history(folder / "data", build, strategy,
            symbols=["600001"], start=days[0], end=days[-1])
        assert report["partition_name"] == "personal-history"
        assert report["formal_validation_eligible"] is False and "snapshot_id" not in report
        assert report["signals"][0]["date"] == days[0]
        assert report["signals"][0]["execution_date"] == days[1]
        assert report["fills"][0]["date"] == days[1]
        assert all(row["nav"] is not None for row in report["equity_curve"])
        return report, seen

    left, left_seen = run(tmp_path / "base", "10")
    right, right_seen = run(tmp_path / "future-open", "10.10")
    assert left_seen[0] == right_seen[0]
    assert left["signals"][0]["target_weights"] == right["signals"][0]["target_weights"]
    assert left["fills"][0]["price"] != right["fills"][0]["price"]


def test_only_after_close_and_no_promotion_of_explicit_late_price(tmp_path):
    build, days, store = _build(tmp_path, known_late=True)
    command = ("data", "verify", *store, "--build-id", build, "--personal-history")
    result = ok(cli(*command))["personal_stock_research_coverage"]
    assert result["assumed_price_sessions"] == 4
    assert all(not (span["start"] <= days[1] <= span["end"]) for span in result["common_research_ranges"])
    assert any(gap["date"] == days[1] and gap["reason"] == "close_after_cutoff" for gap in result["gaps"])
    before_close = ok(cli(*command, "--signal-cutoff", "14:59"))["personal_stock_research_coverage"]
    assert not before_close["common_research_ranges"]


def test_personal_view_keeps_suspension_and_missing_price_not_tradable(tmp_path):
    for kind in ("suspension", "missing"):
        build, days, store = _build(tmp_path / kind, **{kind: True})
        result = ok(cli("data", "verify", *store, "--build-id", build, "--personal-history"))
        coverage = result["personal_stock_research_coverage"]
        assert coverage["assumed_price_sessions"] <= 4
        assert all(not (span["start"] <= days[1] <= span["end"]) for span in coverage["common_research_ranges"])
        assert any(gap["date"] == days[1] and gap["reason"] in ("confirmed_suspension", "missing_price_archive")
                   for gap in coverage["gaps"])


def test_personal_view_is_not_a_sealable_snapshot(tmp_path):
    from prajnatrade.data_replay import snapshot_payload
    from prajnatrade.local_data import read_verified_build
    from prajnatrade.stock_personal_history import personal_history_rows

    build, _, _ = _build(tmp_path)
    market_evidence = {}
    manifest, rows = read_verified_build(tmp_path / "data", build, market_evidence=market_evidence)
    view, assumed = personal_history_rows(manifest, rows, market_evidence)
    assert assumed == len(rows["raw_bars"])
    assert all(raw["available_at"] == projected["available_at"]
               and raw["close_available_at"] == projected["close_available_at"]
               and raw["collected_at"] == projected["collected_at"]
               for raw, projected in zip(rows["raw_bars"], view["raw_bars"], strict=True))
    path = write_json(tmp_path / "personal.json", snapshot_payload(manifest, view))
    result = cli("snapshot", "seal", "--input", str(path), "--store", str(tmp_path / "snapshots"))
    assert result.returncode != 0 and "personal stock history projection" in result.stderr


def test_historical_suspension_bridge_only_recovers_following_sessions(tmp_path):
    for known in (False, True):
        build, days, store = _build(tmp_path / str(known), suspension=True, known_status_late=known)
        report = ok(cli("data", "verify", *store, "--build-id", build, "--personal-history"))
        coverage = report["personal_stock_research_coverage"]
        assert coverage["assumed_suspension_bridges"] == (0 if known else 1)
        assert any(gap["date"] == days[1] and gap["reason"] == "confirmed_suspension" for gap in coverage["gaps"])
        if known:
            assert any(gap["date"] == days[2] and gap["reason"] == "derived_after_cutoff" for gap in coverage["gaps"])
        else:
            assert coverage["common_research_ranges"] == [
                {"start": days[0], "end": days[0], "sessions": 1},
                {"start": days[2], "end": days[-1], "sessions": 3},
            ]


def _mixed_build(tmp_path, *, restrictions=True, missing_held=False, empty_day=False, unexplained_ex=False,
                 explicit_halt_time=None, risk_restricted=True, risk_close="10", explicit_ex_time=None,
                 risk_quote_time=None, late_dividend_time=None, ex_reference=9.8, ex_open="10"):
    days = ["2024-07-08", "2024-07-09", "2024-07-10", "2024-07-11", "2024-07-12", "2024-07-15"]
    add, query, manifest = request(tmp_path / "incoming", days)
    manifest["data_kind"] = "real"
    symbols = ("600001", "600002", "600003")
    manifest["stock_pool"]["securities"] = [{"exchange": "SSE", "symbol": symbol, "lot_size": 100} for symbol in symbols]
    fields = ["date", "code", "open", "high", "low", "close", "volume", "preclose", "adjustflag", "tradestatus", "isST"]
    for symbol in symbols:
        q = {**query, "symbol": symbol}
        suspended = ({days[2], days[3]} if restrictions and symbol == symbols[1] and not missing_held else set())
        missing = {days[2], days[3]} if missing_held and symbol == symbols[1] else set()
        if empty_day:
            suspended.add(days[2])
        risk = {days[2], days[3]} if restrictions and risk_restricted and symbol == symbols[2] else set()
        ex = {days[2]} if unexplained_ex and symbol == symbols[1] else set()
        add(f"profile-{symbol}", "security_profile", "exchange-records-v1", {
            "board": "main_board", "listing_date": "2003-01-02", "listing_type": "ipo",
        }, q)
        add(f"status-{symbol}", "trading_status", "exchange-records-v1", {"records": [
            ({"date": day, "status": "suspended", **({"available_at": day + explicit_halt_time} if explicit_halt_time else {})}
             if day in suspended else
            {"date": day, "status": "trading", "risk_warning": day in risk,
             "price_reference": ex_reference if day in ex else 10, "previous_close": 10,
             **({"available_at": day + explicit_ex_time} if day in ex and explicit_ex_time else {})}) for day in days
        ]}, q, available="2026-07-21T10:00:00+08:00")
        if risk_quote_time and symbol == symbols[2]:
            add(f"quotes-{symbol}", "price_archive", "exchange-records-v1", {
                "price_basis": "unadjusted", "volume_unit": "shares", "records": [
                    {"date": day, "open": 10, "high": float(risk_close) if day in risk else 10,
                     "low": 10, "close": float(risk_close) if day in risk else 10, "volume": 10000,
                     "close_available_at": day + (risk_quote_time if day in risk else "T15:00:00+08:00")}
                    for day in days if day not in suspended | missing
                ],
            }, q, available="2026-07-21T10:00:00+08:00")
        else:
            add(f"quotes-{symbol}", "price_archive", "baostock-day-v1", {
                "error_code": "0", "fields": fields, "rows": [
                    [day, f"sh.{symbol}", ex_open if day in ex else "10",
                     ex_open if day in ex else risk_close if day in risk else "10", "10", risk_close if day in risk else "10",
                     "10000", str(ex_reference) if day in ex else "10", "3", "1", "1" if day in risk else "0"]
                    for day in days if day not in suspended | missing
                ],
            }, q, available="2026-07-21T10:00:00+08:00")
    if late_dividend_time:
        terms = {"symbol": symbols[1], "event_id": "test-dividend", "stage": "implementation",
                 "security_class": "A_share", "currency": "CNY", "amount_unit": "per_share", "amount": 1,
                 "record_date": days[1], "ex_date": days[2], "pay_date": days[3],
                 "implementation_reference": "test-issuer"}
        for label, body, role, stamp in (
            ("implementation", terms, "issuer_announcement", days[0] + "T14:30:00+08:00"),
            ("correction", {"symbol": symbols[1], "event_id": "test-dividend", "stage": "correction",
                            "implementation_reference": "test-issuer", "cash_per_share_cny": 2},
             "vendor", days[3] + late_dividend_time),
        ):
            path = write_json(tmp_path / "incoming" / f"{label}.json", body)
            manifest["evidence"].append({"path": path.name, "kind": "dividend_announcement", "source": f"fixture:{label}",
                                         "source_role": role, "available_at": stamp, "collected_at": "2026-07-21T10:00:00+08:00"})
    source = write_json(tmp_path / "incoming" / "sync.json", manifest)
    build = ok(cli("data", "sync", "--data-root", str(tmp_path / "data"), "--input", str(source)))["build_id"]
    return build, days, symbols


def test_daily_stock_pool_keeps_held_restrictions_and_other_orders(tmp_path):
    from prajnatrade.stock_personal_history import replay_personal_stock_history

    build, days, symbols = _mixed_build(tmp_path)
    normal, suspended, risk = symbols
    states = []

    def strategy(history, state):
        states.append((state["signal_date"], state["eligible_symbols"], list(history["symbol"].unique())))
        day = state["signal_date"]
        if day == days[0]:
            return {normal: .2, suspended: .2, risk: .2, "CASH": .4}
        if day == days[1]:
            return {"weights": {normal: .4, suspended: .25, risk: .25, "CASH": .1},
                    "fixed_amounts": {normal: 5000}}
        if day == days[2]:
            return {"weights": {normal: .55, "CASH": .45}, "fixed_amounts": {normal: 5000}}
        if day == days[3]:
            return {normal: .6, "CASH": .4}
        return None

    result = replay_personal_stock_history(tmp_path / "data", build, strategy,
        symbols=symbols, start=days[0], end=days[-1], selection="daily")
    assert len(result["equity_curve"]) == len(days)
    for d in days[2:4]:
        nav = next(row for row in result["equity_curve"] if row["date"] == d)
        assert nav["holdings"][suspended]["quantity"] > 0 and nav["holdings"][risk]["quantity"] > 0
        assert nav["holdings"][suspended]["valuation_basis"] == "carried_forward_prior_close"
        assert nav["holdings"][suspended]["close"] is None
        assert nav["holdings"][risk]["valuation_basis"] == "restricted_security_close_only"
        assert nav["nav"] is not None
        assert {fill["symbol"] for fill in result["fills"] if fill["date"] == d} == {normal}
    assert states[0][1] == list(symbols)
    assert states[2][1] == states[2][2] == [normal]
    assert states[3][1] == states[3][2] == [normal]
    assert states[4][1] == list(symbols)
    # The order placed while names were excluded cannot silently liquidate on resumption.
    assert {fill["symbol"] for fill in result["fills"] if fill["date"] == days[4]} <= {normal}
    prior = result["equity_curve"][1]["holdings"]
    after = result["equity_curve"][4]["holdings"]
    assert [prior[s]["quantity"] for s in (suspended, risk)] == [after[s]["quantity"] for s in (suspended, risk)]
    assert all(row["cash"] >= 0 for row in result["equity_curve"])
    assert result["historical_correction_risk"] is True
    # The independent coverage report retains all dates and separates market evidence from NAV.
    coverage = ok(cli("data", "verify", "--data-root", str(tmp_path / "data"), "--build-id", build,
                      "--personal-history"))["personal_stock_research_coverage"]["daily_stock_scope"]
    assert coverage["calendar_sessions"] == len(days) and coverage["sessions_without_candidates"] == 0
    assert coverage["portfolio_nav_verified"] is False
    mixed = next(row for row in coverage["daily"] if row["date"] == days[2])
    assert mixed["candidate_symbols"] == [normal] and mixed["execution_evidence_count"] == 1
    assert mixed["close_mark_evidence_count"] == 2 and mixed["confirmed_no_trade_count"] == 1
    assert mixed["risk_warning_mark_only_symbols"] == [risk]
    # Reconcile every close against independently observed price or authorized carry.
    for point in result["equity_curve"]:
        assert abs(point["nav"] - point["cash"] - sum(x["market_value"] for x in point["holdings"].values())) < 1e-7

    comparison, _, _ = _mixed_build(tmp_path / "all-normal", restrictions=False)
    common = replay_personal_stock_history(tmp_path / "all-normal" / "data", comparison,
        lambda history, state: {normal: .2, suspended: .2, risk: .2, "CASH": .4},
        symbols=symbols, start=days[0], end=days[-1], selection="common")
    daily = replay_personal_stock_history(tmp_path / "all-normal" / "data", comparison,
        lambda history, state: {normal: .2, suspended: .2, risk: .2, "CASH": .4},
        symbols=symbols, start=days[0], end=days[-1], selection="daily")
    assert [row["nav"] for row in common["equity_curve"]] == [row["nav"] for row in daily["equity_curve"]]
    assert common["fills"] == daily["fills"]
    future = replay_personal_stock_history(tmp_path / "all-normal" / "data", comparison,
        lambda history, state: {normal: .2, suspended: .2, risk: .2, "CASH": .4},
        symbols=symbols, start=days[0], end=days[-1], selection="daily")
    # Both versions had identical prices/status up to D1; changing D2 status does not influence D0 inputs.
    assert future["signals"][0]["eligible_symbols"] == result["signals"][0]["eligible_symbols"]
    assert future["signals"][0]["target_weights"] == result["signals"][0]["target_weights"]
    assert future["signals"][0]["total_return_values"] == result["signals"][0]["total_return_values"]


def test_unknown_held_valuation_pauses_weights_not_independent_amounts(tmp_path):
    from prajnatrade.stock_personal_history import replay_personal_stock_history

    build, days, symbols = _mixed_build(tmp_path, missing_held=True)
    normal, missing, risk = symbols

    def strategy(history, state):
        if state["signal_date"] == days[0]:
            return {normal: .2, missing: .2, risk: .2, "CASH": .4}
        if state["signal_date"] == days[2]:
            assert state["equity"] is None and state["eligible_symbols"] == [normal]
            # Independent cash budget. No sale proceeds or total-equity input required.
            return {"weights": {"CASH": 1}, "fixed_amounts": {normal: 5000}}
        if state["signal_date"] == days[3]:
            assert state["equity"] is None
            return {normal: .4, "CASH": .6}
        return None

    result = replay_personal_stock_history(tmp_path / "data", build, strategy,
        symbols=symbols, start=days[0], end=days[-1])
    assert result["equity_curve"][2]["nav"] is None and result["equity_curve"][3]["nav"] is None
    assert result["equity_curve"][2]["holdings"][missing]["quantity"] > 0
    assert result["equity_curve"][2]["holdings"][missing]["market_value"] is None
    assert [f["symbol"] for f in result["fills"] if f["date"] == days[3]] == [normal]
    assert not [f for f in result["fills"] if f["date"] == days[4]]
    assert any(r["date"] == days[3] and r["signal_status"] == "weight_basis_unknown" for r in result["decision_records"])
    assert all(row["cash"] >= 0 for row in result["equity_curve"])


def test_no_eligible_stock_day_keeps_calendar_and_does_not_call_strategy(tmp_path):
    from prajnatrade.stock_personal_history import replay_personal_stock_history

    build, days, symbols = _mixed_build(tmp_path, restrictions=False, empty_day=True)
    called = []

    def strategy(history, state):
        called.append(state["signal_date"])
        return None

    result = replay_personal_stock_history(tmp_path / "data", build, strategy,
        symbols=symbols, start=days[0], end=days[-1])
    assert days[2] not in called
    assert [row["date"] for row in result["equity_curve"]] == days
    assert any(r["date"] == days[2] and r["signal_status"] == "no_eligible_stock" for r in result["decision_records"])
    assert days[3] in called
    assert not result["fills"]


def test_unexplained_rights_do_not_authorize_trade_or_held_nav(tmp_path):
    from prajnatrade.stock_personal_history import replay_personal_stock_history

    build, days, symbols = _mixed_build(tmp_path, restrictions=False, unexplained_ex=True,
                                         explicit_ex_time="T08:30:00+08:00")
    normal, unresolved, other = symbols

    def strategy(history, state):
        if state["signal_date"] == days[0]:
            return {normal: .2, unresolved: .2, other: .2, "CASH": .4}
        if state["signal_date"] == days[1]:
            return {"weights": {"CASH": 1}, "fixed_amounts": {normal: 5000, unresolved: 5000}}
        if state["signal_date"] == days[2]:
            assert unresolved not in state["eligible_symbols"] and state["equity"] is None
        return None

    result = replay_personal_stock_history(tmp_path / "data", build, strategy,
        symbols=symbols, start=days[0], end=days[-1])
    assert result["equity_curve"][2]["nav"] is None
    assert result["equity_curve"][2]["holdings"][unresolved]["market_value"] is None
    assert all(point["nav"] is None for point in result["equity_curve"][2:])
    assert normal in {f["symbol"] for f in result["fills"] if f["date"] == days[2]}
    assert unresolved not in {f["symbol"] for f in result["fills"] if f["date"] == days[2]}
    attempt = next(x for x in result["order_attempts"] if x["date"] == days[2])
    assert any(u["symbol"] == unresolved and u["reason"] == "unexplained_ex_right_reference" for u in attempt["unfilled"])


def test_opening_sizing_ignores_after_close_status_and_risk_price_evidence(tmp_path):
    from prajnatrade.stock_personal_history import replay_personal_stock_history

    def run(folder, *, fixed, **config):
        build, days, symbols = _mixed_build(folder, **config)
        normal, held_halt, held_risk = symbols

        def strategy(history, state):
            if state["signal_date"] == days[0]:
                return {normal: .2, held_halt: .2, held_risk: .2, "CASH": .4}
            if state["signal_date"] == days[1]:
                target = {normal: .4, held_halt: .25, held_risk: .25, "CASH": .1}
                return {"weights": target, "fixed_amounts": {normal: 5000}} if fixed else target
            return None

        result = replay_personal_stock_history(folder / "data", build, strategy,
            symbols=symbols, start=days[0], end=days[-1])
        attempt = next(row for row in result["order_attempts"] if row["date"] == days[2])
        fills = [row for row in result["fills"] if row["date"] == days[2]]
        return result, attempt, fills, normal, held_halt

    for fixed in (False, True):
        left, la, lf, normal, _ = run(tmp_path / f"date-only-{fixed}", fixed=fixed)
        right, ra, rf, _, _ = run(tmp_path / f"after-close-{fixed}", fixed=fixed,
                              explicit_halt_time="T15:31:00+08:00", risk_close="10.10")
        assert la["valuation_only_opening_marks"] == ra["valuation_only_opening_marks"] == {}
        assert left["signals"][1]["target_weights"] == right["signals"][1]["target_weights"]
        assert lf == rf and left["equity_curve"][2]["cash"] == right["equity_curve"][2]["cash"]
        assert left["equity_curve"][2]["nav"] != right["equity_curve"][2]["nav"]  # close-only mark can legitimately differ
        if fixed:
            assert {fill["symbol"] for fill in lf} == {normal}
        else:
            assert not lf
            assert any(row["symbol"] == normal and row["reason"] == "equity_basis_unknown" for row in la["unfilled"])

    # A real, already available opening notice (distinct from the date-only
    # bridge) allows use of the prior reliable close for a known frozen holding.
    a, attempt, fills, normal, held_halt = run(tmp_path / "known-at-open", fixed=False,
        explicit_halt_time="T08:30:00+08:00", risk_restricted=False)
    assert attempt["valuation_only_opening_marks"] == {held_halt: 10.0}
    assert normal in {fill["symbol"] for fill in fills}
    assert held_halt not in {fill["symbol"] for fill in fills}
    assert a["equity_curve"][2]["holdings"][held_halt]["valuation_basis"] == "carried_forward_prior_close"


def test_late_rights_and_dividend_disputes_do_not_change_earlier_open(tmp_path):
    from prajnatrade.stock_personal_history import replay_personal_stock_history

    def run(folder, *, selection="daily", **fixture):
        build, days, symbols = _mixed_build(folder, restrictions=False, **fixture)
        normal, affected, other = symbols

        def strategy(history, state):
            if state["signal_date"] == days[0]:
                return {normal: .2, affected: .2, other: .2, "CASH": .4}
            if state["signal_date"] in (days[1], days[2]):
                return {"weights": {normal: .4, affected: .3, other: .1, "CASH": .2},
                        "fixed_amounts": {normal: 3000, affected: 2000}}
            return None

        result = replay_personal_stock_history(folder / "data", build, strategy,
            symbols=symbols, start=days[0], end=days[-1], selection=selection)
        return result, days, affected

    normal, days, _ = run(tmp_path / "normal")
    late, _, affected = run(tmp_path / "late-rights", unexplained_ex=True, explicit_ex_time="T15:31:00+08:00")
    d2 = days[2]
    # The price reference became known after the signal cutoff, not at open.
    def economics(report, day):
        return [{key: value for key, value in fill.items() if key != "open_evidence"}
                for fill in report["fills"] if fill["date"] == day]

    # The explicitly late reference cannot qualify that name's price band.
    # Two alternative late references cannot change that opening's matching.
    other_late, _, _ = run(tmp_path / "late-rights-alternative", unexplained_ex=True,
                           explicit_ex_time="T15:31:00+08:00", ex_reference=9.9)
    assert economics(late, d2) == economics(other_late, d2)
    assert {fill["symbol"] for fill in economics(late, d2)} == {"600001"}
    assert [f for f in economics(normal, d2) if f["symbol"] == "600001"] == economics(late, d2)
    assert late["equity_curve"][2]["nav"] is None
    assert late["equity_curve"][2]["decision_valuation"]["nav"] is not None
    assert late["equity_curve"][2]["holdings"][affected]["market_value"] is None
    band_a, _, _ = run(tmp_path / "late-band-a", unexplained_ex=True, explicit_ex_time="T15:31:00+08:00",
                        ex_reference=9.8, ex_open="10.78")
    band_b, _, _ = run(tmp_path / "late-band-b", unexplained_ex=True, explicit_ex_time="T15:31:00+08:00",
                        ex_reference=9.9, ex_open="10.78")
    assert economics(band_a, d2) == economics(band_b, d2)
    assert all(f["symbol"] != affected for f in economics(band_a, d2))
    same_late, _, _ = run(tmp_path / "late-same-ref", unexplained_ex=True, explicit_ex_time="T15:31:00+08:00",
                           ex_reference=10)
    same_early, _, _ = run(tmp_path / "early-same-ref", unexplained_ex=True, explicit_ex_time="T08:30:00+08:00",
                            ex_reference=10)
    assert economics(same_early, d2) == economics(normal, d2)
    common_late, _, _ = run(tmp_path / "common-late-ref", selection="common",
                             unexplained_ex=True, explicit_ex_time="T15:31:00+08:00", ex_reference=10)
    common_early, _, _ = run(tmp_path / "common-early-ref", selection="common",
                              unexplained_ex=True, explicit_ex_time="T08:30:00+08:00", ex_reference=10)
    assert any(f["symbol"] == affected for f in economics(common_early, d2))
    assert not any(f["symbol"] == affected for f in economics(common_late, d2))
    assert all(f["symbol"] != affected for f in economics(same_late, d2))
    for result in (late, other_late, band_a, band_b, same_late, common_late):
        attempt = next(row for row in result["order_attempts"] if row["date"] == d2)
        assert {"symbol": affected, "reason": "opening_price_reference_after_cutoff"} in [
            {key: item[key] for key in ("symbol", "reason")} for item in attempt["unfilled"]]
        assert not attempt["batch_complete"]

    before, days, affected = run(tmp_path / "late-event-a", late_dividend_time="T15:31:00+08:00")
    after, _, _ = run(tmp_path / "late-event-b", late_dividend_time="T16:00:00+08:00")
    intraday, _, _ = run(tmp_path / "intraday-event", late_dividend_time="T10:00:00+08:00")
    midnight, _, _ = run(tmp_path / "end-of-day-event", late_dividend_time="T23:59:30+08:00")
    d3 = days[3]
    assert economics(intraday, d3) == economics(before, d3)
    assert intraday["equity_curve"][3]["decision_valuation"]["nav"] is None
    assert before["equity_curve"][3]["decision_valuation"]["nav"] is not None
    assert [f for f in before["fills"] if f["date"] == d3] == [f for f in after["fills"] if f["date"] == d3]
    assert before["equity_curve"][3]["cash"] == after["equity_curve"][3]["cash"]
    assert before["equity_curve"][3]["decision_valuation"] == after["equity_curve"][3]["decision_valuation"]
    assert before["equity_curve"][3]["nav"] is None and after["equity_curve"][3]["nav"] is None
    assert before["equity_curve"][3]["holdings"][affected]["market_value"] is None
    assert economics(before, d3) == economics(midnight, d3)
    assert before["equity_curve"][3]["decision_valuation"] == midnight["equity_curve"][3]["decision_valuation"]
    assert midnight["equity_curve"][3]["nav"] is None


def test_late_close_mark_does_not_leak_into_daily_decision_equity(tmp_path):
    from prajnatrade.stock_personal_history import replay_personal_stock_history

    def run(folder, close):
        build, days, symbols = _mixed_build(folder, risk_quote_time="T15:31:00+08:00", risk_close=close)
        normal, held_halt, held_risk = symbols
        decisions = []

        def strategy(history, state):
            decisions.append((state["signal_date"], state["equity"], state["prior_close_weights"]))
            if state["signal_date"] == days[0]:
                return {normal: .2, held_halt: .2, held_risk: .2, "CASH": .4}
            if state["signal_date"] == days[2]:
                assert state["equity"] is None and state["prior_close_weights"] is None
                return {"weights": {normal: .4, "CASH": .6}, "fixed_amounts": {normal: 5000}}
            return None

        result = replay_personal_stock_history(folder / "data", build, strategy,
            symbols=symbols, start=days[0], end=days[-1])
        return result, days, decisions

    before, days, states_before = run(tmp_path / "before", "10")
    after, _, states_after = run(tmp_path / "after", "10.10")
    assert states_before[2] == states_after[2] == (days[2], None, None)
    assert before["equity_curve"][2]["nav"] != after["equity_curve"][2]["nav"]
    assert [f for f in before["fills"] if f["date"] == days[3]] == [f for f in after["fills"] if f["date"] == days[3]]


def test_mixed_weight_and_independent_amount_does_not_report_complete_when_nav_unknown(tmp_path):
    from prajnatrade.stock_personal_history import replay_personal_stock_history

    build, days, symbols = _mixed_build(tmp_path, restrictions=False, missing_held=True)
    normal, missing, other = symbols

    def strategy(history, state):
        if state["signal_date"] == days[0]:
            return {normal: .2, missing: .2, other: .2, "CASH": .4}
        if state["signal_date"] == days[2]:
            assert state["equity"] is None
            return {"weights": {normal: .4, "CASH": .6}, "fixed_amounts": {other: 5000}}
        return None

    result = replay_personal_stock_history(tmp_path / "data", build, strategy,
        symbols=symbols, start=days[0], end=days[-1])
    signal = next(s for s in result["signals"] if s["date"] == days[2])
    attempt = next(a for a in result["order_attempts"] if a["date"] == days[3])
    assert normal in signal["weight_blocked_symbols"]
    assert any(row["symbol"] == normal and row["reason"] == "weight_basis_unknown" for row in attempt["unfilled"])
    assert not attempt["batch_complete"] and not attempt["basket_complete"]
    assert not any(anchor["signal_date"] == days[2] for anchor in result["rebalance_anchors"])
    assert {f["symbol"] for f in result["fills"] if f["date"] == days[3]} == {other}
