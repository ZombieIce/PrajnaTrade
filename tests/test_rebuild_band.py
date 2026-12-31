"""Synthetic three-fund hand ledger from the original strict band regression."""
from decimal import Decimal

from prajna import engine


def test_exact_band_after_buy_sell_and_two_quiet_closes():
    funds = ("511260.XSHG", "513300.XSHG", "518880.XSHG")
    weights = dict.fromkeys(funds, "0.25")
    book = engine.initial(cash="3600.810054", fee_rate="0.0001", slippage_bps=2,
                          precision="exact", lot=100)
    book = engine.step(book, "2025-01-06", "close", dict.fromkeys(funds, "1"), weights)
    book = engine.step(book, "2025-01-07", "open", dict.fromkeys(funds, "0.9"))
    assert book["positions"] == dict.fromkeys(funds, 1000)
    assert sorted((f["symbol"], f["quantity"]) for f in book["fills"]) == [(s, 1000) for s in funds]
    assert Decimal(book["cash"]) == Decimal("900")

    rally = dict(zip(funds, ("1.8", "0.9", "0.9"), strict=True))
    assert engine.crossed(book, rally, weights, "0.10") == [funds[0]]
    book = engine.step(book, "2025-01-07", "close", rally, weights)
    # Opening equity is 3870, not the previous close's 4500.
    book = engine.step(book, "2025-01-08", "open", dict.fromkeys(funds, "0.99"))
    assert sorted((f["symbol"], f["quantity"]) for f in book["fills"]) == [(s, -100) for s in funds]
    edge = dict(zip(funds, ("1.86186140924", "0.79794060396", "1.3299010066"), strict=True))
    for day, following in (("2025-01-08", "2025-01-09"), ("2025-01-09", "2025-01-10")):
        # Exact weights 35%, 15%, 25%, 25% cash. Neither endpoint crosses.
        assert engine.crossed(book, edge, weights, "0.10") == []
        book = engine.step(book, day, "close", edge, None)
        assert Decimal(book["cash"]) == Decimal("1196.91090594")
        assert Decimal(book["nav"]) == Decimal("4787.64362376")
        book = engine.step(book, following, "open", edge)
        assert not book["fills"]
        assert book["positions"] == dict.fromkeys(funds, 900)

    # Transfer 1e-13 per unit from C to A without changing total equity.
    tiny = dict(zip(funds, ("1.8618614092401", "0.79794060396", "1.3299010065999"), strict=True))
    assert engine.crossed(book, tiny, weights, "0.10") == [funds[0]]
