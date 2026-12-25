"""Mode B uses only previous settled sessions and never asserts real-time facts."""
from copy import deepcopy
from datetime import datetime

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data.etf_delayed_daily import read_previous_daily
from prajna_core.data.etf_shadow_observation_store import (
    day_object_name,
    observation_namespace,
    publish_observation,
    read_day_object,
)

CALENDAR = ['2025-03-21', '2025-03-24', '2025-03-25']
ROLES = {'candidate': {'members': ['511260', 'CASH']}, 'benchmark': {'members': ['511260', '513300']},
         'buy_hold': {'members': ['518880']}}
VERSION = 'a' * 64
MEMBERS = ['511260', '513300', '518880']


def row(code):
    return {'symbol': code, 'open': '2.5', 'close': '2.6', 'previous_close': '2.4', 'status': 'normal',
            'opening_status': 'normal', 'share_events': []}


def packet(day=CALENDAR[0], next_day=CALENDAR[1]):
    return {'session': day, 'source_version': VERSION, 'price_basis': 'unadjusted',
            'received_at': next_day + 'T08:30:00+08:00', 'read_at': next_day + 'T08:31:00+08:00',
            'rows': {code: row(code) for code in MEMBERS}}


def call(read, day=CALENDAR[1], checked='08:32:00', **kwargs):
    return read_previous_daily(calendar=kwargs.pop('calendar', CALENDAR), decision_day=day,
                               checked_at=datetime.fromisoformat(day + 'T' + checked + '+08:00'),
                               account_roles=kwargs.pop('account_roles', ROLES), source_version=VERSION,
                               read_registered_day=read, **kwargs)


def test_weekend_then_next_day_from_private_registered_objects(tmp_path, isolated_market_roots):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    data_root = tmp_path / 'PrajnaData'
    data_root.mkdir(mode=0o700)
    (data_root / 'trusted_store').mkdir(mode=0o700)
    roots = resolve_workspace(tmp_path)
    records = {day: packet(day, next_day) for day, next_day in zip(CALENDAR, CALENDAR[1:], strict=False)}
    # Pre-register invented days in independent private custody; no real history or account grant.
    refs = {day: digest(body) for day, body in records.items()}
    with observation_namespace(roots, write=True, namespace='etf-shadow-b-test') as (fd, _, _):
        for day, ref in refs.items():
            publish_observation(fd, day_object_name(ref), records[day])
    opened = []
    with observation_namespace(roots, namespace='etf-shadow-b-test') as (fd, _, checkpoint):
        def read(day, symbols):
            assert symbols == MEMBERS
            opened.append(day)
            checkpoint()
            body = read_day_object(fd, refs[day])
            checkpoint()
            return body

        monday = call(read)
        assert monday['previous_day'] == CALENDAR[0] and opened == [CALENDAR[0]]
        assert monday['source_version'] == VERSION and monday['received_at'] == records[CALENDAR[0]]['received_at']
        assert monday['read_at'] == records[CALENDAR[0]]['read_at'] and monday['members'] == MEMBERS
        assert monday['can_lock_today'] is True and monday['actual_forward'] is False
        tuesday = call(read, day=CALENDAR[2])
        assert tuesday['previous_day'] == CALENDAR[1] and opened == CALENDAR[:2]


@pytest.mark.parametrize('calendar,day', [([*CALENDAR, CALENDAR[-1]], CALENDAR[1]), (CALENDAR, CALENDAR[0]),
                                         (CALENDAR, '2025-03-22'), (CALENDAR, '2025-03-26')])
def test_invalid_session_rejected_before_body(calendar, day):
    with pytest.raises(ValueError):
        call(lambda *_: pytest.fail('unexpected body read'), calendar=calendar, day=day)


def test_late_can_reconcile_but_never_new_plan():
    value = packet()
    value['read_at'] = CALENDAR[1] + 'T09:11:00+08:00'
    result = call(lambda *_: value, checked='09:12:00')
    assert result['can_lock_today'] is False and result['rows']['511260']['open'] == '2.5'
    assert call(lambda *_: packet(), checked='09:11:00')['can_lock_today'] is False


@pytest.mark.parametrize('field,value', [('session', CALENDAR[1]), ('session', CALENDAR[2]),
                                        ('source_version', 'b' * 64), ('price_basis', 'adjusted'),
                                        ('received_at', CALENDAR[0] + 'T10:00:00+08:00'),
                                        ('received_at', CALENDAR[0] + 'T18:00:00+08:00'),
                                        ('read_at', CALENDAR[1] + 'T08:29:00+08:00'),
                                        ('read_at', CALENDAR[1] + 'T08:33:00+08:00')])
def test_bad_registered_packet_rejected(field, value):
    body = packet()
    body[field] = value
    with pytest.raises(ValueError):
        call(lambda *_: deepcopy(body))


def test_unknown_halt_and_placeholder_are_not_normal_open():
    for status, opening in [('normal', 'unknown'), ('suspended', 'suspended'), ('placeholder', 'unknown')]:
        body = packet()
        body['rows']['511260'].update(status=status, opening_status=opening, open=None)
        if status == 'suspended':
            body['rows']['511260']['close'] = None
        result = call(lambda *_, body=body: body)
        assert result['rows']['511260']['opening_status'] == opening
        assert result['rows']['511260']['open'] is None
        assert result['can_lock_today'] is (status == 'suspended')


def test_missing_member_or_unknown_share_coverage_prevents_new_plan():
    body = packet()
    body['rows'].pop('518880')
    with pytest.raises(ValueError, match='coverage'):
        call(lambda *_: body)
    body = packet()
    body['rows']['518880']['share_events'] = None
    assert call(lambda *_: body)['can_lock_today'] is False


def test_future_decision_and_invalid_scope_rejected_before_body():
    with pytest.raises(ValueError, match='non-future'):
        call(lambda *_: pytest.fail('future body read'), day='2999-01-02',
             calendar=['2999-01-01', '2999-01-02'])
    with pytest.raises(ValueError, match='roles'):
        call(lambda *_: pytest.fail('unbound account body read'), account_roles={'candidate': ROLES['candidate']})
