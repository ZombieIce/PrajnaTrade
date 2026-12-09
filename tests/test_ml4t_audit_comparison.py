from scripts.ml4t_audit.compare import compare


def test_comparison_keeps_tolerance_classes_and_missing_distinct():
    fields = {
        "cash": "currency",
        "return": "ratio",
        "quantity": "exact",
        "receivables": "currency",
        "nav": "currency",
    }
    expected = {"cash": 10, "return": 0.1, "quantity": 100, "receivables": 0, "nav": None}
    actual = {"cash": 10.01, "return": 0.1000011, "quantity": 100.000001, "nav": 100}

    assert compare(expected, actual, fields) == [
        {"field": "return", "class": "ratio", "prajna": 0.1, "ml4t": 0.1000011},
        {"field": "quantity", "class": "exact", "prajna": 100, "ml4t": 100.000001},
        {"field": "receivables", "class": "currency", "prajna": 0, "ml4t": {"unavailable": True}},
        {"field": "nav", "class": "currency", "prajna": None, "ml4t": 100},
    ]
