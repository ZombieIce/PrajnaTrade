"""Synthetic raw single-day Data receipt→B published packet, no economic worker or provider."""
from hashlib import sha256

import pytest
from test_etf_delayed_daily_drill import drill, grant, lease  # noqa: F401

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_delayed_daily_source as source
from prajna_core.data import etf_delayed_raw_daily as raw
from prajna_core.data.etf_delayed_raw_fixture import fixed_raw_capture

MEMBERS = ['159980','159981','159985','510360','510880','511010','511260','512100','513300','513500','513520','518880']


def test_fixed_raw_receipt_to_synthetic_B_packet_without_more_raw_body_or_actual_provider(drill, monkeypatch):  # noqa: F811
    roots, identity, approval, current = drill
    # A detached owner shape for the short Data-only test. The final native
    # V/admit/account+121 integration is separately verified, not mocked here.
    identity['account_roles'] = {'candidate':{'members':MEMBERS[:5]},'benchmark':{'members':MEMBERS},'buy_hold':{'members':MEMBERS}}
    result = source._prepare_named_raw_drill(roots, identity, approval, account_checkpoint=current,
                       raw_authorization_id='invented-independent-raw', approved_by='invented Data operator',
                       expires_at=approval['expires_at'], confirm=True)
    evidence = result['raw_evidence']
    first = result['first_decision_day']
    assert evidence['day']==first and result['raw_manifest_digest']==digest(evidence)
    assert result['data_kind']=='synthetic' and result['actual_forward'] is False
    assert result['new_upstream_requests']==0 and result['new_simulated_queries']==25
    assert evidence['capture_digest']==sha256(fixed_raw_capture(first,MEMBERS)).hexdigest()
    # Any subsequent raw body read would be a regression: grants, seed B
    # reads, virtual advancement and raw-derived B read use metadata custody.
    monkeypatch.setattr(raw,'_read_bytes',lambda *_:pytest.fail('unexpected repeat raw body'))
    grant(drill,source.SYNTHETIC_DELAYED_HISTORY)
    grant(drill,source.SYNTHETIC_DELAYED_FORWARD)
    with lease(drill) as (registered,check):
        assert registered['raw_evidence']==evidence and registered['raw_manifest_digest']==digest(evidence)
        seeds=check.read_seed_history()
        assert len(seeds)==7 and all('raw_evidence' not in packet for packet in seeds)
    source._advance_delayed_daily_drill_clock(roots,identity,approval,advance_id='next-day',confirm=True,account_checkpoint=current)
    with lease(drill) as (registered,check):
        packet=check.read_previous_daily()
        assert packet['raw_evidence']==evidence and packet['packet_digest']==evidence['packet_digest']
        assert packet['previous_day']==first and packet['data_kind']=='synthetic' and packet['actual_forward'] is False
        assert packet['rows'][MEMBERS[0]]['close']=='11' and packet['rows'][MEMBERS[7]]['close']=='12'
        assert packet['rows'][MEMBERS[0]]['opening_status']=='normal' and packet['rows'][MEMBERS[0]]['share_events']==[]
    raw.revoke_delayed_raw_daily(roots,day=first,symbols=MEMBERS,authorization_id='invented-independent-raw',confirm=True,
                                synthetic_capture_sha256=evidence['capture_digest'],fixed_drill=True)
    monkeypatch.setattr(source,'_read_pinned_day',lambda *_:pytest.fail('B body after upstream raw withdrawal'))
    with pytest.raises(ValueError,match='withdrawn'):
        with lease(drill):
            pass


def test_named_raw_drill_rejects_wrong_members_before_raw_authority_or_publication(drill, monkeypatch):  # noqa: F811
    roots, identity, approval, current = drill  # old explicit 13-member synthetic fixture, not raw B scope
    monkeypatch.setattr(raw, 'authorize_delayed_raw_daily', lambda *_a, **_k: pytest.fail('wrong-member raw authorization'))
    with pytest.raises(ValueError, match='exact original twelve'):
        source._prepare_named_raw_drill(roots, identity, approval, account_checkpoint=current,
            raw_authorization_id='no-approval', approved_by='invented', expires_at=approval['expires_at'], confirm=True)
    assert not (roots.data/'trusted_store'/raw._NAMESPACE).exists()
    assert not (roots.data/'trusted_store'/source._NSP).exists()
