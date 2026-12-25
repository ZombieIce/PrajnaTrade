"""Owner-private B-only synthetic registration, no real provider or Validation reads."""
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_delayed_daily_source as source
from prajna_core.data.etf_shadow_observation_store import (
    day_object_name,
    observation_namespace,
    publish_observation,
)
from prajna_core.workspace.setup import owner_workspace_reference

FIRST = '2025-03-24'
NEXT = '2025-03-25'
MEMBERS = [f'{500000+i:06d}' for i in range(13)]
HISTORY_VERSION = 'a' * 64
DAILY_VERSION = 'b' * 64


def calendar_fixture():
    current = date.fromisoformat(FIRST)
    previous = []
    while len(previous) < 121:
        current -= timedelta(days=1)
        if current.weekday() < 5:
            previous.append(current.isoformat())
    return list(reversed(previous)) + [FIRST, NEXT, '2025-03-26']


def fixture_packet(day, received_day, version, members):
    return {'session': day, 'source_version': version, 'price_basis': 'unadjusted',
            'received_at': received_day + 'T08:30:00+08:00', 'read_at': received_day + 'T08:31:00+08:00',
            'rows': {code: {'symbol': code, 'open': '2.5', 'close': '2.6', 'previous_close': '2.4',
                            'status': 'normal', 'opening_status': 'normal', 'share_events': []} for code in members}}


def register_invented_sources(roots, identity, approval, monkeypatch, *, calendar, first, next_day,
                              state=None, modify_source=None):
    """Explicit synthetic-only fixture helper for independent integrated tests."""
    if state is None:
        state = {'now': datetime.fromisoformat(first + 'T08:32:00+08:00'), 'allowed': True, 'read': []}
    monkeypatch.setattr(source, '_now', lambda: state['now'])
    binding = source._scope(roots, identity, approval, state['now'])
    members = binding['members']
    records = {}
    with observation_namespace(roots, namespace=source._NSP, write=True) as (fd, _, _):
        for purpose, version, days, received_day in (
                (source.DAILY_DELAYED_HISTORY, HISTORY_VERSION, calendar[calendar.index(first)-121:calendar.index(first)], first),
                (source.DAILY_DELAYED_FORWARD, DAILY_VERSION, [first], next_day)):
            refs = {}
            for day in days:
                body = fixture_packet(day, received_day, version, members)
                key = digest(body)
                publish_observation(fd, day_object_name(key), body)
                refs[day] = {'packet_digest': key, 'source_version': version}
            registered = {'scope': 'named_delayed_daily_source_v1', 'data_kind': 'synthetic', 'purpose': purpose,
                          'account_binding_digest': digest(binding), 'calendar': calendar, 'members': members,
                          'source_version': version, 'permission_digest': digest(['invented', purpose]),
                          'permission_expires_at': approval['expires_at'], 'day_refs': refs}
            if modify_source:
                modify_source(registered)
            grant = {'scope': 'named_delayed_daily_grant_v1', 'purpose': purpose, 'data_kind': 'synthetic',
                     'account_binding_digest': digest(binding), 'source_digest': digest(registered),
                     'id': 'synthetic-' + purpose, 'approved_by': 'invented fixture authority',
                     'approved_at': approval['approved_at'], 'expires_at': approval['expires_at']}
            source_name, grant_name, _ = source._keys(binding, purpose)
            publish_observation(fd, source_name, registered)
            publish_observation(fd, grant_name, grant)
            records[purpose] = (registered, grant)

    def entitlement(actual_roots, actual_identity, actual_approval, purpose, registered=None, grant=None):
        assert actual_roots == roots and actual_identity == identity and actual_approval == approval
        if not state['allowed']:
            raise ValueError('Invented source rights withdrawn')
        if registered is not None:
            assert (registered, grant) == records[purpose]

    def provenance(actual_roots, registered, grant, body):
        assert actual_roots == roots and (registered, grant) == records[registered['purpose']]
        assert registered['data_kind'] == 'synthetic'
        assert body['source_version'] == registered['source_version']
        assert digest(body) == registered['day_refs'][body['session']]['packet_digest']

    monkeypatch.setattr(source, '_require_provider_entitlement', entitlement)
    monkeypatch.setattr(source, '_check_daily_packet_provenance', provenance)
    original = source._read_pinned_day

    def observed(fd, ref, pin):
        body = original(fd, ref, pin)
        state['read'].append(body['session'])
        return body

    monkeypatch.setattr(source, '_read_pinned_day', observed)
    return state, records


@pytest.fixture
def case(tmp_path, isolated_market_roots, monkeypatch):
    import os

    from test_v2_factor_fixed import record_workspace

    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    data_root = tmp_path / 'PrajnaData'
    data_root.mkdir(mode=0o700)
    (data_root / 'trusted_store').mkdir(mode=0o700)
    roots = resolve_workspace(tmp_path)
    owner = owner_workspace_reference(roots)
    calendar = calendar_fixture()
    identity = {'scope': 'named_real_pending_forward_account_v1', 'tracking_mode': 'daily_delayed', 'mode': 'forward', 'data_kind': 'real',
                'validation_mode': 'personal_validation', 'warmup_sessions': 120, 'account_id': 'invented-account',
                'owner': owner, 'operator_uid': os.geteuid(), 'runtime_identity': {'build': 'invented'},
                'strategy_identity': {'build': 'invented'},
                'validation_scoring_sessions': calendar[20:90], 'admitted_at': '2025-03-20T16:00:00+08:00',
                'release_expires_at': '2025-03-28T18:00:00+08:00',
                'account_roles': {'candidate': {'members': [MEMBERS[0], 'CASH']},
                                  'benchmark': {'members': MEMBERS[1:7]}, 'buy_hold': {'members': MEMBERS[7:]}}}
    identity.update({key: digest(key) for key in ('release_id', 'candidate_digest', 'validation_receipt_id',
                                                  'validation_report_digest', 'release_admission_digest', 'source_reference_digest')})
    approval = {'id': 'invented-account-approval', 'approved_by': 'invented user', 'purpose': 'personal_real_forward_account_only',
                'owner': owner, 'operator_uid': os.geteuid(), 'approved_at': '2025-03-21T14:00:00+08:00',
                'expires_at': '2025-03-27T18:00:00+08:00'}
    return roots, identity, approval, calendar, monkeypatch


def register(case, **kwargs):
    roots, identity, approval, calendar, monkeypatch = case
    return register_invented_sources(roots, identity, approval, monkeypatch, calendar=calendar, first=FIRST,
                                     next_day=NEXT, **kwargs)


def lease(case, **kwargs):
    roots, identity, approval, _, _ = case
    return source._open_real_shaped_fixture_source_lease(roots, identity, approval,
                                                          account_checkpoint=kwargs.pop('account_checkpoint', lambda: None),
                                                          **kwargs)


def test_real_default_hold_before_body(case):
    default = source._require_provider_entitlement
    state, _ = register(case)
    case[-1].setattr(source, '_require_provider_entitlement', default)
    with pytest.raises(source.DelayedDailySourceUnavailable, match='entitlement'):
        with lease(case):
            pass
    assert state['read'] == []


def test_independent_121_history_and_one_daily_source_read(case):
    state, records = register(case)
    commits = []
    with lease(case, finalize=lambda: (check(), commits.append('once'))) as (registered, check):
        assert registered['data_kind'] == 'synthetic' and registered['actual_forward'] is False
        assert registered['first_decision_day'] == FIRST and registered['members'] == MEMBERS
        assert registered['history_grant_digest'] != registered['daily_grant_digest']
        assert state['read'] == []  # pre-bind both grants and versions with no body
        seed = check.read_seed_history()
        assert [item['previous_day'] for item in seed] == case[3][:121] == state['read']
        assert len(seed) == 121 and all(item['source_version'] == HISTORY_VERSION for item in seed)
        assert all(item['actual_read_at'] == state['now'].isoformat() for item in seed)
        assert all(item['members'] == MEMBERS for item in seed)
        with pytest.raises(ValueError, match='after first'):
            check.read_previous_daily()
        check.finalize()
        with pytest.raises(ValueError, match='unconsumed'):
            check.finalize()
    assert commits == ['once']
    assert state['read'] == case[3][:121]
    state['now'] = datetime.fromisoformat(NEXT+'T08:32:00+08:00')
    with lease(case) as (_, check):
        day = check.read_previous_daily()
        assert day['previous_day'] == FIRST and day['source_version'] == DAILY_VERSION
        assert day['packet_digest'] == records[source.DAILY_DELAYED_FORWARD][0]['day_refs'][FIRST]['packet_digest']
        assert day['actual_read_at'] == state['now'].isoformat() and day['can_lock_today']
        with pytest.raises(ValueError, match='first independently'):
            check.read_seed_history()
    assert state['read'] == case[3][:121] + [FIRST]
    with pytest.raises(ValueError, match='no longer live'):
        check()


def test_wrong_version_in_index_and_scope_rejected_before_body(case):
    def wrong(record):
        if record['purpose'] == source.DAILY_DELAYED_FORWARD:
            record['day_refs'][FIRST]['source_version'] = HISTORY_VERSION
    state, _ = register(case, modify_source=wrong)
    with pytest.raises(ValueError, match='index version'):
        with lease(case):
            pass
    assert state['read'] == []


def test_revoked_permission_no_finalize(case):
    state, _ = register(case)
    commits = []
    with lease(case, finalize=lambda: commits.append('must not commit')) as (_, check):
        state['allowed'] = False
        with pytest.raises(ValueError, match='withdrawn'):
            check.finalize()
    assert not commits and state['read'] == []


def test_account_mode_or_runtime_mismatch_rejected_before_body(case):
    state, _ = register(case)
    roots, identity, approval, _, _ = case
    wrong = deepcopy(identity)
    wrong['tracking_mode'] = 'strict_a'
    with pytest.raises(ValueError, match='explicit B account'):
        with source._open_real_shaped_fixture_source_lease(roots, wrong, approval, account_checkpoint=lambda: None):
            pass
    assert state['read'] == []


def test_expired_and_same_day_future_body_rejected(case):
    state, _ = register(case)
    with lease(case) as (_, check):
        state['now'] = datetime.fromisoformat('2025-03-23T08:32:00+08:00')
        with pytest.raises(ValueError, match='first independently'):
            check.read_seed_history()
        with pytest.raises(ValueError, match='after first'):
            check.read_previous_daily()
        state['now'] = datetime(2025, 3, 30, tzinfo=UTC)
        with pytest.raises(ValueError, match='expired'):
            check()
    assert state['read'] == []
