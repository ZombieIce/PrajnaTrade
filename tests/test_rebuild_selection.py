from copy import deepcopy

import pytest

from prajna.selection import narrow

DAYS = ["2025-03-27", "2025-03-28", "2025-03-31", "2025-04-01", "2025-04-02"]
GRANT = dict(calendar=DAYS, period=2, symbols=["A", "B", "C"], modes=["discovery"],
             fields=["open_e4", "close_e4"], version=7, origin="synthetic")


def test_only_required_warmup_and_no_mutation():
    original = deepcopy(GRANT)
    assert narrow(GRANT) == original
    selected = narrow(GRANT, start=DAYS[3], end=DAYS[3], period=1, symbols=["C", "A"])
    assert selected == original | dict(calendar=DAYS[2:4], symbols=["A", "C"], period=1)
    selected["fields"].clear()
    assert GRANT == original


def test_shorter_period_never_promotes_warmup_to_a_decision():
    assert narrow(GRANT, period=1)["calendar"] == DAYS[1:]
    assert narrow(GRANT, start=DAYS[-1])["calendar"] == DAYS[2:]
    assert narrow(GRANT, end=DAYS[2])["calendar"] == DAYS[:3]


@pytest.mark.parametrize("request_args", [
    dict(start=DAYS[1], period=1), dict(start="2025-03-30"), dict(end="2025-04-03"),
    dict(start=DAYS[-1], end=DAYS[2]), dict(symbols=[]), dict(symbols=["A", "A"]),
    dict(symbols=["D"]), dict(symbols="A"), dict(period=0), dict(period=-1),
    dict(period=3), dict(period=True), dict(period=1.0),
])
def test_invalid_subset_rejected(request_args):
    with pytest.raises(ValueError):
        narrow(GRANT, **request_args)


def test_validation_only_is_not_development():
    with pytest.raises(PermissionError):
        narrow(GRANT | {"modes": ["validation"]})
