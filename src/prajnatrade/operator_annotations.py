"""Display-safe annotations of committed evidence for the frozen release pool."""

from prajnatrade.operator_portfolio import frozen_symbols


def committed_annotations(days: list[dict], execution: dict) -> dict[str, str]:
    """Keep unknown evidence distinct from a positive no-halt/no-anomaly record."""
    known_anomalies = {
        "corporate_action_terms_unavailable", "signal_window_incomplete",
        "SIGNAL_PAUSED_UNTRUSTED_OBSERVATION", "cash_deficit",
    }
    symbols = frozen_symbols(execution, days)
    annotations = {}
    for day in days:
        frozen = day.get("frozen") or {}
        bars = (frozen.get("session") or {}).get("raw_bars")
        messages = []
        if isinstance(bars, dict):
            for symbol in symbols:
                row = bars.get(symbol)
                if isinstance(row, dict) and row.get("trading_status") in ("partial_halt", "suspended"):
                    messages.append(f"{symbol}: {row['trading_status']}")
            complete = bool(symbols) and all(
                isinstance(bars.get(symbol), dict)
                and bars[symbol].get("trading_status") in ("trading", "partial_halt", "suspended")
                for symbol in symbols
            )
            if not complete:
                messages.append("halt status evidence incomplete")
            elif not messages:
                messages.append("no halts recorded in frozen bars")
        else:
            messages.append("halt status evidence unavailable")
        result = day.get("result") or {}
        anomalies = result.get("anomalies")
        if isinstance(anomalies, list):
            codes = set()
            for item in anomalies:
                code = item.get("code") if isinstance(item, dict) else None
                codes.add(code if isinstance(code, str) and code in known_anomalies else "other recorded anomaly")
            messages.extend(sorted(codes))
            if not codes and result.get("status") == "committed":
                messages.append("no recorded anomalies")
        else:
            messages.append("anomaly evidence unavailable")
        if result.get("status") == "committed_with_anomalies":
            messages.append("committed_with_anomalies")
        elif result.get("status") != "committed":
            messages.append("commit status unavailable")
        annotations[day["date"]] = f"{day['date']}: " + "; ".join(messages)
    return annotations
