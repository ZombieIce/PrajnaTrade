"""Invented real-labelled operator records, no actual real source, admission or market execution."""
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from test_personal_named_validation import fixture  # noqa: F401

from prajna_core.data import etf_personal_dataset
from prajna_core.governance import named_etf, named_tracking_policy, named_validation
from prajna_core.governance.cli import main
from prajna_core.governance.named_authority import grant_named, revoke_named
from prajna_core.governance.observed_freeze import frozen_summary
from prajna_core.governance.observed_store import ObservedStore


@pytest.fixture
def tracking(fixture, monkeypatch):  # noqa: F811
    roots, package, trial, base = fixture
    trial = deepcopy(trial)
    trial['data_kind'] = 'real'  # fabricated provenance label for the gate only
    reference = {**base['named_reference'], 'data_kind': 'real', 'dataset_name': 'invented', 'dataset_id': 'f' * 64}
    runtime = base['candidate']['runtime_identity']
    proof = {'strategy_identity': trial['package'], 'environment_lock': None,
             'runtime': {key: runtime[key] for key in named_validation.personal_validation_runtime(roots)}}
    bundle = named_etf._frozen_bundle(trial, package, reference, proof, personal_validation=True)
    identity = bundle['candidate']['identity']
    store = ObservedStore(roots.data)
    store.freeze(bundle)
    expires = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    grant_named(roots, store, identity, 'invented-v-use', approved_by='Fixture', expires_at=expires,
                confirm=True, acknowledge_unknown=True, personal_validation=True)
    with closing(store.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        store.stage_reserve(db, bundle, 'invented-v-use', acknowledge_overlap=True, named_roots=roots)
        replay = deepcopy(trial)
        for account in ('candidate', 'benchmark', 'buy_hold'):
            replay[account]['equity_curve'] = [{'date': day, 'nav': 1000.0} for day in reference['validation']]
        replay['limits'] = []
        projection = {'warmup': [trial['development'][-1]], 'gaps': []}
        report = named_validation._report(frozen_summary(bundle), projection, replay, 'invented-v-use',
                                          {'use_number': 1, 'warnings': []})
        published = store.stage_publish(db, report, named_roots=roots)
    source = {'available': True, 'checks': 0, 'opens': 0, 'checkpoint_limit': None}

    @contextmanager
    def reference_only(actual_roots, name, version_id, parent_dataset_name, parent_version_id):
        assert actual_roots == roots and name == reference['dataset_name'] and version_id == reference['dataset_id']
        source['opens'] += 1

        def checkpoint():
            source['checks'] += 1
            if not source['available'] or (source['checkpoint_limit'] is not None
                                           and source['checks'] >= source['checkpoint_limit']):
                raise ValueError('Invented source no longer authorized')
        yield None, reference, checkpoint
        checkpoint()

    monkeypatch.setattr(etf_personal_dataset, '_validation_views', reference_only)
    monkeypatch.setattr(named_validation.RestrictedRunner, 'check_available', lambda self: None)
    monkeypatch.setattr(named_tracking_policy, 'personal_validation_runtime', named_validation.personal_validation_runtime)
    return roots, store, identity, published, source, expires


def counts(store):
    with closing(store.connect()) as db:
        return tuple(db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]
                     for name in ('uses', 'reports', 'releases', 'personal_tracking_admissions'))


def admission(scenario, **changes):
    roots, store, identity, report, _, expires = scenario
    fields = {'admission_id': 'separate-user-version', 'approved_by': 'Fixture operator', 'confirm': True,
              'personal_validation': True, 'real_market_simulation': True,
              'acknowledge_unknown': True, 'expires_at': expires, **changes}
    return named_validation.admit_named(roots, store, identity, report['validation_receipt_id'], **fields)


@pytest.mark.parametrize('changes', [{'confirm': False}, {'personal_validation': False},
                                     {'real_market_simulation': False}, {'acknowledge_unknown': False},
                                     {'expires_at': None}, {'expires_at': '2000-01-01T00:00:00+00:00'}])
def test_explicit_independent_real_intent_before_any_source_lookup(tracking, changes):
    _, store, _, _, source, _ = tracking
    with pytest.raises(ValueError):
        admission(tracking, **changes)
    assert source['opens'] == 0 and counts(store) == (1, 1, 0, 0)


def test_invented_real_personal_report_requires_separate_immutable_admission(tracking):
    roots, store, candidate, report, source, expires = tracking
    assert counts(store) == (1, 1, 0, 0)
    receipt = report['validation_receipt_id']
    with pytest.raises(ValueError):
        store.admit(candidate, receipt, admission_id='generic', approved_by='Fixture', confirm=True)
    with closing(store.connect()) as db, db, pytest.raises(ValueError):
        store.stage_admit(db, candidate, receipt, admission_id='generic', approved_by='Fixture', confirm=True,
                          personal_validation=True)
    policy = named_tracking_policy.tracking_policy(roots, store.bundle(candidate), expires_at=expires,
                                                   acknowledge_unknown=True)
    with closing(store.connect()) as db, db, pytest.raises(ValueError, match='active checked source lease'):
        store.stage_personal_tracking_admit(db, roots, candidate, receipt, admission_id='bypass',
                                            approved_by='Fixture', confirm=True, policy=policy)
    assert counts(store) == (1, 1, 0, 0)
    # The historical Validation use is over. It cannot be reused as the new
    # permission; a separately confirmed version can still be considered.
    revoke_named(store, 'invented-v-use')
    release = admission(tracking)
    assert release.data_kind == 'real' and release.validation_receipt_id == receipt
    policy = release.to_json()['admission_record']['personal_tracking_policy']
    assert policy['purpose'] == named_tracking_policy.PERSONAL_TRACKING
    assert policy['expires_at'] == expires and policy['acknowledge_unknown'] is True
    assert named_validation.named_release_validation_mode(roots, release.release_id) == policy['purpose']
    verified, bundle, result = named_validation.verified_named_forward_release(roots, release.release_id)
    assert (verified, bundle['candidate']['identity'], result) == (release, candidate, report)
    assert result['formal_validation_eligible'] is result['independence_verified'] is result['shadow_eligible'] is False
    assert result['use_count'] is None and result['historical_runtime_status'] == 'unknown'
    package, restored = named_validation.restore_named_forward_package(roots, release.release_id, candidate)
    assert restored == bundle and package.identity(bundle['parameters']).to_json() == bundle['candidate']['strategy_code_identity']
    assert admission(tracking) == release and counts(store) == (1, 1, 1, 1)
    with pytest.raises(ValueError, match='another policy'):
        admission(tracking, expires_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat())
    for verifier in (named_validation.verified_named_release, named_validation.verified_personal_named_release):
        with pytest.raises(ValueError):
            verifier(roots, release.release_id)
    with pytest.raises(ValueError, match='dedicated'):
        store.release(release.release_id)


def test_real_release_live_lease_does_not_survive_owner_source_expiry_or_revoke(tracking, monkeypatch):
    roots, store, candidate, _, source, _ = tracking
    release = admission(tracking)
    with pytest.raises(ValueError):
        with named_validation.open_named_forward_release_lease(roots, release.release_id, '0' * 64):
            pytest.fail('wrong candidate accepted')
    with named_validation.open_named_forward_release_lease(roots, release.release_id, candidate) as (active, _, _, check):
        assert active == release
        previous = source['opens']
        assert named_validation.verified_named_forward_release(roots, release.release_id)[0] == release
        assert source['opens'] == previous
        with pytest.raises(ValueError):
            named_validation.verified_personal_named_release(roots, release.release_id)
        check()
    with pytest.raises(ValueError, match='no longer active'):
        check()
    source['available'] = False
    with pytest.raises(ValueError, match='source'):
        named_validation.verified_named_forward_release(roots, release.release_id)
    source['available'] = True
    with monkeypatch.context() as changed:
        changed.setattr(named_tracking_policy, 'owner_workspace_reference', lambda roots: '0' * 64)
        with pytest.raises(ValueError, match='owner'):
            named_validation.verified_named_forward_release(roots, release.release_id)
    class Future(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=1)
    with monkeypatch.context() as changed:
        changed.setattr(named_tracking_policy, 'datetime', Future)
        with pytest.raises(ValueError, match='expiry'):
            named_validation.verified_named_forward_release(roots, release.release_id)
    store.revoke_named_release(release.release_id)
    with pytest.raises(ValueError, match='revoked'):
        named_validation.verified_named_forward_release(roots, release.release_id)
    with pytest.raises(ValueError, match='Revoked'):
        admission(tracking)
    assert counts(store) == (1, 1, 1, 1)


def test_bad_receipt_and_final_source_failure_leave_zero_admissions(tracking):
    roots, store, candidate, _, source, expires = tracking
    with pytest.raises(ValueError, match='Unknown Validation receipt'):
        named_validation.admit_named(roots, store, candidate, '0' * 64, admission_id='wrong-receipt',
                                    approved_by='Fixture', confirm=True, personal_validation=True,
                                    real_market_simulation=True, acknowledge_unknown=True, expires_at=expires)
    source['checkpoint_limit'] = source['checks'] + 2
    with pytest.raises(ValueError, match='source'):
        admission(tracking)
    assert counts(store) == (1, 1, 0, 0)


def test_cli_real_release_requires_both_explicit_modes(tracking, capsys):
    roots, store, candidate, report, _, expires = tracking
    cmd = ['admit', '--workspace', str(roots.root), '--candidate', candidate,
           '--receipt', report['validation_receipt_id'], '--admission-id', 'cli-test', '--approved-by', 'Fixture',
           '--confirm', '--personal-validation']
    assert main(cmd) == 2 and counts(store) == (1, 1, 0, 0)
    assert main(cmd + ['--real-market-simulation', '--acknowledge-unknown', '--expires-at', expires]) == 0
    import json
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert result['account_authorized'] is False
    read = ['release', '--workspace', str(roots.root), '--release', result['release_id']]
    assert main(read + ['--personal-validation']) == 2
    assert main(read + ['--real-market-simulation']) == 2
    assert main(read + ['--personal-validation', '--real-market-simulation']) == 0
