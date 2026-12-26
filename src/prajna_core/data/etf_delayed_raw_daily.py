"""Data-only, single settled ETF day capture and independently checked readback.

No named account, Validation source, market-lake discovery, or B execution is
opened. Raw preparation confers no historical/forward economic authority.
Lawful provider/transfer provenance adapters remain uninstalled by default.
"""
import json
import os
from argparse import Namespace
from contextlib import ExitStack, contextmanager, nullcontext
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from threading import get_ident
from zoneinfo import ZoneInfo

from prajna_core.contracts.schema import digest, sha256_text, text
from prajna_core.data.acquisition import acquire_daily
from prajna_core.data.capture_validation import inspect_capture, normalized_input
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_delayed_raw_attempt import (
    hold_real_raw_attempt,
    verify_consumed_raw_attempt,
)
from prajna_core.data.etf_delayed_raw_storage import named_pin as _stat
from prajna_core.data.etf_delayed_raw_storage import publish_exclusive as _publish_exclusive
from prajna_core.data.etf_delayed_raw_storage import publish_meta as _publish_meta
from prajna_core.data.etf_delayed_raw_storage import read_meta as _read_meta
from prajna_core.data.etf_delayed_raw_storage import read_named as _read_named
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE
from prajna_core.data.etf_shadow_observation_store import (
    observation_exists,
    observation_namespace,
    source_object_name,
)
from prajna_core.workspace.setup import owner_workspace_reference

_REAL_PURPOSE = 'personal_real_delayed_daily_raw_preparation_only'
_SYNTHETIC_PURPOSE = 'synthetic_delayed_daily_raw_preparation_only'
_NAMESPACE = 'etf-delayed-raw-daily-v1'
_LIMIT = 32 * 1024 * 1024
_SH = ZoneInfo('Asia/Shanghai')


class RawDailyUnavailable(ValueError):
    """Absent independently verified raw-source permission/provenance or original receipt."""


def _now():
    return datetime.now(UTC)


def _clock():
    at = _now()
    if at.utcoffset() is None:
        raise ValueError('Expected actual aware raw Data clock')
    return at.astimezone(_SH)


def _open_provider_entitlement(roots, scope, plan):
    """No actual raw preparation entitlement implementation is installed."""
    if scope['data_kind'] == 'real':
        try:
            from prajna_core.data.etf_delayed_raw_provider import open_real_raw_entitlement
        except ImportError:
            pass
        else:
            return open_real_raw_entitlement(roots, scope, plan)
    raise RawDailyUnavailable('Raw daily HOLD: lawful independent provider entitlement is not installed')


def _open_provider_provenance(roots, scope, plan, permission):
    """No actual raw-source origin/transfer/readback verifier is installed."""
    if scope['data_kind'] == 'real':
        try:
            from prajna_core.data.etf_delayed_raw_provider import open_real_raw_provenance
        except ImportError:
            pass
        else:
            return open_real_raw_provenance(roots, scope, plan, permission)
    raise RawDailyUnavailable('Raw daily HOLD: independent provider transfer provenance is not installed')


def _collect_raw(roots, report):
    if report['raw_scope'].get('fixture_recipe') is not None:
        from prajna_core.data.etf_delayed_raw_fixture import collect_fixed_raw

        return collect_fixed_raw(report)
    if report['data_kind'] != 'real':
        raise RawDailyUnavailable('Synthetic raw capture needs an explicitly invented offline adapter')
    try:
        from prajna_core.data.etf_delayed_raw_provider import collect_real_raw
    except ImportError:
        raise RawDailyUnavailable('Raw daily HOLD: controlled real collector adapter is not installed') from None
    return collect_real_raw(roots, report)


def preview_delayed_raw_daily(roots, *, day, symbols, synthetic_capture_sha256=None, fixed_drill=False):
    """Only the existing pure native acquisition planner; no market version or worker call."""
    if synthetic_capture_sha256 is not None:
        sha256_text(synthetic_capture_sha256, 'explicit invented capture fingerprint')
    args = Namespace(start=day, end=day, asset='etf', profile='minimal', market=None, symbols=list(symbols),
                     mode='preview', synthetic_sdk=None, synthetic_sha256=synthetic_capture_sha256,
                     archive_reference=None, confirm_private_archive=None, no_retry=synthetic_capture_sha256 is None)
    report = acquire_daily(roots, args)
    plan = report['plan']
    now = _clock()
    if (plan['interval'] != {'start': day, 'end': day} or day >= now.date().isoformat()
            or plan['price_basis'] != 'unadjusted' or plan['frequency'] != '1d'):
        raise ValueError('Only one settled previous Shanghai day, unadjusted')
    # A fixture never calls the upstream transport, but uses the same one-attempt policy.
    report['estimate']['attempt_limit'] = 1
    purpose = _SYNTHETIC_PURPOSE if report['data_kind'] == 'synthetic' else _REAL_PURPOSE
    scope = {'scope': 'delayed_raw_daily_scope_v1', 'purpose': purpose, 'data_kind': report['data_kind'],
             'owner': owner_workspace_reference(roots), 'operator_uid': os.geteuid(), 'plan_id': report['plan_id'],
             'symbols': sorted(code[3:] for code in plan['codes']), 'session': day}
    if fixed_drill:
        from prajna_core.data.etf_delayed_raw_fixture import RECIPE, fixed_raw_capture

        if scope['data_kind'] != 'synthetic' or sha256(fixed_raw_capture(day, scope['symbols'])).hexdigest() != synthetic_capture_sha256:
            raise ValueError('Explicit fixed raw drill fixture differs')
        scope['fixture_recipe'] = RECIPE
    return {**report, 'raw_scope': scope, 'raw_scope_digest': digest(scope), 'actual_forward': False,
            'b_ready': False, 'permission_verified': False}


@contextmanager
def _provider(roots, report):
    scope, plan = report['raw_scope'], report['plan']
    with ExitStack() as held:
        if scope.get('fixture_recipe') is not None:
            from prajna_core.data.etf_delayed_raw_fixture import (
                fixed_raw_entitlement,
                fixed_raw_provenance,
            )

            permission, entitlement = held.enter_context(fixed_raw_entitlement(roots, scope, plan))
            verify_transfer, verify_retained, provenance = held.enter_context(fixed_raw_provenance(roots, scope, plan, permission))
        else:
            permission, entitlement = held.enter_context(_open_provider_entitlement(roots, scope, plan))
            verify_transfer, verify_retained, provenance = held.enter_context(_open_provider_provenance(roots, scope, plan, permission))
        if not all(callable(method) for method in (entitlement, verify_transfer, verify_retained, provenance)):
            raise ValueError('Missing independent current raw Data custody')
        if (not isinstance(permission, dict) or set(permission) != {'scope_digest', 'data_kind', 'provider_reference_digest',
                'permission_digest', 'permission_expires_at', 'license_reference'}
                or permission['scope_digest'] != digest(scope) or permission['data_kind'] != scope['data_kind']):
            raise ValueError('Provider entitlement differs from exact raw preparation scope')
        for key in ('provider_reference_digest', 'permission_digest'):
            sha256_text(permission[key], key)
        reference = text(permission['license_reference'], 'independent raw source license reference')
        if ((scope['data_kind'] == 'synthetic') != (reference == 'fixture-v1') or reference == PERSONAL_ARCHIVE):
            raise ValueError('Independent raw Data permission cannot borrow old personal history or fixture rights')
        baseline = deepcopy(permission)

        def checkpoint():
            entitlement()
            provenance()
            if (permission != baseline or owner_workspace_reference(roots) != scope['owner']
                    or os.geteuid() != scope['operator_uid'] or scope['session'] >= _clock().date().isoformat()
                    or _clock() >= package_instant(permission['permission_expires_at'], 'provider permission expiry')):
                raise ValueError('Independent raw Data owner, day or source permission changed')

        checkpoint()
        yield baseline, verify_transfer, verify_retained, checkpoint


def _name(scope, tag):
    return source_object_name(digest([scope, tag]))


def _grant(fd, report, permission, authorization_id):
    scope = report['raw_scope']
    if observation_exists(fd, _name(scope, 'withdrawn')):
        raise ValueError('Independent raw Data authorization withdrawn')
    grant = _read_meta(fd, _name(scope, 'grant'))
    expected = {'scope': 'delayed_raw_daily_grant_v1', 'purpose': scope['purpose'], 'data_kind': scope['data_kind'],
                'raw_scope_digest': digest(scope), 'provider_permission_digest': digest(permission),
                'authorization_id': text(authorization_id, 'raw Data authorization ID')}
    if (not isinstance(grant, dict) or set(grant) != set(expected) | {'approved_by', 'approved_at', 'expires_at'}
            or any(grant[key] != value for key, value in expected.items())):
        raise ValueError('Independent raw Data grant differs from exact current source and scope')
    text(grant['approved_by'], 'independent raw Data approver')
    approved, expires, provider_expiry = (package_instant(value, 'raw approval time') for value in (
        grant['approved_at'], grant['expires_at'], permission['permission_expires_at']))
    if not approved <= _clock() < expires <= provider_expiry:
        raise ValueError('Independent raw Data grant expired or not current')
    return grant


def authorize_delayed_raw_daily(roots, *, day, symbols, authorization_id, approved_by, expires_at,
                                confirm_plan_id, synthetic_capture_sha256=None, fixed_drill=False):
    report = preview_delayed_raw_daily(roots, day=day, symbols=symbols, synthetic_capture_sha256=synthetic_capture_sha256, fixed_drill=fixed_drill)
    if confirm_plan_id != report['plan_id']:
        raise ValueError('Confirm the exact independent raw Data plan')
    scope = report['raw_scope']
    with _provider(roots, report) as (permission, _, _, checkpoint):
        with observation_namespace(roots, namespace=_NAMESPACE, write=True) as (fd, owner, current):
            if owner != scope['owner'] or observation_exists(fd, _name(scope, 'withdrawn')):
                raise ValueError('Independent raw Data owner or withdrawal differs')
            now, expiry = _clock(), package_instant(expires_at, 'raw Data approval expiry')
            if not now < expiry <= package_instant(permission['permission_expires_at'], 'provider expiry'):
                raise ValueError('Independent raw Data approval expiry exceeds current provider right')
            grant = {'scope': 'delayed_raw_daily_grant_v1', 'purpose': scope['purpose'], 'data_kind': scope['data_kind'],
                     'raw_scope_digest': digest(scope), 'provider_permission_digest': digest(permission),
                     'authorization_id': text(authorization_id, 'raw Data authorization ID'),
                     'approved_by': text(approved_by, 'raw Data approver'), 'approved_at': now.isoformat(), 'expires_at': expiry.isoformat()}
            checkpoint()
            current()
            name = _name(scope, 'grant')
            if observation_exists(fd, name):
                old = _grant(fd, report, permission, authorization_id)
                if {k: v for k, v in old.items() if k != 'approved_at'} != {k: v for k, v in grant.items() if k != 'approved_at'}:
                    raise ValueError('Independent raw Data authorization conflicts')
                return old
            _publish_meta(fd, name, grant, lambda: (checkpoint(), current()))
            return deepcopy(grant)



def _bytes_name(tag, fingerprint):
    if tag not in ('capture', 'normalized'):
        raise ValueError('Invalid independent raw Data object type')
    return tag+'-'+sha256_text(fingerprint, 'raw Data bytes fingerprint')+'.bin'



def _write_bytes(fd, tag, raw, checkpoint):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= _LIMIT:
        raise ValueError('Invalid independent raw Data byte count')
    fingerprint = sha256(raw).hexdigest()
    pin = _publish_exclusive(fd, _bytes_name(tag, fingerprint), raw, checkpoint)
    return {'sha256': fingerprint, 'bytes': len(raw), 'pin': list(pin)}


def _read_bytes(fd, tag, ref, checkpoint):
    if (not isinstance(ref, dict) or set(ref) != {'sha256', 'bytes', 'pin'} or type(ref['bytes']) is not int
            or not isinstance(ref['pin'], list) or len(ref['pin']) != 8 or ref['pin'][2] != ref['bytes']
            or not 0 < ref['bytes'] <= _LIMIT):
        raise ValueError('Invalid immutable raw Data object reference')
    raw = _read_named(fd, _bytes_name(tag, ref['sha256']), tuple(ref['pin']), checkpoint)
    if sha256(raw).hexdigest() != ref['sha256']:
        raise ValueError('Independent raw Data original bytes changed')
    return raw


def _normalize(report, raw, received, count, permission):
    plan = report['plan']
    if (type(count) is not int or count != report['estimate']['queries'] or not isinstance(raw, bytes)
            or not 0 < len(raw) <= _LIMIT):
        raise ValueError('Exact complete one-day raw SDK transfer count or bytes differs')
    if plan['fixture_sha256'] is not None and sha256(raw).hexdigest() != plan['fixture_sha256']:
        raise ValueError('Explicit invented raw capture differs')
    candidate, coverage, _, _ = inspect_capture(plan, raw, received, successful_requests=count)
    scope = report['raw_scope']
    day, members = scope['session'], set(scope['symbols'])
    if set(candidate['calendar']) != {day} or not candidate['calendar'][day] or set(candidate['securities']) != members:
        raise ValueError('Exact one-day raw Data calendar or member coverage differs')
    if any(row['date'] != day or row['symbol'] not in members for row in (*candidate['daily'], *candidate['status'])):
        raise ValueError('Raw Data normalized row outside exact independent scope')
    statuses = {row['symbol']: row['suspended'] for row in candidate['status']}
    quoted = {row['symbol'] for row in candidate['daily'] if row['volume'] > 0 and row['previous_close'] is not None}
    incomplete = sorted(members - ({code for code, suspended in statuses.items() if suspended} | (quoted & statuses.keys())))
    license_info = {'reference': permission['license_reference'], 'scope': 'private_research_and_archive'}
    request_id = digest([scope, permission['permission_digest'], 'exact-raw-preparation'])
    normalized, fingerprint, binding = normalized_input(report, license_info, request_id, raw, candidate, coverage)
    return normalized, fingerprint, binding, incomplete


def _readback(fd, report, permission, receipt, verify_retained, checkpoint, *, with_normalized=False):
    scope = report['raw_scope']
    if (receipt.get('raw_scope_digest') != digest(scope) or receipt.get('provider_permission_digest') != digest(permission)
            or receipt.get('data_kind') != scope['data_kind'] or receipt.get('actual_forward') is not False
            or receipt.get('b_ready') is not False):
        raise ValueError('Independent raw Data receipt differs from current scope')
    if scope['data_kind'] == 'real':
        verify_consumed_raw_attempt(fd, scope, receipt)
    verify_retained(receipt)  # Both provider gates opened and original receipt metadata verified before either body.
    raw = _read_bytes(fd, 'capture', receipt['capture'], checkpoint)
    normalized = _read_bytes(fd, 'normalized', receipt['normalized'], checkpoint)
    expected, fingerprint, binding, incomplete = _normalize(report, raw, receipt['received_at'], receipt['request_count'], permission)
    if (normalized != expected or fingerprint != receipt['normalized']['sha256'] or binding != receipt['normalization']
            or incomplete != receipt['incomplete_members']):
        raise ValueError('Independent raw Data same-value readback differs from original capture')
    stamp = _clock()
    if not package_instant(receipt['received_at'], 'actual receipt') <= stamp:
        raise ValueError('Raw Data readback clock reversed')
    checkpoint()
    return (stamp.isoformat(), json.loads(normalized)) if with_normalized else stamp.isoformat()


def update_delayed_raw_daily(roots, *, day, symbols, authorization_id, synthetic_capture_sha256=None, read_only=False, fixed_drill=False):
    """One approved raw-only Data transfer, or checked exact repeat with zero new upstream calls."""
    report = preview_delayed_raw_daily(roots, day=day, symbols=symbols, synthetic_capture_sha256=synthetic_capture_sha256, fixed_drill=fixed_drill)
    scope = report['raw_scope']
    with _provider(roots, report) as (permission, verify_transfer, verify_retained, provider_check):
        with observation_namespace(roots, namespace=_NAMESPACE, write=not read_only) as (fd, owner, current):
            if owner != scope['owner']:
                raise ValueError('Independent raw Data workspace owner differs')
            grant = _grant(fd, report, permission, authorization_id)

            def checkpoint():
                provider_check()
                current()
                if _grant(fd, report, permission, authorization_id) != grant:
                    raise ValueError('Independent raw Data grant changed')

            attempt_name, receipt_name = _name(scope, 'attempt'), _name(scope, 'receipt')
            checkpoint()
            if observation_exists(fd, receipt_name):
                receipt = _read_meta(fd, receipt_name)
                if (receipt.get('receipt_digest') != digest({k: v for k, v in receipt.items() if k != 'receipt_digest'})
                        or receipt.get('grant_digest') != digest(grant) or not observation_exists(fd, attempt_name)
                        or _read_meta(fd, attempt_name) != receipt.get('attempt')):
                    raise ValueError('Independent raw Data immutable receipt differs')
                started, received, first = (package_instant(receipt[k], k) for k in (
                    'request_started_at', 'received_at', 'first_verified_readback_at'))
                if not started <= received <= first <= _clock():
                    raise ValueError('Independent raw Data immutable first-read chronology differs')
                return {**receipt, 'reused': True, 'new_upstream_requests': 0, 'new_simulated_queries': 0,
                        'current_verified_readback_at': _readback(fd, report, permission, receipt, verify_retained, checkpoint)}
            if read_only:
                raise RawDailyUnavailable('No authorized complete independent raw Data readback')
            if observation_exists(fd, attempt_name):
                raise RawDailyUnavailable('Independent raw Data attempt lacks final receipt; no automatic retry or backfilled first readback')
            if scope['data_kind'] == 'real':
                owner_attempt = hold_real_raw_attempt(roots, scope, report['plan'], permission, fd, checkpoint)
            else:
                attempt = {'scope': 'delayed_raw_daily_attempt_v1', 'raw_scope_digest': digest(scope), 'grant_digest': digest(grant),
                           'recorded_at': _clock().isoformat(), 'data_kind': scope['data_kind']}
                _publish_meta(fd, attempt_name, attempt, checkpoint)
                checkpoint()
                owner_attempt = nullcontext(attempt)
            with owner_attempt as attempt:
                started = _clock()
                transfer = _collect_raw(roots, report)
                received = _clock()
                if transfer is None:
                    raise RawDailyUnavailable('Independent raw Data transfer incomplete; no automatic retry')
                if received < started:
                    raise ValueError('Independent raw Data actual request clock reversed')
                raw, count, _ = transfer
                verified_proof = verify_transfer(report['plan'], raw, count, started.isoformat(), received.isoformat())
                if scope['data_kind'] == 'real':
                    if (not isinstance(verified_proof, dict) or set(verified_proof) != {'proof_digest','proof_pin'}
                            or not isinstance(verified_proof['proof_pin'], list) or len(verified_proof['proof_pin']) != 8):
                        raise ValueError('Real raw provider proof lacks immutable physical publication pin')
                    proof_pin = verified_proof['proof_pin']
                    proof = sha256_text(verified_proof['proof_digest'], 'checked original provider transfer provenance')
                else:
                    proof_pin = None
                    proof = sha256_text(verified_proof, 'checked invented raw transfer provenance')
            normalized, _, binding, incomplete = _normalize(report, raw, received.isoformat(), count, permission)
            checkpoint()
            capture_ref = _write_bytes(fd, 'capture', raw, checkpoint)
            normalized_ref = _write_bytes(fd, 'normalized', normalized, checkpoint)
            receipt = {'scope': 'delayed_raw_daily_receipt_v1', 'data_kind': scope['data_kind'], 'purpose': scope['purpose'],
                       'raw_scope_digest': digest(scope), 'provider_permission_digest': digest(permission),
                       'grant_digest': digest(grant), 'attempt': attempt, 'plan_id': report['plan_id'],
                       'day': day, 'symbols': scope['symbols'], 'request_count': count, 'request_started_at': started.isoformat(),
                       'request_count_basis': 'invented_simulated' if scope['data_kind'] == 'synthetic' else 'verified_upstream',
                       'received_at': received.isoformat(), 'clock_basis': 'actual_host_verified_whole_transfer',
                       'per_symbol_query_times': 'unknown', 'transfer_provenance_digest': proof,
                       'capture': capture_ref, 'normalized': normalized_ref, 'normalization': binding,
                       'incomplete_members': incomplete, 'raw_status': 'partial' if incomplete else 'raw_ready',
                       'b_ready': False, 'b_missing': ['independent_opening_status', 'independent_share_event_coverage',
                                                        'independent_account_history_forward_data_grants'],
                       'actual_forward': False, 'formal_validation_eligible': False, 'shadow_eligible': False}
            if proof_pin is not None:
                receipt['transfer_provenance_pin'] = proof_pin
            receipt['first_verified_readback_at'] = _readback(fd, report, permission, receipt, verify_retained, checkpoint)
            receipt['receipt_digest'] = digest(receipt)
            checkpoint()
            _publish_meta(fd, receipt_name, receipt, checkpoint)
            return {**receipt, 'reused': False, 'new_upstream_requests': count if scope['data_kind'] == 'real' else 0,
                    'new_simulated_queries': count if scope['data_kind'] == 'synthetic' else 0,
                    'current_verified_readback_at': receipt['first_verified_readback_at']}


def revoke_delayed_raw_daily(roots, *, day, symbols, authorization_id, confirm, synthetic_capture_sha256=None, fixed_drill=False):
    if confirm is not True:
        raise ValueError('Explicit independent raw Data withdrawal required')
    report = preview_delayed_raw_daily(roots, day=day, symbols=symbols, synthetic_capture_sha256=synthetic_capture_sha256, fixed_drill=fixed_drill)
    scope = report['raw_scope']
    with observation_namespace(roots, namespace=_NAMESPACE, write=True) as (fd, owner, current):
        grant = _read_meta(fd, _name(scope, 'grant'))
        if owner != scope['owner'] or grant.get('authorization_id') != authorization_id or grant.get('raw_scope_digest') != digest(scope):
            raise ValueError('Independent raw Data withdrawal scope differs')
        current()
        _publish_meta(fd, _name(scope, 'withdrawn'), {'authorization_id': authorization_id, 'raw_scope_digest': digest(scope)}, current)
    return {'status': 'withdrawn', 'data_kind': scope['data_kind'], 'actual_forward': False}


@contextmanager
def open_verified_fixed_raw_drill(roots, *, day, symbols, authorization_id, read_body=False):
    """Data-only fixture raw receipt custody; metadata-only mode never opens raw bodies."""
    from prajna_core.data.etf_delayed_raw_fixture import fixed_raw_capture

    raw_sha = sha256(fixed_raw_capture(day, symbols)).hexdigest()
    report = preview_delayed_raw_daily(roots, day=day, symbols=symbols, synthetic_capture_sha256=raw_sha, fixed_drill=True)
    scope = report['raw_scope']
    with _provider(roots, report) as (permission, _, verify_retained, provider_check):
        with observation_namespace(roots, namespace=_NAMESPACE) as (fd, owner, current):
            if owner != scope['owner']:
                raise ValueError('Fixed raw drill workspace owner differs')
            grant = _grant(fd, report, permission, authorization_id)
            name = _name(scope, 'receipt')
            receipt = _read_meta(fd, name)
            live, owner_thread = True, get_ident()

            def checkpoint():
                if not live or get_ident() != owner_thread:
                    raise ValueError('Synthetic raw Data receipt custody no longer live')
                provider_check()
                current()
                if (_grant(fd, report, permission, authorization_id) != grant or _read_meta(fd, name) != receipt
                        or _read_meta(fd, _name(scope, 'attempt')) != receipt.get('attempt')
                        or receipt.get('receipt_digest') != digest({k:v for k,v in receipt.items() if k!='receipt_digest'})
                        or receipt.get('grant_digest') != digest(grant) or receipt.get('raw_scope_digest') != digest(scope)
                        or receipt.get('provider_permission_digest') != digest(permission) or receipt.get('data_kind') != 'synthetic'
                        or receipt.get('purpose') != scope['purpose'] or receipt.get('actual_forward') is not False
                        or receipt.get('b_ready') is not False or receipt.get('raw_status') != 'raw_ready'):
                    raise ValueError('Fixed raw drill immutable receipt or current approval differs')
                started, received, first = (package_instant(receipt[k], k) for k in (
                    'request_started_at', 'received_at', 'first_verified_readback_at'))
                if not started <= received <= first <= _clock():
                    raise ValueError('Synthetic raw Data immutable receipt chronology differs')
                verify_retained(receipt)
                for tag in ('capture','normalized'):
                    ref = receipt[tag]
                    if list(_stat(fd, _bytes_name(tag, ref['sha256']))) != ref['pin']:
                        raise ValueError('Fixed raw drill published original physical pin differs')
                current()

            checkpoint()
            normalized = None
            if read_body:
                _, normalized = _readback(fd, report, permission, receipt, verify_retained, checkpoint, with_normalized=True)
            checkpoint()
            try:
                yield deepcopy(receipt), normalized, checkpoint
            finally:
                live = False
