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


def test_member_coverage_requires_exact_fixture_and_all_decision_fields(tmp_path):
    from prajna_core.data.etf_personal_fixture import fixture_member_coverage

    roots = resolve_workspace(tmp_path)
    published = publish_personal_fixture(roots, before_read=lambda: None)
    stored, headers, receipts = read_field_handoff_headers(
        roots, published["etf_handoff_version"], lambda: None, purpose=FIXTURE_EVIDENCE_PURPOSE,
    )
    assert fixture_member_coverage(stored, headers, receipts) == "complete"
    key, = headers
    receipt = receipts[key]
    for changed in ({"gaps": ["gap"]}, {"data_kind": "real"}, {"calendar_sha256": "0" * 64},
                    {"quarantined": [1]}, {"plan": {**stored["plan"], "versions": ["0" * 64]}}):
        with pytest.raises(ValueError):
            fixture_member_coverage({**stored, **changed}, headers, receipts)
    with pytest.raises(ValueError):
        fixture_member_coverage(stored, headers, {key: {**receipt, "version_id": "0" * 64}})
    evidence = receipt["field_evidence"]
    cells = [cell for cell in evidence["cells"] if cell["field"] != "etf_close"]
    with pytest.raises(ValueError, match="field coverage"):
        fixture_member_coverage(stored, headers, {key: {**receipt, "field_evidence": {**evidence, "cells": cells}}})
    for changed in ({"rule": "different"}, {"capture_sha256": "0" * 64}):
        with pytest.raises(ValueError, match="coverage source"):
            fixture_member_coverage(stored, headers, {key: {**receipt, "field_evidence": {**evidence, **changed}}})
    cells = list(evidence["cells"])
    index = next(i for i, cell in enumerate(cells) if cell["field"] == "etf_open")
    for changed in ({"historical": {"grade": "L3"}}, {"presence": "missing_field"}):
        cells[index] = {**evidence["cells"][index], **changed}
        with pytest.raises(ValueError, match="field coverage"):
            fixture_member_coverage(stored, headers, {key: {**receipt, "field_evidence": {**evidence, "cells": cells}}})
