"""Single shared offline acceptance of a named raw study and its covered income variant."""
import json
import subprocess
from decimal import Decimal
from hashlib import sha256

import pytest
from test_rebuild_etf_income_window import DAYS, ETF, POOL, intake


@pytest.mark.isolation
def test_named_income_preview_narrow_parameters_and_raw_isolation(tmp_path, installed_cli_environment):
    command, env = installed_cli_environment
    workspace = tmp_path / "studies"
    workspace.mkdir()
    intake(workspace, pricing="income_trial", bands=False)
    package = workspace / "PrajnaStrategies" / "distribution"
    manifest = package / "manifest.yaml"
    definition = json.loads(manifest.read_text())
    definition["parameter_schema"]["properties"]["share"] = dict(type="number", minimum=0, maximum=1, default=1.)
    manifest.write_text(json.dumps(definition))
    (package / "decision.py").write_text("""from prajna.contracts import TargetAllocationIntent
def decide(context, state, params):
    share = params['share']
    return TargetAllocationIntent(weights={'510300': share, 'CASH': 1-share}), None
""")
    inbox = workspace / ".prajna" / "intake"
    control = inbox / "cash.json"
    plan = json.loads(control.read_text())
    notices = []
    for fact in plan["terms"]["facts"]:
        notice = inbox / (fact["stage"] + ".json")
        notice.write_text(json.dumps(fact))
        notices.append(dict(path=notice.name, sha256=sha256(notice.read_bytes()).hexdigest()))
    plan["terms"] = dict(reviews=[dict(symbol=s, days=DAYS, evidence="c"*64,
                                       notices=notices if s == ETF else []) for s in POOL])
    control.write_text(json.dumps(plan))
    raw = inbox / "raw.json"
    raw.touch(mode=0o600)
    study = plan["admission"]["study"]
    raw.write_text(json.dumps(dict(plan, name="raw", admission=dict(plan["admission"], study=dict(study, pricing="raw")))))
    root = tmp_path / "account"

    def invoke(operation, name, *args):
        reply = subprocess.run([command, "--root", root, operation, name, "--etf-workspace", workspace, *args],
                               env=env, text=True, capture_output=True, timeout=60)
        assert reply.returncode == 0, reply.stderr
        return reply.stdout

    selected = ("--start", DAYS[2], "--end", DAYS[5], "--parameters", '{"share":0.5}')

    def stored_data():
        return {str(f.relative_to(workspace)): sha256(f.read_bytes()).hexdigest()
                for f in workspace.rglob("*") if f.is_file()}

    before = stored_data()
    refused = subprocess.run([command, "--root", root, "preview", "cash", "--etf-workspace", workspace, *selected],
                             env=env, text=True, capture_output=True, timeout=60)
    assert refused.returncode == 2 and stored_data() == before
    assert not root.exists() and not any((tmp_path / "data").iterdir())

    # The trusted offline intake is explicit and performed once. Preview is
    # intentionally not a maintenance operation.
    prepared = subprocess.run(
        [command.with_name("python"), "-IB", "-c",
         "import sys; from pathlib import Path; from prajna.data.maintenance import prepare; "
         "prepare(Path(sys.argv[1]), 'cash', etf=True)", workspace],
        env=env, text=True, capture_output=True, timeout=60)
    assert prepared.returncode == 0, prepared.stderr
    before = stored_data()
    preview = json.loads(invoke("preview", "cash", *selected))
    assert stored_data() == before
    assert preview["scope"] == "development" and preview["data_kind"] == "synthetic"
    cash = json.loads((workspace / ".prajna/price-windows/cash.json").read_text())
    assert preview["name"] == "cash" and preview["pricing"] == "income_trial"
    assert preview["version"] == cash["snapshot"] and preview["symbols"] == POOL
    assert preview["coverage"] == dict.fromkeys(POOL, "reviewed")
    assert preview["price_limits_simulated"] is False and preview["warmup"] == DAYS[1:2]
    assert preview["development"] == DAYS[2:6] and preview["parameters"]["share"] == 0.5
    assert not root.exists() and not any((tmp_path / "data").iterdir())

    original = invoke("run", "raw")
    result = invoke("run", "cash", *selected)
    report, baseline = json.loads(result), json.loads(original)
    assert report["complete"] and baseline["complete"]
    assert report["version"] == baseline["version"] == cash["snapshot"]
    assert report["pricing"] == "income_trial" and report["price_limits_simulated"] is False
    assert baseline["pricing"] == "raw" and "price_limits_simulated" not in baseline
    assert [r["day"] for r in report["rows"][1::2]] == DAYS[2:6]
    assert [r["day"] for r in baseline["rows"][1::2]] == DAYS[1:]
    assert Decimal(report["rows"][1]["target"][ETF]) == Decimal("0.5")
    assert Decimal(baseline["rows"][1]["target"][ETF]) == 1
    assert any(Decimal(r["state"]["paid"]) > 0 for r in report["rows"])
    assert all(not Decimal(r["state"].get("paid", 0)) for r in baseline["rows"])
    for file in (workspace / "PrajnaData").rglob("*.parquet"):
        file.rename(file.with_suffix(".offline"))
    assert invoke("show", "raw") == original
    assert invoke("show", "cash", *selected) == result
