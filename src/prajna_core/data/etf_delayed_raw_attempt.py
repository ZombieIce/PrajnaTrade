"""One-use same-thread real raw Data attempt witness, independent of provider rights alone.

Only the raw owner path opens a live witness after persisting an approved
attempt while holding its private namespace. No public caller provides a
witness or source authority to the collector.
"""
import fcntl
import os
import stat
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import UTC, datetime
from threading import get_ident

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_delayed_raw_storage import publish_exclusive, publish_meta, read_meta
from prajna_core.data.etf_shadow_observation_store import observation_exists, source_object_name
from prajna_core.workspace.setup import owner_workspace_reference
from prajna_core.workspace.storage import open_existing_directory

_CURRENT = ContextVar('live_real_raw_owner_attempt', default=None)
_ACTIVE = {}
_NAMESPACE = 'etf-delayed-raw-daily-v1'


def _name(scope, tag):
    return source_object_name(digest([scope, tag]))


def _physical(roots, fd):
    """Bind the already held exclusive raw namespace descriptor to current owner placement."""
    def identity(handle):
        info = os.fstat(handle)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError('Expected owner-private real raw attempt namespace')
        return info.st_dev, info.st_ino

    data = open_existing_directory(roots.data)
    try:
        identity(data)
        trusted = os.open('trusted_store', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=data)
        try:
            identity(trusted)
            independent = os.open(_NAMESPACE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=trusted)
            try:
                actual = identity(independent)
                if actual != identity(fd):
                    raise ValueError('Real raw live attempt namespace descriptor differs')
                return actual
            finally:
                os.close(independent)
        finally:
            os.close(trusted)
    finally:
        os.close(data)


def _records(roots, scope, plan, permission, fd, *, fresh=False):
    if (scope.get('data_kind') != 'real' or plan.get('data_kind') != 'real'
            or scope.get('purpose') != 'personal_real_delayed_daily_raw_preparation_only'
            or scope.get('plan_id') != digest(plan) or scope.get('owner') != owner_workspace_reference(roots)
            or scope.get('operator_uid') != os.geteuid() or permission.get('scope_digest') != digest(scope)
            or permission.get('data_kind') != 'real'):
        raise ValueError('Real raw live attempt scope or current owner differs')
    if observation_exists(fd, _name(scope, 'withdrawn')) or observation_exists(fd, _name(scope, 'receipt')):
        raise ValueError('Real raw attempt withdrawn or already has immutable receipt')
    grant = read_meta(fd, _name(scope, 'grant'))
    if fresh and observation_exists(fd, _name(scope, 'attempt')):
        raise ValueError('Real raw owner attempt already exists; no retry')
    attempt = ({'scope': 'delayed_raw_daily_attempt_v1', 'raw_scope_digest': digest(scope),
                'grant_digest': digest(grant), 'recorded_at': datetime.now(UTC).isoformat(), 'data_kind': 'real'}
               if fresh else read_meta(fd, _name(scope, 'attempt')))
    if (grant.get('scope') != 'delayed_raw_daily_grant_v1' or grant.get('purpose') != scope['purpose']
            or grant.get('data_kind') != 'real' or grant.get('raw_scope_digest') != digest(scope)
            or grant.get('provider_permission_digest') != digest(permission)
            or attempt.get('scope') != 'delayed_raw_daily_attempt_v1' or attempt.get('data_kind') != 'real'
            or attempt.get('raw_scope_digest') != digest(scope) or attempt.get('grant_digest') != digest(grant)):
        raise ValueError('Real raw attempt lacks its exact persisted independent grant')
    approved, recorded, expires, provider_expires = (package_instant(v, 'raw live attempt chronology') for v in (
        grant['approved_at'], attempt['recorded_at'], grant['expires_at'], permission['permission_expires_at']))
    if not approved <= recorded <= datetime.now(UTC) < expires <= provider_expires:
        raise ValueError('Real raw persisted attempt/grant chronology or current permission differs')
    refs = {'grant_digest': digest(grant), 'attempt_digest': digest(attempt)}
    return (attempt, refs) if fresh else refs


def _marker(scope, refs):
    return {'scope': 'real_raw_owner_attempt_consumed_v1', 'data_kind': 'real',
            'raw_scope_digest': digest(scope), **refs}


def verify_consumed_raw_attempt(fd, scope, receipt):
    refs = {'grant_digest': receipt['grant_digest'], 'attempt_digest': digest(receipt['attempt'])}
    name = _name(scope, 'attempt-consumed')
    if not observation_exists(fd, name) or read_meta(fd, name) != _marker(scope, refs):
        raise ValueError('Real raw owner attempt consumption marker missing or changed')


@contextmanager
def hold_real_raw_attempt(roots, scope, plan, permission, fd, checkpoint):
    """Create a fresh durable attempt under exclusive owner custody; never reopen one."""
    if _CURRENT.get() is not None or not callable(checkpoint):
        raise ValueError('Real raw owner attempt must be a single live exact custody')
    checkpoint()
    physical = _physical(roots, fd)
    # Require the actual exclusive lock on this descriptor, not a caller's
    # assertion. The outer owner context retains it until closing the FD.
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ValueError('Real raw owner attempt requires exclusive namespace custody') from None
    if observation_exists(fd, _name(scope, 'attempt-consumed')):
        raise ValueError('Real raw owner attempt was already consumed; no retry')
    attempt, refs = _records(roots, scope, plan, permission, fd, fresh=True)
    publish_exclusive(fd, _name(scope, 'attempt'), canonical_json(attempt).encode('ascii'), checkpoint)
    if _records(roots, scope, plan, permission, fd) != refs:
        raise ValueError('Real raw fresh attempt readback differs')
    key = object()
    token = _CURRENT.set(key)
    _ACTIVE[key] = {'roots': roots, 'scope': deepcopy(scope), 'plan': deepcopy(plan), 'permission': deepcopy(permission),
                    'fd': fd, 'physical': physical, 'thread': get_ident(), 'refs': refs, 'checkpoint': checkpoint,
                    'consumed': False}
    try:
        yield attempt
    finally:
        _ACTIVE.pop(key, None)
        _CURRENT.reset(token)


def require_live_real_raw_attempt(roots, scope, plan, permission, *, consume=False):
    """Provider must consume the owner's persisted attempt exactly once before any collector call."""
    active = _ACTIVE.get(_CURRENT.get())
    if (active is None or active['thread'] != get_ident() or active['roots'] != roots
            or (active['scope'], active['plan'], active['permission']) != (scope, plan, permission)
            or (consume and active['consumed']) or (not consume and not active['consumed'])):
        raise ValueError('No current matching unconsumed/consumed real raw owner attempt')
    active['checkpoint']()
    if (_physical(roots, active['fd']) != active['physical']
            or _records(roots, scope, plan, permission, active['fd']) != active['refs']):
        raise ValueError('Real raw persisted attempt or held namespace changed')
    name = _name(scope, 'attempt-consumed')
    if consume:
        if observation_exists(active['fd'], name):
            raise ValueError('Real raw owner attempt was already consumed; no retry')
        marker = _marker(scope, active['refs'])
        publish_meta(active['fd'], name, marker, active['checkpoint'])
        active['consumed'] = True
    else:
        expected = _marker(scope, active['refs'])
        if read_meta(active['fd'], name) != expected:
            raise ValueError('Real raw owner attempt consumption marker changed')
    return deepcopy(active['refs'])
