"""Native synthetic-only Data-owned B recipe, grants, and bounded physical read."""
import os
from datetime import UTC, datetime, timedelta

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_delayed_daily_source as data
from prajna_core.data.etf_shadow_observation_store import (
    day_object_name,
    observation_namespace,
    publish_observation,
)
from prajna_core.workspace.setup import owner_workspace_reference


@pytest.fixture
def drill(tmp_path, isolated_market_roots):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    root = tmp_path / 'PrajnaData'
    root.mkdir(mode=0o700)
    (root / 'trusted_store').mkdir(mode=0o700)
    roots = resolve_workspace(tmp_path)
    members = [f'{500000+i:06d}' for i in range(13)]
    now = datetime.now(UTC)
    identity = {'scope': 'named_synthetic_forward_drill_account_v1', 'mode': 'forward_drill', 'data_kind': 'synthetic',
                'tracking_mode': 'daily_delayed', 'validation_mode': 'personal_validation', 'warmup_sessions': 6,
                'account_id': 'separate-invented-B', 'owner': owner_workspace_reference(roots), 'operator_uid': os.geteuid(),
                'runtime_identity': {'synthetic': True}, 'strategy_identity': {'synthetic': True},
                'validation_scoring_sessions': ['2025-03-17', '2025-03-21'],
                'account_roles': {'candidate': {'members': [members[0], 'CASH']}, 'benchmark': {'members': members[1:7]},
                                  'buy_hold': {'members': members[7:]}}}
    identity.update({key: digest(['synthetic', key]) for key in ('release_id', 'candidate_digest', 'validation_receipt_id',
                                                                'source_reference_digest')})
    approval = {'id': 'synthetic-B-account', 'purpose': 'synthetic_forward_drill_account_only', 'approved_by': 'fixture operator',
                'approved_at': (now-timedelta(minutes=5)).isoformat(), 'expires_at': (now+timedelta(hours=2)).isoformat()}
    # Unit fixture of an authenticated-account checkpoint; genuine V/R/account
    # owner and its ledger are exercised independently by the integrated test.
    return roots, identity, approval, lambda: None


def publish(drill):
    roots, identity, approval, check = drill
    return data._prepare_delayed_daily_drill_source(roots, identity, approval, account_checkpoint=check, confirm=True)


def grant(drill, purpose):
    roots, identity, approval, check = drill
    return data._authorize_delayed_daily_drill_source(roots, identity, approval, purpose=purpose,
                                                   data_authorization_id=purpose+'-unit-test', approved_by='synthetic Data operator',
                                                   expires_at=approval['expires_at'], confirm=True, account_checkpoint=check)


def lease(drill, finalize=None):
    roots, identity, approval, check = drill
    return data.open_verified_delayed_daily_source_lease(roots, identity, approval, account_checkpoint=check, finalize=finalize)


def test_registered_native_separate_grants_and_7_plus_1_body_read(drill, monkeypatch):
    metadata = publish(drill)
    assert metadata['actual_forward'] is False and metadata['data_kind'] == 'synthetic'
    assert metadata['first_decision_day'] == '2025-03-24'
    read = []
    original = data._read_pinned_day

    def track(fd, key, pin):
        body = original(fd, key, pin)
        read.append(body['session'])
        return body

    monkeypatch.setattr(data, '_read_pinned_day', track)
    grant(drill, data.SYNTHETIC_DELAYED_HISTORY)
    with pytest.raises(ValueError):
        with lease(drill):
            pass
    assert read == []
    grant(drill, data.SYNTHETIC_DELAYED_FORWARD)
    commits = []
    with lease(drill, finalize=lambda: (check(), commits.append('one'))) as (registered, check):
        history = check.read_seed_history()
        assert len(history) == 7 and read == metadata['calendar'][:7]
        assert all(row['source_version'] == registered['history_source_version'] for row in history)
        assert all(row['data_kind'] == 'synthetic' and not row['actual_forward'] for row in history)
        assert registered['history_source_version'] != registered['source_version']
        assert history[-1]['previous_day'] == '2025-03-21' and history[-1]['can_lock_today']
        assert history[-1]['actual_read_at'] != history[-1]['fixture_read_at']
        check.finalize()
    assert commits == ['one']
    roots, identity, approval, current = drill
    advanced = data._advance_delayed_daily_drill_clock(roots, identity, approval, account_checkpoint=current,
                                                       advance_id='advance-to-next-fixture', confirm=True)
    assert advanced['fixture_session'] == '2025-03-25' and advanced['status'] == 'advanced'
    duplicate = data._advance_delayed_daily_drill_clock(roots, identity, approval, account_checkpoint=current,
                                                        advance_id='advance-to-next-fixture', confirm=True)
    assert duplicate['fixture_session'] == '2025-03-25' and duplicate['status'] == 'already_advanced'
    with lease(drill) as (source, check):
        daily = check.read_previous_daily()
        assert daily['previous_day'] == '2025-03-24' and daily['source_version'] == source['source_version']
        assert daily['rows'][source['members'][0]]['close'] == '11'
    assert read == metadata['calendar'][:8]
    second = data._advance_delayed_daily_drill_clock(roots, identity, approval, account_checkpoint=current,
                                                     advance_id='advance-to-third-fixture', confirm=True)
    assert second['fixture_session'] == second['current_fixture_session'] == '2025-03-26'
    replay = data._advance_delayed_daily_drill_clock(roots, identity, approval, account_checkpoint=current,
                                                     advance_id='advance-to-next-fixture', confirm=True)
    assert replay['fixture_session'] == '2025-03-25' and replay['current_fixture_session'] == '2025-03-26'
    assert replay['status'] == 'already_advanced' and replay['advance_id'] == advanced['advance_id']
    with lease(drill) as (_, check):
        assert check.market_now().date().isoformat() == '2025-03-26'
    assert read == metadata['calendar'][:8]  # repeated historical ID only rechecks metadata


def test_real_cross_mode_and_withdrawal_refuse_body(drill, monkeypatch):
    publish(drill)
    grant(drill, data.SYNTHETIC_DELAYED_HISTORY)
    grant(drill, data.SYNTHETIC_DELAYED_FORWARD)
    monkeypatch.setattr(data, '_read_pinned_day', lambda *_: pytest.fail('unexpected body read'))
    roots, identity, approval, current = drill
    wrong = {**identity, 'data_kind': 'real'}
    with pytest.raises(data.DelayedDailySourceUnavailable, match='real provider not installed'):
        with data.open_verified_delayed_daily_source_lease(roots, wrong, approval, account_checkpoint=current):
            pass
    data._revoke_delayed_daily_drill_source(roots, identity, approval, purpose=data.SYNTHETIC_DELAYED_FORWARD,
                                          confirm=True, account_checkpoint=current)
    with pytest.raises(ValueError, match='revoked'):
        with lease(drill):
            pass


def test_path_replacement_after_stat_rejected_before_any_body_read(drill, monkeypatch):
    roots, _, _, _ = drill
    body = {'invented': 'original'}
    key = digest(body)
    with observation_namespace(roots, namespace='etf-b-race-test', write=True) as (fd, _, _):
        target = day_object_name(key)
        publish_observation(fd, target, body)
        replacement = 'replacement.json'
        publish_observation(fd, replacement, {'invented': 'different'})
        pin = data._packet_identity(fd, key)
        original_open = os.open

        def swapped(name, flags, *args, **kwargs):
            if name == target:
                os.replace(replacement, target, src_dir_fd=fd, dst_dir_fd=fd)
            return original_open(name, flags, *args, **kwargs)

        monkeypatch.setattr(data.os, 'open', swapped)
        monkeypatch.setattr(data.os, 'read', lambda *_: pytest.fail('replacement body was read'))
        with pytest.raises(ValueError, match='before any body read'):
            data._read_pinned_day(fd, key, pin)
