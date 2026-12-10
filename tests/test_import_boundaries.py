from pathlib import Path

import pytest
from import_boundaries import find_import_violations


def test_repository_packages_respect_the_import_boundary():
    src = Path(__file__).resolve().parents[1] / "src"
    assert (src / "prajna_core" / "adapters" / "legacy_v1.py").is_file()
    violations = find_import_violations(src)
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize(
    "statement",
    [
        "import prajnatrade.cli as cli",
        "from prajnatrade.cli import main",
        "from ...prajnatrade.cli import main",
        "from ... import prajnatrade as v1",
        "from src import prajnatrade as v1",
        "import src.prajnatrade.cli as cli",
    ],
)
def test_core_cannot_import_v1_outside_the_adapter(tmp_path, statement):
    source = tmp_path / "prajna_core" / "data" / "reader.py"
    source.parent.mkdir(parents=True)
    source.write_text(statement + "\n", encoding="utf-8")

    assert find_import_violations(tmp_path) == [
        "prajna_core/data/reader.py:1: prajna_core cannot import prajnatrade "
        "outside adapters/legacy_v1.py"
    ]


@pytest.mark.parametrize(
    "statement",
    ["import prajna_core.adapters", "from ..prajna_core import adapters", "from .. import prajna_core"],
)
def test_v1_cannot_import_core(tmp_path, statement):
    source = tmp_path / "prajnatrade" / "__init__.py"
    source.parent.mkdir()
    source.write_text(statement + "\n", encoding="utf-8")

    assert find_import_violations(tmp_path) == [
        "prajnatrade/__init__.py:1: prajnatrade cannot import prajna_core"
    ]


@pytest.mark.parametrize(
    "statement",
    [
        "import prajna_core.data",
        "from prajna_core import data",
        "from .. import data",
        "from src.prajnatrade import shadow",
        "import ml4t.backtest",
        "from ml4t import backtest",
    ],
)
def test_contracts_are_a_leaf(tmp_path, statement):
    source = tmp_path / "prajna_core" / "contracts" / "schema.py"
    source.parent.mkdir(parents=True)
    source.write_text(statement + "\n", encoding="utf-8")

    assert find_import_violations(tmp_path) == [
        "prajna_core/contracts/schema.py:1: contracts may not import outside their package "
        "from prajna_core, prajnatrade, or ml4t"
    ]


@pytest.mark.parametrize(
    ("bridge_import", "has_cycle"),
    [
        ("from prajna_core import data", True),
        ("from prajnatrade import cli", False),
    ],
    ids=["cyclic-reexport", "acyclic-v1-bridge"],
)
def test_core_package_reexports_are_checked_for_cycles(tmp_path, bridge_import, has_cycle):
    sources = {
        "prajna_core/__init__.py": "from . import data",
        "prajna_core/data/__init__.py": "from . import reader",
        "prajna_core/data/reader.py": "from ..adapters import legacy_v1",
        "prajna_core/adapters/legacy_v1.py": bridge_import,
    }
    for name, statement in sources.items():
        source = tmp_path / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(statement + "\n", encoding="utf-8")

    violations = find_import_violations(tmp_path)
    if not has_cycle:
        assert not violations
        return
    (cycle,) = violations
    assert cycle.startswith("prajna_core import cycle: ")
    assert all(
        name in cycle
        for name in ("prajna_core.data", "prajna_core.data.reader", "prajna_core.adapters.legacy_v1")
    )
