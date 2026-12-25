"""Shared physical and account scope checks for independent delayed-daily custody."""
import json
import os
import stat

from prajna_core.contracts.schema import canonical_json, digest, session, sha256_text, text
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_delayed_daily import delayed_daily_members
from prajna_core.data.etf_shadow_observation_store import day_object_name
from prajna_core.workspace.setup import owner_workspace_reference


class DelayedDailySourceUnavailable(ValueError):
    """No independently verified source, entitlement or settled data."""



def file_pin(info):
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid() or info.st_nlink != 1 or not 0 < info.st_size <= 4*1024*1024):
        raise ValueError('Unsafe independent delayed daily packet')
    return (info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns,
            info.st_uid, info.st_mode, info.st_nlink)


def packet_identity(fd, ref):
    try:
        return file_pin(os.stat(day_object_name(ref), dir_fd=fd, follow_symlinks=False))
    except OSError:
        raise ValueError('Missing independent delayed daily packet') from None


def read_pinned_day(fd, ref, pin):
    """Pin the actual opened descriptor before any body access, not just the pathname."""
    try:
        opened = os.open(day_object_name(ref), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except OSError:
        raise ValueError('Missing or unsafe independent delayed daily packet') from None
    try:
        if file_pin(os.fstat(opened)) != pin:
            raise ValueError('Delayed daily packet changed before any body read')
        size = pin[2]
        data = bytearray()
        while len(data) < size:
            chunk = os.read(opened, min(65536, size-len(data)))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) != size or file_pin(os.fstat(opened)) != pin or packet_identity(fd, ref) != pin:
            raise ValueError('Delayed daily packet changed while reading')
        try:
            body = json.loads(data)
        except (ValueError, UnicodeError):
            raise ValueError('Invalid independent delayed daily packet') from None
        if data != canonical_json(body).encode('ascii') or digest(body) != ref:
            raise ValueError('Independent delayed daily packet digest differs')
        return body
    finally:
        os.close(opened)

def real_delayed_scope(roots, identity, approval, at):
    if (identity.get('scope') != 'named_real_pending_forward_account_v1'
            or identity.get('tracking_mode') != 'daily_delayed' or identity.get('mode') != 'forward'
            or identity.get('data_kind') != 'real' or identity.get('validation_mode') != 'personal_validation'
            or identity.get('warmup_sessions') != 120):
        raise ValueError('Delayed daily source requires original personal Validation and explicit B account')
    for key in ('release_id', 'candidate_digest', 'validation_receipt_id', 'validation_report_digest',
                'release_admission_digest', 'source_reference_digest'):
        sha256_text(identity[key], key)
    text(identity['account_id'], 'B account')
    if not identity.get('runtime_identity') or not identity.get('strategy_identity'):
        raise ValueError('B account requires exact admitted runtime and strategy')
    owner = owner_workspace_reference(roots)
    if (identity['owner'], identity['operator_uid']) != (owner, os.geteuid()) or (
            approval.get('owner'), approval.get('operator_uid')) != (owner, os.geteuid()):
        raise ValueError('Delayed daily owner differs from current workspace')
    if (set(approval) != {'id', 'approved_by', 'purpose', 'owner', 'operator_uid', 'approved_at', 'expires_at'}
            or approval.get('purpose') != 'personal_real_forward_account_only'):
        raise ValueError('Independent B account approval requires exact existing purpose')
    text(approval['id'], 'B account approval')
    text(approval['approved_by'], 'account approver')
    admitted, released, approved, expires = [package_instant(value, 'B approval chronology') for value in (
        identity['admitted_at'], identity['release_expires_at'], approval['approved_at'], approval['expires_at'])]
    if not admitted <= approved <= at < expires <= released:
        raise ValueError('Delayed daily account approval expired or chronology differs')
    validation = identity['validation_scoring_sessions']
    if not validation or list(validation) != sorted(set(session(day, 'original Validation') for day in validation)):
        raise ValueError('Expected original Validation calendar metadata')
    return {'identity_digest': digest(identity), 'approval_digest': digest(approval), 'owner': owner,
            'members': delayed_daily_members(identity['account_roles']), 'validation_end': validation[-1]}
