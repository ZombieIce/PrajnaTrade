import json
import subprocess
import sys

import pytest
from test_rebuild_worker import installed as installed

from prajna.factor import momentum, rank_returns, select
from prajna.worker import decide


def test_reversal_negates_returns_and_keeps_symbol_ties():
    closes = {"B": [100, 97], "A": [100, 97], "C": [100, 105]}
    original = momentum(closes, 1)
    reverse = rank_returns(closes, 1, strategy="reversal")
    assert reverse == {s: -value for s, value in original.items()}
    assert list(reverse) == ["A", "B", "C"]
    assert select(original) == "C"
    assert select(reverse) == "A"


@pytest.mark.parametrize("strategy", ["", "other", None, 0])
def test_only_known_strategies(strategy):
    with pytest.raises(ValueError, match="strategy"):
        decide({"A": [1, 2]}, 1, strategy)
    with pytest.raises(ValueError, match="strategy"):
        rank_returns({"A": [1, 2]}, 1, strategy=strategy)


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox")
def test_installed_reversal(installed, tmp_path):
    script = """
from prajna.worker import decide
import json
print(json.dumps(decide({"A": [100, 103], "B": [100, 105]}, 1, "reversal")))
"""
    result = subprocess.run([installed, "-I", "-B", "-c", script], cwd=tmp_path, env={},
                            check=True, capture_output=True, text=True, timeout=10)
    scores, target = json.loads(result.stdout)
    assert scores == pytest.approx({"A": -.03, "B": -.05})
    assert target == "A"
