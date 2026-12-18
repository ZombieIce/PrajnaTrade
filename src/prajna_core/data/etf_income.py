"""Reviewed on-exchange cash distributions; holdings and cash use the native dividend ledger."""

from fractions import Fraction

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import digest
from prajna_core.data.etf_income_terms import NOTICES

# The full venue inventories and PDF term reconciliation are documented in section 4
# of the bundled research. Never extend this closed historical interval by inference.
_CENSUS = {"511260": 213, "513300": 699, "515080": 245, "518880": 209, "159612": 525}
_CENSUS_RANGE = ("2022-05-20", "2026-11-20")
_SOURCE = "https://www.sse.com.cn/disclosure/fund/announcement/"


def reviewed_income(symbols, days):
    """Only reviewed facts that can affect the authorized window; not a live event feed."""
    notices = []
    for symbol, known, record, ex, paid, per_unit, path in NOTICES:
        if symbol not in symbols or ex > days[-1] or paid < days[0] or known >= days[-1]:
            continue
        source = _SOURCE + path
        notices.append({
            "symbol": symbol, "date": known, "record_date": record, "ex_date": ex, "pay_date": paid,
            "stage": "implementation", "security_class": "ETF", "currency": "CNY",
            "amount": per_unit, "amount_unit": "per_share", "event_id": symbol + ":" + ex,
            "implementation_reference": source, "source": source, "source_role": legacy_v1.ISSUER_ANNOUNCEMENT,
            # Date-only venue notices do not prove availability during the publication day.
            "available_at": known + "T23:59:59.999999+08:00", "availability_evidence": "venue_publication_day_end",
        })
    missing = sorted(s for s in symbols if s not in _CENSUS or days[0] < _CENSUS_RANGE[0] or days[-1] > _CENSUS_RANGE[1])
    missing_sessions = sorted({(n["symbol"], n[k]) for n in notices for k in ("record_date", "ex_date", "pay_date")
                               if days[0] <= n[k] <= days[-1] and n[k] not in days})
    census = {"source": "docs/research/real-etf-data-sources.md#4-corporate-actions",
              "from": _CENSUS_RANGE[0], "through": _CENSUS_RANGE[1],
              "inventory_reviewed_on": "2026-11-21", "availability": "public_notice_day_not_system_receipt",
              "enumerated_notices": {s: _CENSUS[s] for s in sorted(symbols) if s in _CENSUS}}
    result = {"notices": notices, "coverage": census, "uncovered_symbols": missing,
              "missing_event_sessions": [{"symbol": s, "session": d} for s, d in missing_sessions],
              "complete": not (missing or missing_sessions),
              "pay_basis": "exchange_investor_date_close", "amount_basis": "gross_cny_per_old_unit"}
    return {**result, "evidence_id": digest(result)}


PRICE_RETURN_BASIS = "unadjusted_price_only"
GROSS_RETURN_BASIS = "gross_cash_distribution_total_return"


def income_return_basis(evidence):
    return GROSS_RETURN_BASIS if evidence is not None and evidence["complete"] else PRICE_RETURN_BASIS


class DividendLedger:
    """Private per-variant account. Opening valuation and settled cash are intentionally separate."""

    def __init__(self, evidence, first_day):
        self.notices = evidence["notices"]
        self.first_day = first_day
        self.record_days = {n["record_date"] for n in self.notices}
        self.positions = {}
        self.booked = []
        self.state = {}
        self.paid_before_close = self.paid_through_close = Fraction(0)

    def _settle(self, day, opening=False):
        cutoff = day + ("T09:30:00+08:00" if opening else "T15:31:00+08:00")
        facts = legacy_v1.for_decision(self.notices, cutoff)
        return legacy_v1.settle_stock_dividends(
            day, facts, self.booked, self.positions, [], opening_date=self.first_day,
            opening_assumes_no_entitlements=True, security_classes=("ETF",),
        )

    @staticmethod
    def _amounts(rows):
        totals = {}
        for row in rows:
            symbol = row["symbol"]
            totals[symbol] = (totals.get(symbol, Fraction(0))
                              + Fraction(str(row["quantity"])) * Fraction(str(row["cash_per_share"])))
        return totals

    def opening_claims(self, day):
        # Project today's book, without committing any movement or changing purchasing power.
        # Rows first paid by today's close are still attributed to their ETF at this opening.
        _, book = self._settle(day, opening=True)
        return self._amounts([*book["receivables"], *book["payments"]])

    def close(self, day, shares):
        if day in self.record_days:
            self.positions[day] = dict(shares)
        payment, book = self._settle(day)
        self.booked = book["booked"]
        due = self._amounts(book["receivables"])
        self.paid_before_close = self.paid_through_close
        self.paid_through_close = sum(self._amounts([r for r in self.booked if r["status"] == "paid"]).values(),
                                      Fraction(0))
        self.state = {"receivable": float(sum(due.values())), "receivable_by_symbol": {s: float(v) for s, v in due.items()},
                      "entitled": book["entitled_total"], "paid": book["cash_total"],
                      "events": {k: book[k] for k in ("record_entitlements", "entitlements", "payments", "evidence_gaps")
                                 if book[k]}}
        return payment, self.state
