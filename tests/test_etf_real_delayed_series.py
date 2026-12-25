"""Invented real-shaped Data adapter tests, never actual provider, account, or protected data."""
import os
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime, timedelta

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_real_delayed_series as series
from prajna_core.data.etf_delayed_daily_source import open_verified_delayed_daily_source_lease
from prajna_core.workspace.setup import owner_workspace_reference

MEMBERS = ['159980', '159981', '159985', '510360', '510880', '511010', '511260', '512100', '513300', '513500', '513520', '518880']
FIRST = '2025-03-24'


def invented_calendar():
    cursor = date.fromisoformat(FIRST)
    previous = []
    while len(previous) < 121:
        cursor -= timedelta(days=1)
        if cursor.weekday() < 5:
            previous.append(cursor.isoformat())
    return list(reversed(previous)) + [FIRST, '2025-03-25', '2025-03-26']


@pytest.fixture
def case(tmp_path, isolated_market_roots, monkeypatch):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    data = tmp_path/'PrajnaData'
    data.mkdir(mode=0o700)
    (data/'trusted_store').mkdir(mode=0o700)
    roots = resolve_workspace(tmp_path)
    owner = owner_workspace_reference(roots)
    calendar = invented_calendar()
    identity = {'scope':'named_real_pending_forward_account_v1','mode':'forward','tracking_mode':'daily_delayed',
                'data_kind':'real','validation_mode':'personal_validation','warmup_sessions':120,'account_id':'invented-real-shape-B',
                'owner':owner,'operator_uid':os.geteuid(),'runtime_identity':{'invented':True},'strategy_identity':{'invented':True},
                'validation_scoring_sessions':['2025-03-19','2025-03-20'], 'admitted_at':'2025-03-20T16:00:00+08:00',
                'release_expires_at':'2025-03-28T18:00:00+08:00','account_roles':{
                    'candidate':{'members':MEMBERS[:5]+['CASH']},'benchmark':{'members':MEMBERS[5:8]},
                    'buy_hold':{'members':MEMBERS[8:]}}}
    identity.update({key:digest(['invented',key]) for key in ('release_id','candidate_digest','validation_receipt_id',
                    'validation_report_digest','release_admission_digest','source_reference_digest')})
    approval = {'id':'invented-approval','purpose':'personal_real_forward_account_only','approved_by':'invented operator',
                'owner':owner,'operator_uid':os.geteuid(),'approved_at':'2025-03-21T12:00:00+08:00',
                'expires_at':'2025-03-27T18:00:00+08:00'}
    state = {'now':datetime.fromisoformat('2025-03-21T14:00:00+08:00'), 'raw':[], 'published_reads':[], 'active':True}
    monkeypatch.setattr(series,'_now',lambda:state['now'])
    # Explicitly detached invented account custody; native owner context is
    # separately verified by the account-side integration, never inferred.
    monkeypatch.setattr(series,'_require_live_account', lambda *args: args[-1]())
    metadata = {'provider_reference_digest':digest('invented provider'),'permission_digest':digest('invented private right'),
                'permission_expires_at':'2025-03-27T18:00:00+08:00','calendar':calendar,
                'history_reference_digest':digest('invented independent history')}

    def current():
        if not state['active']:
            raise ValueError('Invented source permission withdrawn')

    def packet(purpose, day):
        index = calendar.index(day)
        receipt_day = calendar[index+1]
        raw_version = digest(['invented raw',purpose,day])
        body = {'session':day,'source_version':raw_version,'price_basis':'unadjusted',
                'received_at':receipt_day+'T08:30:00+08:00','read_at':receipt_day+'T08:31:00+08:00',
                'rows':{symbol:{'symbol':symbol,'open':'10','close':'11' if day==FIRST and symbol==MEMBERS[0] else '10',
                                'previous_close':'10','status':'normal','opening_status':'normal','share_events':[]}
                        for symbol in MEMBERS}}
        proofs = {key:digest(['invented proof',key,purpose,day,digest(body)]) for key in ('receipt_digest','readback_digest','provenance_digest')}
        return body, proofs

    def read_raw(purpose, day, members):
        current()
        assert members == MEMBERS and day < state['now'].date().isoformat()
        state['raw'].append((purpose,day))
        return packet(purpose,day)

    def verify_entry(purpose, entry):
        current()
        body, proofs = packet(purpose,entry['day'])
        assert entry['source_version']==body['source_version'] and entry['packet_digest']==digest(body)
        assert all(entry[key]==value for key,value in proofs.items())

    @contextmanager
    def entitlement(actual_roots, actual_identity, actual_approval):
        assert (actual_roots,actual_identity,actual_approval)==(roots,identity,approval)
        current()
        yield metadata,current

    @contextmanager
    def provenance(actual_roots, actual_identity, actual_approval, actual_metadata):
        assert (actual_roots,actual_identity,actual_approval,actual_metadata)==(roots,identity,approval,metadata)
        current()
        yield read_raw,verify_entry,current

    original = series.read_pinned_day

    def track(fd, ref, pin):
        body = original(fd,ref,pin)
        state['published_reads'].append(body['session'])
        return body

    monkeypatch.setattr(series,'read_pinned_day',track)
    return roots,identity,approval,state,calendar,entitlement,provenance,monkeypatch


def installed(case):
    case[-1].setattr(series,'_open_provider_entitlement',case[-3])
    case[-1].setattr(series,'_open_provider_provenance',case[-2])


def prepare(case):
    roots,identity,approval,*_ = case
    return series.prepare_real_delayed_daily_series(roots,identity,approval,account_checkpoint=lambda:None,confirm=True)


def grant(case, purpose):
    roots,identity,approval,*_ = case
    return series.authorize_real_delayed_daily_series(roots,identity,approval,purpose=purpose,data_authorization_id=purpose,
                   approved_by='invented Data operator',expires_at=approval['expires_at'],account_checkpoint=lambda:None,confirm=True)


def publish(case,purpose):
    roots,identity,approval,*_ = case
    return series.publish_real_delayed_daily(roots,identity,approval,purpose=purpose,account_checkpoint=lambda:None,confirm=True)


def lease(case,finalize=None):
    roots,identity,approval,*_ = case
    return open_verified_delayed_daily_source_lease(roots,identity,approval,account_checkpoint=lambda:None,finalize=finalize)


def test_real_default_two_gates_hold_before_any_body(case):
    with pytest.raises(ValueError,match='entitlement not installed'):
        prepare(case)
    case[-1].setattr(series,'_open_provider_entitlement',case[-3])
    with pytest.raises(ValueError,match='raw provenance not installed'):
        with lease(case):
            pass
    assert case[3]['raw']==case[3]['published_reads']==[]


def sealed_ref(packet, *, daily=False):
    claim = {key:packet[key] for key in ('published_entry_digest','packet_digest','received_at','read_at','actual_read_at',
                                                    'receipt_digest','readback_digest','provenance_digest')}
    claim.update(day=packet['previous_day'], raw_source_version=packet['source_version'] if daily else packet['raw_source_version'])
    if daily:
        claim['source_previous_entry_digest'] = packet['source_previous_entry_digest']
    return claim


def test_independent_121_publish_readback_and_stable_two_daily_successors(case):
    installed(case)
    state,calendar=case[3:5]
    source=prepare(case)
    assert source['seed_days']==calendar[:121] and source['first_decision_day']==FIRST
    history_grant=grant(case,series.HISTORY)
    daily_grant=grant(case,series.FORWARD)
    assert history_grant['id']!=daily_grant['id'] and state['raw']==[]
    state['now']=datetime.fromisoformat(FIRST+'T08:32:00+08:00')
    frozen=publish(case,series.HISTORY)
    assert state['raw']==[(series.HISTORY,d) for d in calendar[:121]]
    assert publish(case,series.HISTORY)==frozen and len(state['raw'])==121
    commits=[]
    with lease(case,finalize=lambda:(check(),commits.append(1))) as (reference,check):
        assert reference['history_source_version']==frozen['history_source_version']
        assert reference['source_version']==source['source_version'] and reference['history_count']==121
        assert state['published_reads']==[] and reference['actual_forward'] is False
        seeds=check.read_seed_history()
        assert [p['previous_day'] for p in seeds]==calendar[:121]==state['published_reads']
        assert all(p['source_version']==reference['history_source_version'] and p['source_series_id']==source['source_version'] for p in seeds)
        assert len({p['raw_source_version'] for p in seeds})==121
        check.finalize()
    assert commits==[1]
    state['now']=datetime.fromisoformat('2025-03-25T08:32:00+08:00')
    first=publish(case,series.FORWARD)
    assert first['source_previous_entry_digest'] is None and publish(case,series.FORWARD)==first
    assert len(state['raw'])==122
    with lease(case) as (next_reference,check):
        assert next_reference==reference
        daily=check.read_previous_daily()
        assert daily['source_version']==first['source_version'] and daily['source_series_id']==reference['source_version']
        assert daily['published_entry_digest']==first['published_entry_digest'] and daily['source_previous_entry_digest'] is None
    state['now']=datetime.fromisoformat('2025-03-26T08:32:00+08:00')
    second=publish(case,series.FORWARD)
    assert second['source_version']!=first['source_version'] and second['source_previous_entry_digest']==first['published_entry_digest']
    with lease(case) as (next_reference,check):
        assert next_reference==reference
        packet=check.read_previous_daily()
        assert packet['published_entry_digest']==second['published_entry_digest']
        assert packet['source_previous_entry_digest']==first['published_entry_digest']
        sealed_history = [sealed_ref(row) for row in seeds]
        sealed_daily = [sealed_ref(daily,daily=True),sealed_ref(packet,daily=True)]
        before = list(state['published_reads'])
        check.verify_committed_entries(sealed_history,sealed_daily)
        assert state['published_reads'] == before
        altered = deepcopy(sealed_history)
        altered[0]['receipt_digest'] = digest('forged native receipt')
        with pytest.raises(ValueError,match='published metadata'):
            check.verify_committed_entries(altered,sealed_daily)
        altered = deepcopy(sealed_history)
        altered[0]['day'] = (date.fromisoformat(calendar[0])-timedelta(days=1)).isoformat()
        with pytest.raises(ValueError,match='published metadata'):
            check.verify_committed_entries(altered,sealed_daily)
        altered = deepcopy(sealed_daily)
        altered[0]['published_entry_digest'] = digest('forged local first digest')
        altered[1]['source_previous_entry_digest'] = altered[0]['published_entry_digest']
        with pytest.raises(ValueError,match='published metadata'):
            check.verify_committed_entries(sealed_history,altered)
        with pytest.raises(ValueError,match='published metadata'):
            check.verify_committed_entries(sealed_history,sealed_daily[1:])
        assert state['published_reads'] == before
    assert state['published_reads']==calendar[:123] and len(state['raw'])==123
    state['active']=False
    with pytest.raises(ValueError,match='withdrawn'):
        with lease(case):
            pass
    assert len(state['published_reads'])==123


def test_first_history_cutoff_refuses_late_and_crossing_bodies_but_not_forward_reconciliation(case):
    installed(case)
    state, calendar = case[3:5]
    prepare(case)
    grant(case, series.HISTORY)
    grant(case, series.FORWARD)
    state['now'] = datetime.fromisoformat(FIRST+'T09:10:00+08:00')
    with pytest.raises(ValueError, match='first-history cutoff'):
        publish(case, series.HISTORY)
    assert state['raw'] == state['published_reads'] == []
    state['now'] = datetime.fromisoformat(FIRST+'T08:32:00+08:00')
    original_provenance = case[-2]

    @contextmanager
    def crossing_provenance(*args):
        with original_provenance(*args) as (read_raw, verify, current):
            def crossed(*raw_args):
                result = read_raw(*raw_args)
                state['now'] = datetime.fromisoformat(FIRST+'T09:10:00+08:00')
                return result
            yield crossed, verify, current

    case[-1].setattr(series, '_open_provider_provenance', crossing_provenance)
    with pytest.raises(ValueError, match='first-history cutoff'):
        publish(case, series.HISTORY)
    assert state['raw'] == [(series.HISTORY, calendar[0])] and state['published_reads'] == []
    # Only the invented test clock resets, never a production recovery path.
    state['now'] = datetime.fromisoformat(FIRST+'T08:32:00+08:00')
    case[-1].setattr(series, '_open_provider_provenance', original_provenance)
    with pytest.raises(ValueError, match='Missing or invalid'):
        with lease(case):
            pass  # No complete history release was published after the crossing.
    publish(case, series.HISTORY)
    state['now'] = datetime.fromisoformat(FIRST+'T09:10:00+08:00')
    prior_raw = list(state['raw'])
    with pytest.raises(ValueError, match='first-history cutoff'):
        publish(case, series.HISTORY)  # Existing completed history is still not a late refresh authority.
    assert state['raw'] == prior_raw
    with lease(case) as (_, check):
        with pytest.raises(ValueError, match='first-history cutoff'):
            check.read_seed_history()
    assert state['published_reads'] == []
    state['now'] = datetime.fromisoformat(FIRST+'T08:32:00+08:00')
    original_read = series.read_pinned_day

    def crossed_body(*args):
        result = original_read(*args)
        state['now'] = datetime.fromisoformat(FIRST+'T09:10:00+08:00')
        return result

    case[-1].setattr(series, 'read_pinned_day', crossed_body)
    with lease(case) as (_, check):
        with pytest.raises(ValueError, match='first-history cutoff'):
            check.read_seed_history()
    assert state['published_reads'] == [calendar[0]]
    case[-1].setattr(series, 'read_pinned_day', original_read)
    state['now'] = datetime.fromisoformat('2025-03-25T09:15:00+08:00')
    original = publish(case, series.FORWARD)
    with lease(case) as (_, check):
        daily = check.read_previous_daily()
        assert daily['published_entry_digest'] == original['published_entry_digest']
        assert daily['previous_day'] == FIRST and daily['can_lock_today'] is False
    assert state['published_reads'] == [calendar[0], FIRST]
