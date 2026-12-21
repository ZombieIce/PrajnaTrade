"""Only the bundled synthetic content may use the separate fixture evidence purpose."""

import json
from datetime import datetime
from hashlib import sha256

import pytest

from prajna_core.adapters.baostock_daily import normalize_sdk
from prajna_core.data.etf_handoff import publish_personal_fixture, read_field_handoff_headers
from prajna_core.data.etf_personal_fixture import (
    FIXTURE_EVIDENCE_PURPOSE,
    FIXTURE_NAME,
    FIXTURE_SYMBOLS,
    fixture_capture,
    is_fixture_plan,
)
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_bundled_thirteen_uses_only_its_own_offline_evidence(tmp_path, monkeypatch):
    from prajna_core.data import acquisition

    def network(*_args, **_kwargs):
        pytest.fail("a bundled fixture requested the live provider")

    monkeypatch.setattr(acquisition, "collect_sdk", network)
    roots = resolve_workspace(tmp_path)
    checks = []

    def checkpoint():
        checks.append(True)

    published = publish_personal_fixture(roots, before_read=checkpoint)
    assert published["status"] == "recorded"
    assert published["requests"] == 0 and published["data_kind"] == "synthetic"
    assert published["formal_validation_eligible"] is False and published["shadow_eligible"] is False
    assert published["plan"]["etf_symbols"] == list(FIXTURE_SYMBOLS)
    version = published["etf_handoff_version"]
    stored, headers, receipts = read_field_handoff_headers(
        roots, version, checkpoint, purpose=FIXTURE_EVIDENCE_PURPOSE,
    )
    assert stored["plan"] == published["plan"] and len(checks) > 1
    header, = headers.values()
    binding = header["acquisition"]
    assert is_fixture_plan(binding["plan"])
    assert not is_fixture_plan({**binding["plan"], "data_kind": "real"})
    assert not is_fixture_plan({**binding["plan"], "source": "baostock-public-daily"})
    receipt, = receipts.values()
    assert receipt["field_evidence"]["rule"] == FIXTURE_NAME
    permitted = [cell for cell in receipt["field_evidence"]["cells"] if cell["historical"]["grade"] == "L1"]
    assert len(permitted) == len(FIXTURE_SYMBOLS) * 25 * 3
    assert {cell["symbol"] for cell in permitted} == set(FIXTURE_SYMBOLS)
    assert {cell["field"] for cell in permitted} == {"etf_open", "etf_close", "suspended"}
    # The prior fixed-three / real published research reader cannot select this proof.
    with pytest.raises(ValueError, match="native ETF review authority"):
        read_field_handoff_headers(roots, version, checkpoint)

    changed = json.loads(fixture_capture())
    changed["directory"]["sh.510300"]["rows"][0][1] = "not the bundled fixture"
    modified = json.dumps(changed).encode()
    changed_plan = {**binding["plan"], "fixture_sha256": sha256(modified).hexdigest()}
    for plan in (binding["plan"], changed_plan):
        with pytest.raises(ValueError, match="fixed-basket synthetic capture"):
            normalize_sdk(plan, modified, datetime.now().astimezone().isoformat())
