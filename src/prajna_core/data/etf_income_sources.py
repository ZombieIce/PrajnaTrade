"""Fixed invented dividend originals for a verified named ETF fixture.

The price archive does not confer distribution-source rights. No real source
or network transport is configured by this module.
"""

from hashlib import sha256

from prajna_core.contracts.schema import canonical_json, digest, session
from prajna_core.data.etf_personal_fixture import FIXTURE_END, FIXTURE_NAME, FIXTURE_START

# Independent, explicit distribution cases; a new price instrument is not
# automatically a zero-distribution case. These are invented values.
_AMOUNTS = {
    "510300": "0", "510360": "0", "510500": "0", "511260": "0.20", "512010": "0",
    "512100": "0", "512480": "0", "512660": "0", "512690": "0", "512880": "0",
    "513300": "0", "515080": "0.15", "518880": "0",
}
_RECORD, _EX, _PAY = "2024-02-29", "2024-03-01", "2024-03-04"
_COLLECTED = "2024-03-18"
_COMPANION = "personal-etf-thirteen-income-v1"


def fixture_income_revision(recipe):
    """Immutable companion recipe identity; no original or market read."""
    if recipe != FIXTURE_NAME:
        raise ValueError("no_synthetic_dividend_companion")
    return digest({"schema": _COMPANION, "fixture": recipe, "amounts": _AMOUNTS,
                   "window": [FIXTURE_START, FIXTURE_END], "dates": [_RECORD, _EX, _PAY],
                   "observed_on": _COLLECTED})


def collect_fixture_income(symbol, first, last, *, kind, recipe):
    """Generate only the explicit invented cases; no account or HTTP access."""
    if kind != "synthetic" or recipe != FIXTURE_NAME or symbol not in _AMOUNTS:
        raise ValueError("no_licensed_local_dividend_source")
    first, last = session(first, "income start"), session(last, "income end")
    if not FIXTURE_START <= first <= last <= FIXTURE_END:
        raise ValueError("income_source_window_mismatch")
    return _fixture_originals(symbol)


def _fixture_originals(symbol):
    amount = _AMOUNTS[symbol]
    documents = {}

    def document(role, published, fields):
        row = {**fields, "symbol": symbol, "published_on": published,
               "source": f"https://www.sse.com.cn/synthetic/{_COMPANION}/{symbol}/{role}.json"}
        raw = canonical_json({"synthetic_fixture": FIXTURE_NAME, "role": role, **row}).encode("ascii")
        key = sha256(raw).hexdigest()
        documents[key] = raw
        return {**row, "document_sha256": key}

    history_rows, announcements = "", []
    changes = [{"d": FIXTURE_START, "f": "1", "s": "1", "u": "0"}]
    if amount != "0":
        announcements.append(document("implementation", "2024-02-28", {
            "record_date": _RECORD, "ex_date": _EX, "pay_date": _PAY, "amount_per_unit": amount,
        }))
        history_rows = f"<tr><td>{_RECORD}</td><td>{_PAY}</td><td>{amount}</td></tr>"
        changes.append({"d": _EX, "f": "1", "s": "1", "u": amount})
    info = {"synthetic_fixture": FIXTURE_NAME, "listed_on": FIXTURE_START, "share_class": "listed_etf",
            "currency": "CNY", "exchange": "SSE", "announcements": announcements}
    fields = {"start": FIXTURE_START, "end": FIXTURE_END, "amount_per_unit": amount}
    if amount == "0":
        info["report_zero_identity"] = document("listed-class", FIXTURE_START, {
            key: info[key] for key in ("listed_on", "share_class", "exchange")
        })
        fields.update(share_class="listed_etf", statement="no_cash_distribution", report_kind="interim")
    info["reports"] = [document("period-total", _COLLECTED, fields)]
    history = (f"<h3>合成ETF({symbol})历史分红</h3><table><tr><td>权益登记日</td>"
               f"<td>红利发放日</td><td>每份分红(元)</td></tr>{history_rows}"
               f"<tr><td></td><td></td><td>合计:{amount}</td></tr></table>").encode()
    hfq = ("var sh" + symbol + "hfq=" + canonical_json({"total": len(changes), "data": changes})).encode("ascii")
    return {"kind": "synthetic", "symbol": symbol, "from": FIXTURE_START, "through": FIXTURE_END,
            "collected_on": _COLLECTED, "permission": "synthetic_only", "capture_rights": "synthetic_only",
            "info": info, "capture": {"history": history, "hfq": hfq}, "documents": documents}
