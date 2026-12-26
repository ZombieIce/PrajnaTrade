"""Mode-B independent owner/source custody. Real provider entitlement is not installed.

The trusted source adapter must have lawful rights, private immutable packets
and actual receive/readback evidence for each settled day. Independent history
and daily grants bind exact B account and source versions before body access.
This module never opens the original Validation dataset or a live source.
"""
import os
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from threading import get_ident
from zoneinfo import ZoneInfo

from prajna_core.contracts.schema import digest, session, sha256_text, text
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_delayed_daily import checked_settled_daily_packet, delayed_daily_members
from prajna_core.data.etf_delayed_daily_custody import (
    DelayedDailySourceUnavailable as DelayedDailySourceUnavailable,
)
from prajna_core.data.etf_delayed_daily_custody import packet_identity as _packet_identity
from prajna_core.data.etf_delayed_daily_custody import read_pinned_day as _read_pinned_day
from prajna_core.data.etf_delayed_daily_custody import real_delayed_scope as _scope
from prajna_core.data.etf_shadow_observation_store import (
    day_object_name,
    observation_exists,
    observation_namespace,
    publish_observation,
    read_observation,
    source_object_name,
    withdrawal_object_name,
)
from prajna_core.workspace.setup import owner_workspace_reference

DAILY_DELAYED_HISTORY = 'personal_real_delayed_daily_history_only'
DAILY_DELAYED_FORWARD = 'personal_real_delayed_daily_forward_only'
_NSP = 'etf-shadow-delayed-daily-v1'
_PURPOSES = (DAILY_DELAYED_HISTORY, DAILY_DELAYED_FORWARD)
_SH = ZoneInfo('Asia/Shanghai')



def _now():
    return datetime.now(UTC)


def _require_provider_entitlement(roots, identity, approval, purpose, source=None, grant=None):
    """Only an installed lawful provider adapter can discharge this gate.

    No production adapter is installed. Tests explicitly supply a synthetic
    owner-bound fixture entitlement, never real provider approval.
    """
    raise DelayedDailySourceUnavailable('Delayed daily HOLD: independent lawful provider entitlement is not installed')


def _check_daily_packet_provenance(roots, source, grant, body):
    """Absent lawful adopter: an owner-created body alone never grants raw provenance."""
    raise DelayedDailySourceUnavailable('Delayed daily HOLD: provider packet provenance is not installed')


_UNAVAILABLE_PROVENANCE = _check_daily_packet_provenance



def _clock():
    at = _now()
    if not isinstance(at, datetime) or at.utcoffset() is None:
        raise ValueError('Expected actual aware delayed daily clock')
    return at.astimezone(_SH)



def _keys(binding, purpose):
    key = digest([binding, purpose])
    return source_object_name(key), source_object_name(digest([key, 'grant'])), withdrawal_object_name(key)


def _load(fd, binding, purpose, at, approval):
    source_name, grant_name, revoked_name = _keys(binding, purpose)
    if observation_exists(fd, revoked_name):
        raise ValueError('Independent delayed daily source or grant revoked')
    source = read_observation(fd, source_name)
    grant = read_observation(fd, grant_name)
    extra = {'raw_link'} if isinstance(source, dict) and purpose == 'synthetic_delayed_daily_forward_only' and 'raw_link' in source else set()
    if (not isinstance(source, dict) or set(source) != extra | {
            'scope', 'data_kind', 'purpose', 'account_binding_digest', 'calendar', 'members', 'source_version',
            'permission_digest', 'permission_expires_at', 'day_refs'}
            or source['scope'] != 'named_delayed_daily_source_v1' or source['purpose'] != purpose
            or source['account_binding_digest'] != digest(binding) or source['members'] != binding['members']
            or source['data_kind'] != 'synthetic'):
        raise ValueError('Delayed daily source differs from independent account and purpose or unsupported provider')
    # This first implementation admits only explicit test source labels through
    # the absent-by-default entitlement hook, never a real-labelled fixture.
    for key in ('source_version', 'permission_digest'):
        sha256_text(source[key], key)
    calendar = source['calendar']
    if not isinstance(calendar, list) or not calendar or calendar != sorted(set(session(day, 'B calendar') for day in calendar)):
        raise ValueError('Invalid independently registered trading calendar')
    refs = source['day_refs']
    if not isinstance(refs, dict) or not set(refs) <= set(calendar):
        raise ValueError('Registered daily index outside independent calendar')
    for ref in refs.values():
        if (not isinstance(ref, dict) or set(ref) != {'packet_digest', 'source_version'}
                or ref['source_version'] != source['source_version']):
            raise ValueError('Registered daily index version differs')
        sha256_text(ref['packet_digest'], 'immutable registered day packet')
    expected = {'scope': 'named_delayed_daily_grant_v1', 'purpose': purpose, 'data_kind': 'synthetic',
                'account_binding_digest': digest(binding), 'source_digest': digest(source)}
    if (not isinstance(grant, dict) or set(grant) != set(expected) | {'id', 'approved_by', 'approved_at', 'expires_at'}
            or any(grant[k] != v for k, v in expected.items())):
        raise ValueError('Independent delayed daily source grant differs')
    text(grant['id'], 'independent Data authorization')
    text(grant['approved_by'], 'independent Data approver')
    approved, expires, account_start, account_end, permission_end = [package_instant(value, 'Data grant chronology') for value in (
        grant['approved_at'], grant['expires_at'], approval['approved_at'], approval['expires_at'], source['permission_expires_at'])]
    if not account_start <= approved <= at < expires <= min(account_end, permission_end):
        raise ValueError('Independent delayed daily grant or provider entitlement expired')
    return source, grant


@contextmanager
def _open_real_shaped_fixture_source_lease(roots, identity, approval, *, account_checkpoint, finalize=None):
    """Actual current B custody; derive date/source only from held registration.

    The account owner must hold its live release/approval lease before entry,
    and supply its recheck. Source locking precedes any economic writer lock.
    Invoking checkpoint.finalize inside those locks rechecks everything once,
    then commits exactly one staged transaction; normal exit is cleanup only.
    """
    if not callable(account_checkpoint) or (finalize is not None and not callable(finalize)):
        raise ValueError('Expected live B account checkpoint and optional transaction finalizer')
    account_checkpoint()
    binding = _scope(roots, identity, approval, _clock())
    for purpose in _PURPOSES:
        _require_provider_entitlement(roots, identity, approval, purpose)
    if _check_daily_packet_provenance is _UNAVAILABLE_PROVENANCE:
        raise DelayedDailySourceUnavailable('Delayed daily HOLD: provider packet provenance is not installed')
    with observation_namespace(roots, namespace=_NSP) as (fd, owner, current):
        if owner != binding['owner']:
            raise ValueError('Independent delayed daily workspace owner differs')
        records = {purpose: _load(fd, binding, purpose, _clock(), approval) for purpose in _PURPOSES}
        history, history_grant = records[DAILY_DELAYED_HISTORY]
        daily, daily_grant = records[DAILY_DELAYED_FORWARD]
        if history['calendar'] != daily['calendar'] or history_grant['id'] == daily_grant['id']:
            raise ValueError('Independent historical and daily source calendars or grants differ')
        calendar = daily['calendar']
        threshold = max(binding['validation_end'], *(package_instant(value, 'B first decision').date().isoformat()
                        for value in (identity['admitted_at'], approval['approved_at'], history_grant['approved_at'],
                                      daily_grant['approved_at'])))
        first_index = next((i for i, day in enumerate(calendar) if day > threshold), None)
        if first_index is None or first_index < 121:
            raise ValueError('Independent calendar lacks first decision and prior 121 sessions')
        first = calendar[first_index]
        seed = calendar[first_index - 121:first_index]
        if set(history['day_refs']) != set(seed) or not set(daily['day_refs']) <= set(calendar[first_index:]):
            raise ValueError('Independent history must cover exact 121 past sessions; daily version only forward sessions')
        source = {'mode': 'delayed_daily_open_proxy', 'data_kind': 'synthetic', 'actual_forward': False,
                  'calendar': deepcopy(calendar), 'source_version': daily['source_version'],
                  'history_source_version': history['source_version'], 'daily_grant_digest': digest(daily_grant),
                  'history_grant_digest': digest(history_grant), 'members': binding['members'].copy(),
                  'first_decision_day': first, 'daily_source_digest': digest(daily), 'history_source_digest': digest(history)}
        thread, live, attempted, committed = get_ident(), True, False, False
        seen = {}

        def checkpoint():
            if not live or get_ident() != thread or committed:
                raise ValueError('Delayed daily source lease no longer live')
            account_checkpoint()
            current()
            at = _clock()
            if _scope(roots, identity, approval, at) != binding:
                raise ValueError('Delayed daily account scope changed')
            for purpose, original in records.items():
                actual = _load(fd, binding, purpose, at, approval)
                if actual != original:
                    raise ValueError('Independent delayed daily grant or pinned source changed')
                _require_provider_entitlement(roots, identity, approval, purpose, *actual)
            # Immutable readback is rechecked before any account commit.
            for ref, pinned in seen.items():
                if _packet_identity(fd, ref) != pinned:
                    raise ValueError('Delayed daily packet changed while held')
            current()

        def read_one(purpose, day):
            checkpoint()
            registered, grant = records[purpose]
            at = _clock()
            if day >= at.date().isoformat() or day not in registered['day_refs']:
                raise ValueError('Settled daily body outside current granted past sessions')
            ref = registered['day_refs'][day]
            # Day/version/member/purpose and current grant are checked before
            # reading body. Private registered object digest authenticates it.
            key = ref['packet_digest']
            pinned = _packet_identity(fd, key)
            body = _read_pinned_day(fd, key, pinned)
            if _packet_identity(fd, key) != pinned:
                raise ValueError('Delayed daily packet changed while reading')
            _check_daily_packet_provenance(roots, registered, grant, body)
            used = _clock()
            result = checked_settled_daily_packet(body, day=day, source_version=ref['source_version'],
                                                  calendar=calendar, members=binding['members'], checked_at=used)
            if seen.setdefault(key, pinned) != pinned:
                raise ValueError('Delayed daily packet changed while held')
            result['actual_read_at'] = used.isoformat()
            checkpoint()
            return result

        def read_seed_history():
            checkpoint()
            if _clock().date().isoformat() != first:
                raise ValueError('Seed is only for the first independently approved decision session')
            return [read_one(DAILY_DELAYED_HISTORY, day) for day in seed]

        def read_previous_daily():
            checkpoint()
            day = _clock().date().isoformat()
            if day not in calendar or day <= first:
                raise ValueError('Expected current trading session after first B decision')
            return read_one(DAILY_DELAYED_FORWARD, calendar[calendar.index(day) - 1])

        def commit():
            nonlocal attempted, committed
            if finalize is None or attempted:
                raise ValueError('No unconsumed delayed daily finalizer')
            checkpoint()
            attempted = True
            finalize()
            committed = True

        checkpoint.read_seed_history = read_seed_history
        checkpoint.read_previous_daily = read_previous_daily
        checkpoint.finalize = commit
        checkpoint()
        try:
            yield deepcopy(source), checkpoint
        finally:
            live = False


# Native synthetic B deliberately has its own two permissions and fixture clock.
SYNTHETIC_DELAYED_HISTORY = 'synthetic_delayed_daily_history_only'
SYNTHETIC_DELAYED_FORWARD = 'synthetic_delayed_daily_forward_only'
_DRILL_PURPOSES = (SYNTHETIC_DELAYED_HISTORY, SYNTHETIC_DELAYED_FORWARD)
_DRILL_RECIPE = 'daily-delayed-drill-v1'


def _drill_scope(roots, identity, approval, at):
    if (identity.get('scope'), identity.get('mode'), identity.get('data_kind'), identity.get('tracking_mode'),
            identity.get('validation_mode')) != ('named_synthetic_forward_drill_account_v1', 'forward_drill',
                                                'synthetic', 'daily_delayed', 'personal_validation'):
        raise DelayedDailySourceUnavailable('Delayed daily source HOLD: expected genuine synthetic B account; real provider not installed')
    warmup = identity.get('warmup_sessions')
    if type(warmup) is not int or not 0 <= warmup <= 120:
        raise ValueError('Expected original sealed drill warmup count')
    for key in ('release_id', 'candidate_digest', 'validation_receipt_id', 'source_reference_digest'):
        sha256_text(identity[key], key)
    if not identity.get('runtime_identity') or not identity.get('strategy_identity'):
        raise ValueError('Explicit synthetic admitted runtime and strategy required')
    owner = owner_workspace_reference(roots)
    if ((identity.get('owner'), identity.get('operator_uid')) != (owner, os.geteuid())
            or set(approval) != {'id', 'approved_by', 'purpose', 'approved_at', 'expires_at'}
            or approval['purpose'] != 'synthetic_forward_drill_account_only'):
        raise ValueError('Independent synthetic B account approval or owner differs')
    text(identity['account_id'], 'synthetic B account')
    text(approval['id'], 'synthetic B approval')
    text(approval['approved_by'], 'synthetic B approver')
    approved, expires = [package_instant(approval[key], key) for key in ('approved_at', 'expires_at')]
    if not approved <= at < expires:
        raise ValueError('Synthetic B operator account approval expired')
    validation = identity['validation_scoring_sessions']
    if not validation or list(validation) != sorted(set(session(day, 'original Validation metadata') for day in validation)):
        raise ValueError('Expected original Validation metadata dates')
    return {'identity_digest': digest(identity), 'approval_digest': digest(approval),'owner': owner,
            'members': delayed_daily_members(identity['account_roles']), 'validation_end': validation[-1], 'warmup': warmup}


def _drill_calendar(binding):
    from datetime import date, timedelta

    end = date.fromisoformat(binding['validation_end'])
    first = end + timedelta(days=7-end.weekday())  # next Monday, invented calendar only
    history = []
    cursor = first
    while len(history) < binding['warmup'] + 1:
        cursor -= timedelta(days=1)
        if cursor.weekday() < 5:
            history.append(cursor.isoformat())
    return list(reversed(history)) + [(first + timedelta(days=i)).isoformat() for i in range(3)]


def _drill_packet(binding, calendar, version, day):
    index = calendar.index(day)
    first = binding['warmup'] + 1
    received_day = calendar[index+1]
    rows = {}
    variations = {0: '11', 1: '9', 7: '12'}
    for i, symbol in enumerate(binding['members']):
        rows[symbol] = {'symbol': symbol, 'open': '10', 'close': variations.get(i, '10') if index == first else '10',
                        'previous_close': variations.get(i, '10') if index == first+1 else '10',
                        'status': 'normal', 'opening_status': 'normal', 'share_events': []}
    return {'session': day, 'source_version': version, 'price_basis': 'unadjusted',
            'received_at': received_day+'T08:30:00+08:00', 'read_at': received_day+'T08:31:00+08:00', 'rows': rows}


def _raw_version(binding, calendar, receipt_digest):
    from prajna_core.data.etf_delayed_raw_fixture import RECIPE

    return digest([RECIPE, binding, SYNTHETIC_DELAYED_FORWARD, calendar, receipt_digest])


def _raw_evidence(receipt, day, packet_digest):
    return {'day': day, 'receipt_digest': receipt['receipt_digest'], 'capture_digest': receipt['capture']['sha256'],
            'normalized_digest': receipt['normalized']['sha256'], 'received_at': receipt['received_at'],
            'first_verified_readback_at': receipt['first_verified_readback_at'], 'packet_digest': packet_digest}


def _check_raw_link(binding, calendar, raw_link):
    from prajna_core.data.etf_delayed_raw_fixture import ORIGINAL_TWELVE, RECIPE

    if tuple(binding['members']) != ORIGINAL_TWELVE:
        raise ValueError('Synthetic raw B link requires exact original twelve ETF members')
    if not isinstance(raw_link, dict) or set(raw_link) != {'recipe', 'authorization_id', 'evidence'} or raw_link['recipe'] != RECIPE:
        raise ValueError('Invalid independent synthetic raw B source link')
    text(raw_link['authorization_id'], 'independent synthetic raw authorization ID')
    evidence = raw_link['evidence']
    first = calendar[binding['warmup']+1]
    if (not isinstance(evidence, dict) or set(evidence) != {'day','receipt_digest','capture_digest','normalized_digest',
            'received_at','first_verified_readback_at','packet_digest'} or evidence['day'] != first):
        raise ValueError('Synthetic raw evidence differs from exact first execution day')
    for key in ('receipt_digest','capture_digest','normalized_digest','packet_digest'):
        sha256_text(evidence[key], key)
    if not package_instant(evidence['received_at'], 'raw host receipt') <= package_instant(
            evidence['first_verified_readback_at'], 'raw host readback') <= _clock():
        raise ValueError('Synthetic raw actual host evidence chronology differs')
    version = _raw_version(binding, calendar, evidence['receipt_digest'])
    if digest(_drill_packet(binding, calendar, version, first)) != evidence['packet_digest']:
        raise ValueError('Synthetic raw derived B packet does not match fixed independent event fixture')
    return version


def _drill_source(binding, approval, purpose, raw_link=None):
    if purpose not in _DRILL_PURPOSES:
        raise ValueError('Expected a distinct independent synthetic B data purpose')
    calendar = _drill_calendar(binding)
    end = binding['warmup'] + 1
    days = calendar[:end] if purpose == SYNTHETIC_DELAYED_HISTORY else calendar[end:-1]
    version = digest([_DRILL_RECIPE, binding, purpose, calendar])
    permission = digest([_DRILL_RECIPE, 'synthetic_only', purpose])
    if raw_link is not None and purpose == SYNTHETIC_DELAYED_FORWARD:
        version = _check_raw_link(binding, calendar, raw_link)
        days = [calendar[end]]  # only the independently raw-backed first execution day
        permission = digest([raw_link['recipe'], 'synthetic_only', purpose, raw_link['evidence']['receipt_digest']])
    packets = {day: _drill_packet(binding, calendar, version, day) for day in days}
    metadata = {'scope': 'named_delayed_daily_source_v1', 'data_kind': 'synthetic', 'purpose': purpose,
                'account_binding_digest': digest(binding), 'calendar': calendar, 'members': binding['members'],
                'source_version': version, 'permission_digest': permission,
                'permission_expires_at': approval['expires_at'], 'day_refs': {
                    day: {'packet_digest': digest(packet), 'source_version': version} for day, packet in packets.items()}}
    if raw_link is not None and purpose == SYNTHETIC_DELAYED_FORWARD:
        metadata['raw_link'] = deepcopy(raw_link)
    return metadata, packets


def _stored_raw_link(fd, binding):
    name, _, _ = _keys(binding, SYNTHETIC_DELAYED_FORWARD)
    return read_observation(fd, name).get('raw_link')


@contextmanager
def _raw_drill_custody(roots, binding):
    """Read source metadata briefly, then hold raw before the B source lock."""
    with observation_namespace(roots, namespace=_NSP) as (fd, owner, current):
        if owner != binding['owner']:
            raise ValueError('Synthetic B raw link owner differs')
        raw_link = _stored_raw_link(fd, binding)
        current()
    if raw_link is None:
        yield None, lambda: None
        return
    from prajna_core.data.etf_delayed_raw_daily import open_verified_fixed_raw_drill

    calendar = _drill_calendar(binding)
    _check_raw_link(binding, calendar, raw_link)
    evidence = raw_link['evidence']
    with open_verified_fixed_raw_drill(roots, day=evidence['day'], symbols=binding['members'],
                                       authorization_id=raw_link['authorization_id']) as (receipt, _, raw_check):
        if _raw_evidence(receipt, evidence['day'], evidence['packet_digest']) != evidence:
            raise ValueError('Current independent synthetic raw receipt differs from B publication')
        raw_check()
        yield deepcopy(raw_link), raw_check


def _clock_name(binding, index):
    return source_object_name(digest([_DRILL_RECIPE, binding, 'fixture-clock', index]))


def _clock_record(binding, index, advance_id):
    calendar = _drill_calendar(binding)
    day = calendar[binding['warmup']+1+index]
    return {'scope': 'synthetic_delayed_daily_fixture_clock_v1', 'data_kind': 'synthetic', 'actual_forward': False,
            'account_binding_digest': digest(binding), 'index': index, 'advance_id': advance_id,
            'fixture_session': day}


def _clock_state(fd, binding):
    records = []
    for index in range(3):
        name = _clock_name(binding, index)
        if not observation_exists(fd, name):
            if any(observation_exists(fd, _clock_name(binding, later)) for later in range(index+1, 3)):
                raise ValueError('Synthetic B fixture clock has a noncontiguous history')
            break
        actual = read_observation(fd, name)
        advance_id = text(actual.get('advance_id'), 'synthetic fixture advance ID')
        if (actual != _clock_record(binding, index, advance_id)
                or (index == 0) != (advance_id == 'initial') or any(r['advance_id'] == advance_id for r in records)):
            raise ValueError('Synthetic B fixture clock record differs')
        records.append(actual)
    if not records:
        raise ValueError('Synthetic B fixed fixture clock not published')
    return records


def _prepare_delayed_daily_drill_source(roots, identity, approval, *, account_checkpoint, recipe=_DRILL_RECIPE, confirm,
                                          raw_link=None, raw_packet=None, raw_checkpoint=None):
    """Data owner publishes only its fixed invented named history/daily version, never a grant."""
    from prajna_core.data.etf_delayed_raw_fixture import RECIPE

    if (confirm is not True or not callable(account_checkpoint) or recipe not in (_DRILL_RECIPE, RECIPE)
            or (recipe == RECIPE and (raw_link is None or raw_packet is None or not callable(raw_checkpoint)))
            or (recipe == _DRILL_RECIPE and any(x is not None for x in (raw_link, raw_packet, raw_checkpoint)))):
        raise ValueError('Explicit current fixed synthetic B source preparation required')
    if raw_checkpoint is not None:
        raw_checkpoint()
    account_checkpoint()
    binding = _drill_scope(roots, identity, approval, _clock())
    result = {}
    with observation_namespace(roots, namespace=_NSP, write=True) as (fd, owner, current):
        if owner != binding['owner']:
            raise ValueError('Synthetic B source owner changed')
        for purpose in _DRILL_PURPOSES:
            registered, packets = _drill_source(binding, approval, purpose, raw_link)
            if purpose == SYNTHETIC_DELAYED_FORWARD and raw_link is not None:
                raw_checkpoint()
                day = raw_link['evidence']['day']
                if packets[day] != raw_packet:
                    raise ValueError('Raw-derived packet differs from expected invented source')
                packets[day] = raw_packet
            name, _, withdrawn = _keys(binding, purpose)
            if observation_exists(fd, withdrawn):
                raise ValueError('Synthetic B source or grant withdrawn')
            for day, body in packets.items():
                account_checkpoint()
                publish_observation(fd, day_object_name(registered['day_refs'][day]['packet_digest']), body)
            current()
            account_checkpoint()
            if _drill_scope(roots, identity, approval, _clock()) != binding:
                raise ValueError('Synthetic B account changed during preparation')
            if raw_checkpoint is not None:
                raw_checkpoint()
            publish_observation(fd, name, registered)
            result[purpose] = {'source_version': registered['source_version'], 'source_digest': digest(registered)}
        current()
        account_checkpoint()
        publish_observation(fd, _clock_name(binding, 0), _clock_record(binding, 0, 'initial'))
    if raw_link is not None:
        result['raw_evidence'] = deepcopy(raw_link['evidence'])
        result['raw_manifest_digest'] = digest(raw_link['evidence'])
    return {'data_kind': 'synthetic', 'actual_forward': False, 'clock_basis': 'invented_fixture',
            'calendar': _drill_calendar(binding), 'first_decision_day': _drill_calendar(binding)[binding['warmup']+1],
            'sources': result}


def _authorize_delayed_daily_drill_source(roots, identity, approval, *, purpose, data_authorization_id, approved_by,
                                         expires_at, confirm, account_checkpoint):
    """Data-only explicit separate synthetic B purpose grant; no market body reads."""
    if confirm is not True or purpose not in _DRILL_PURPOSES or not callable(account_checkpoint):
        raise ValueError('Explicit separate synthetic B Data grant required')
    account_checkpoint()
    now = _clock()
    binding = _drill_scope(roots, identity, approval, now)
    expiry = package_instant(expires_at, 'synthetic B Data expiry')
    if not now < expiry <= package_instant(approval['expires_at'], 'account expiry'):
        raise ValueError('Synthetic B Data expiry outside account approval')
    with ExitStack() as held:
        raw_link, raw_check = held.enter_context(_raw_drill_custody(roots, binding))
        fd, owner, current = held.enter_context(observation_namespace(roots, namespace=_NSP, write=True))
        raw_check()
        if _stored_raw_link(fd, binding) != raw_link:
            raise ValueError('Synthetic raw source link changed')
        name, grant_name, withdrawn = _keys(binding, purpose)
        if owner != binding['owner'] or observation_exists(fd, withdrawn):
            raise ValueError('Synthetic B source owner or withdrawal differs')
        expected, _ = _drill_source(binding, approval, purpose, raw_link)
        registered = read_observation(fd, name)
        if registered != expected:
            raise ValueError('Synthetic B grant requires exact published Data fixture version')
        grant = {'scope': 'named_delayed_daily_grant_v1', 'purpose': purpose, 'data_kind': 'synthetic',
                 'account_binding_digest': digest(binding), 'source_digest': digest(registered),
                 'id': text(data_authorization_id, 'independent Data authorization'),
                 'approved_by': text(approved_by, 'independent Data approver'),
                 'approved_at': now.isoformat(), 'expires_at': expiry.isoformat()}
        current()
        account_checkpoint()
        if _drill_scope(roots, identity, approval, _clock()) != binding:
            raise ValueError('Synthetic B account changed during Data approval')
        raw_check()
        publish_observation(fd, grant_name, grant)
    return {'data_kind': 'synthetic', 'actual_forward': False, 'purpose': purpose,
            'source_digest': digest(registered), 'grant_digest': digest(grant)}


def _revoke_delayed_daily_drill_source(roots, identity, approval, *, purpose, confirm, account_checkpoint):
    """Independent Data-only withdrawal; never modifies account/economic ledger."""
    if confirm is not True or purpose not in _DRILL_PURPOSES or not callable(account_checkpoint):
        raise ValueError('Explicit synthetic B Data withdrawal required')
    account_checkpoint()
    binding = _drill_scope(roots, identity, approval, _clock())
    with observation_namespace(roots, namespace=_NSP, write=True) as (fd, owner, current):
        name, _, withdrawn = _keys(binding, purpose)
        current()
        registered = read_observation(fd, name)
        expected, _ = _drill_source(binding, approval, purpose, _stored_raw_link(fd, binding))
        if owner != binding['owner'] or registered != expected:
            raise ValueError('Synthetic B source owner or version differs')
        account_checkpoint()
        publish_observation(fd, withdrawn, {'source_digest': digest(registered), 'purpose': purpose})
    return {'data_kind': 'synthetic', 'actual_forward': False, 'purpose': purpose, 'status': 'withdrawn'}


def _advance_delayed_daily_drill_clock(roots, identity, approval, *, advance_id, confirm, account_checkpoint):
    """Advance only one fixed synthetic Data fixture session; no caller price/date/source."""
    if confirm is not True or not callable(account_checkpoint):
        raise ValueError('Explicit synthetic Data fixture advancement required')
    text(advance_id, 'synthetic Data fixture advance ID')
    if advance_id == 'initial':
        raise ValueError('Reserved synthetic fixture advance ID')
    account_checkpoint()
    binding = _drill_scope(roots, identity, approval, _clock())
    with ExitStack() as held:
        raw_link, raw_check = held.enter_context(_raw_drill_custody(roots, binding))
        fd, owner, current = held.enter_context(observation_namespace(roots, namespace=_NSP, write=True))
        raw_check()
        if _stored_raw_link(fd, binding) != raw_link:
            raise ValueError('Synthetic raw source link changed')
        if owner != binding['owner']:
            raise ValueError('Synthetic B fixture clock owner differs')
        records = {purpose: _load(fd, binding, purpose, _clock(), approval) for purpose in _DRILL_PURPOSES}
        for purpose, (registered, _) in records.items():
            if registered != _drill_source(binding, approval, purpose, raw_link)[0]:
                raise ValueError('Synthetic B fixture clock requires exact Data sources')
        if records[SYNTHETIC_DELAYED_HISTORY][1]['id'] == records[SYNTHETIC_DELAYED_FORWARD][1]['id']:
            raise ValueError('Synthetic B fixture clock requires two independent Data grants')
        clock = _clock_state(fd, binding)
        previous = next((record for record in clock if record['advance_id'] == advance_id), None)
        if previous is None and len(clock) >= 3:
            raise ValueError('Synthetic B fixture has no additional invented session')
        current()
        account_checkpoint()
        if _drill_scope(roots, identity, approval, _clock()) != binding:
            raise ValueError('Synthetic B account changed before fixture clock advancement')
        for purpose, original in records.items():
            if _load(fd, binding, purpose, _clock(), approval) != original:
                raise ValueError('Synthetic B grant or source changed before fixture clock advancement')
        record = previous
        if record is None:
            record = _clock_record(binding, len(clock), advance_id)
            raw_check()
            publish_observation(fd, _clock_name(binding, len(clock)), record)
            clock.append(record)
        return {'data_kind': 'synthetic', 'actual_forward': False, 'clock_basis': 'invented_fixture',
                'fixture_session': record['fixture_session'], 'current_fixture_session': clock[-1]['fixture_session'],
                'advance_id': advance_id, 'status': 'already_advanced' if previous is not None else 'advanced'}


def _drill_market_clock(source):
    """Fixed invented fixture clock, never legal/approval/actual market time."""
    return datetime.fromisoformat(source['fixture_session']+'T08:32:00+08:00')


@contextmanager
def open_verified_delayed_daily_source_lease(roots, identity, approval, *, account_checkpoint, finalize=None):
    """Distinct native synthetic and lawful real Data custody, never cross-kind fallback."""
    if identity.get('data_kind') == 'real' and identity.get('scope') == 'named_real_pending_forward_account_v1':
        from prajna_core.data.etf_real_delayed_series import open_real_delayed_series_lease

        with open_real_delayed_series_lease(roots, identity, approval, account_checkpoint=account_checkpoint,
                                            finalize=finalize) as result:
            yield result
        return
    if not callable(account_checkpoint) or (finalize is not None and not callable(finalize)):
        raise ValueError('Expected live account checkpoint and optional single finalizer')
    account_checkpoint()
    binding = _drill_scope(roots, identity, approval, _clock())
    with ExitStack() as held:
        raw_link, raw_check = held.enter_context(_raw_drill_custody(roots, binding))
        fd, owner, current = held.enter_context(observation_namespace(roots, namespace=_NSP))
        raw_check()
        if _stored_raw_link(fd, binding) != raw_link:
            raise ValueError('Synthetic raw source link changed')
        if owner != binding['owner']:
            raise ValueError('Synthetic B source owner differs')
        records = {purpose: _load(fd, binding, purpose, _clock(), approval) for purpose in _DRILL_PURPOSES}
        for purpose, (registered, _) in records.items():
            expected, _ = _drill_source(binding, approval, purpose, raw_link)
            if registered != expected:
                raise ValueError('Synthetic B source is not the exact published Data fixture')
        history, hg = records[SYNTHETIC_DELAYED_HISTORY]
        daily, dg = records[SYNTHETIC_DELAYED_FORWARD]
        if hg['id'] == dg['id']:
            raise ValueError('Synthetic B history and daily grants require separate authorizations')
        calendar = daily['calendar']
        index = binding['warmup']+1
        first, seed = calendar[index], calendar[:index]
        source = {'mode': 'delayed_daily_open_proxy', 'data_kind': 'synthetic', 'actual_forward': False,
                  'clock_basis': 'invented_fixture', 'calendar': deepcopy(calendar), 'source_version': daily['source_version'],
                  'history_source_version': history['source_version'], 'daily_grant_digest': digest(dg),
                  'history_grant_digest': digest(hg), 'members': binding['members'].copy(), 'first_decision_day': first,
                  'daily_source_digest': digest(daily), 'history_source_digest': digest(history)}
        if raw_link is not None:
            source['raw_evidence'] = deepcopy(raw_link['evidence'])
            source['raw_manifest_digest'] = digest(raw_link['evidence'])
        clock_records = _clock_state(fd, binding)
        thread, live, attempted, committed = get_ident(), True, False, False
        seen = {}

        def checkpoint():
            if not live or get_ident() != thread or committed:
                raise ValueError('Synthetic B source lease no longer live')
            account_checkpoint()
            raw_check()
            current()
            at = _clock()  # legal/approval clock; never synthetic market event time
            if _drill_scope(roots, identity, approval, at) != binding:
                raise ValueError('Synthetic B account approval or identity changed')
            for purpose, original in records.items():
                if _load(fd, binding, purpose, at, approval) != original:
                    raise ValueError('Synthetic B source or grant changed')
            if _clock_state(fd, binding) != clock_records:
                raise ValueError('Synthetic B fixture clock changed while held')
            for ref, pin in seen.items():
                if _packet_identity(fd, ref) != pin:
                    raise ValueError('Synthetic B source packet changed')
            current()

        def market_now():
            checkpoint()
            at = _drill_market_clock({**deepcopy(source), 'fixture_session': clock_records[-1]['fixture_session']})
            if not isinstance(at, datetime) or at.utcoffset() is None:
                raise ValueError('Expected aware fixed synthetic fixture clock')
            return at.astimezone(_SH)

        def read_one(purpose, day):
            checkpoint()
            registered, _ = records[purpose]
            at = market_now()
            if day >= at.date().isoformat() or day not in registered['day_refs']:
                raise ValueError('Synthetic B body outside current independent past session')
            ref = registered['day_refs'][day]
            key = ref['packet_digest']
            pin = _packet_identity(fd, key)
            body = _read_pinned_day(fd, key, pin)
            if (_packet_identity(fd, key) != pin
                    or body != _drill_packet(binding, calendar, ref['source_version'], day)):
                raise ValueError('Synthetic B packet differs from fixed Data-origin provenance')
            used = market_now()
            result = checked_settled_daily_packet(body, day=day, source_version=ref['source_version'], calendar=calendar,
                                                  members=binding['members'], checked_at=used)
            if seen.setdefault(key, pin) != pin:
                raise ValueError('Synthetic B packet changed while held')
            result.update(actual_read_at=_clock().isoformat(), fixture_read_at=used.isoformat(),
                          clock_basis='invented_fixture', data_kind='synthetic')
            if raw_link is not None and purpose == SYNTHETIC_DELAYED_FORWARD:
                result['raw_evidence'] = deepcopy(raw_link['evidence'])
            checkpoint()
            return result

        def read_seed_history():
            if market_now().date().isoformat() != first:
                raise ValueError('Seed is only for first independent synthetic B fixture session')
            return [read_one(SYNTHETIC_DELAYED_HISTORY, day) for day in seed]

        def read_previous_daily():
            today = market_now().date().isoformat()
            if today not in calendar or today <= first:
                raise ValueError('Expected current synthetic trading session after first B decision')
            return read_one(SYNTHETIC_DELAYED_FORWARD, calendar[calendar.index(today)-1])

        def commit():
            nonlocal attempted, committed
            if finalize is None or attempted:
                raise ValueError('No unconsumed synthetic B source finalizer')
            checkpoint()
            attempted = True
            finalize()
            committed = True

        checkpoint.market_now = market_now
        checkpoint.read_seed_history = read_seed_history
        checkpoint.read_previous_daily = read_previous_daily
        checkpoint.finalize = commit
        checkpoint()
        try:
            yield deepcopy(source), checkpoint
        finally:
            live = False


def prepare_named_delayed_daily_drill_source(roots, release_id, candidate_id, *, account_id, receipt_id=None,
                                            recipe=_DRILL_RECIPE, confirm):
    """Data operator: resolve the actual independently opened B account before publishing."""
    from prajna_core.shadow.delayed_forward_owner import open_verified_delayed_drill_account

    with open_verified_delayed_drill_account(roots, release_id, candidate_id, account_id=account_id,
                                              receipt_id=receipt_id) as (identity, approval, checkpoint):
        return _prepare_delayed_daily_drill_source(roots, identity, approval, account_checkpoint=checkpoint,
                                                   recipe=recipe, confirm=confirm)


def authorize_named_delayed_daily_drill_source(roots, release_id, candidate_id, *, account_id, receipt_id=None,
                                               purpose, data_authorization_id, approved_by, expires_at, confirm):
    """Data operator: grant one distinct source purpose, never an account or real source."""
    from prajna_core.shadow.delayed_forward_owner import open_verified_delayed_drill_account

    with open_verified_delayed_drill_account(roots, release_id, candidate_id, account_id=account_id,
                                              receipt_id=receipt_id) as (identity, approval, checkpoint):
        return _authorize_delayed_daily_drill_source(roots, identity, approval, account_checkpoint=checkpoint,
                                                     purpose=purpose, data_authorization_id=data_authorization_id,
                                                     approved_by=approved_by, expires_at=expires_at, confirm=confirm)


def revoke_named_delayed_daily_drill_source(roots, release_id, candidate_id, *, account_id, receipt_id=None,
                                            purpose, confirm):
    """Data operator: separate purpose withdrawal; no account economics or body reads."""
    from prajna_core.shadow.delayed_forward_owner import open_verified_delayed_drill_account

    with open_verified_delayed_drill_account(roots, release_id, candidate_id, account_id=account_id,
                                              receipt_id=receipt_id) as (identity, approval, checkpoint):
        return _revoke_delayed_daily_drill_source(roots, identity, approval, account_checkpoint=checkpoint,
                                                  purpose=purpose, confirm=confirm)


def advance_named_delayed_daily_drill_clock(roots, release_id, candidate_id, *, account_id, receipt_id=None,
                                           advance_id, confirm):
    """Data operator advances one explicit invented fixture step; no real clock or source action."""
    from prajna_core.shadow.delayed_forward_owner import open_verified_delayed_drill_account

    with open_verified_delayed_drill_account(roots, release_id, candidate_id, account_id=account_id,
                                              receipt_id=receipt_id) as (identity, approval, checkpoint):
        return _advance_delayed_daily_drill_clock(roots, identity, approval, account_checkpoint=checkpoint,
                                                  advance_id=advance_id, confirm=confirm)


def _derive_raw_drill_packet(binding, calendar, receipt, normalized):
    """Use checked raw prices/units plus explicitly invented independent opening/event coverage."""
    day = calendar[binding['warmup']+1]
    version = _raw_version(binding, calendar, receipt['receipt_digest'])
    expected = _drill_packet(binding, calendar, version, day)
    if (normalized.get('data_kind') != 'synthetic' or normalized.get('price_basis') != 'unadjusted'
            or set(normalized['securities']) != set(binding['members']) or set(normalized['calendar']) != {day}):
        raise ValueError('Fixed raw drill normalized scope differs')
    quotes = {row['symbol']:row for row in normalized['daily']}
    status = {row['symbol']:row for row in normalized['status']}
    if set(quotes) != set(binding['members']) or set(status) != set(binding['members']):
        raise ValueError('Fixed raw drill normalized member coverage differs')
    rows = {}
    for symbol in binding['members']:
        bar, state = quotes[symbol], status[symbol]
        if bar['date'] != day or state['date'] != day or state['suspended'] is not False or bar['volume'] <= 0:
            raise ValueError('Fixed raw drill conflicts with independent invented ordinary-open scenario')
        # Explicit invented scenario independently supplies opening status and
        # covered no share event; never infer these from daily tradestatus.
        rows[symbol] = {'symbol':symbol,'open':bar['open'],'close':bar['close'],'previous_close':bar['previous_close'],
                        'status':'normal','opening_status':'normal','share_events':[]}
    packet = {**expected, 'rows':rows}
    if packet != expected:
        raise ValueError('Raw-derived synthetic B prices differ from fixed independent fixture')
    return packet


def _prepare_named_raw_drill(roots, identity, approval, *, raw_authorization_id, approved_by, expires_at,
                              confirm, account_checkpoint):
    from prajna_core.data.etf_delayed_raw_daily import (
        authorize_delayed_raw_daily,
        open_verified_fixed_raw_drill,
        preview_delayed_raw_daily,
        update_delayed_raw_daily,
    )
    from prajna_core.data.etf_delayed_raw_fixture import ORIGINAL_TWELVE, RECIPE, fixed_raw_capture

    if confirm is not True:
        raise ValueError('Explicit independent synthetic raw drill preparation required')
    account_checkpoint()
    binding = _drill_scope(roots, identity, approval, _clock())
    if tuple(binding['members']) != ORIGINAL_TWELVE:
        raise ValueError('Synthetic raw B preparation requires exact original twelve ETF members')
    if package_instant(expires_at, 'synthetic raw approval expiry') > package_instant(approval['expires_at'], 'account expiry'):
        raise ValueError('Synthetic raw approval cannot outlast its account')
    calendar = _drill_calendar(binding)
    day = calendar[binding['warmup']+1]
    symbols = binding['members']
    options = {'day':day,'symbols':symbols,'synthetic_capture_sha256':sha256(fixed_raw_capture(day,symbols)).hexdigest(),
               'fixed_drill':True}
    plan = preview_delayed_raw_daily(roots, **options)
    authorize_delayed_raw_daily(roots, **options, authorization_id=raw_authorization_id, approved_by=approved_by,
                                expires_at=expires_at, confirm_plan_id=plan['plan_id'])
    receipt = update_delayed_raw_daily(roots, **options, authorization_id=raw_authorization_id)
    account_checkpoint()
    with open_verified_fixed_raw_drill(roots, day=day, symbols=symbols, authorization_id=raw_authorization_id,
                                       read_body=True) as (checked, normalized, raw_check):
        if receipt['receipt_digest'] != checked['receipt_digest']:
            raise ValueError('Independent fixed raw receipt changed before B source publication')
        packet = _derive_raw_drill_packet(binding, calendar, checked, normalized)
        evidence = _raw_evidence(checked, day, digest(packet))
        raw_link = {'recipe':RECIPE,'authorization_id':raw_authorization_id,'evidence':evidence}
        result = _prepare_delayed_daily_drill_source(roots, identity, approval, account_checkpoint=account_checkpoint,
                                                       recipe=RECIPE, confirm=True, raw_link=raw_link, raw_packet=packet,
                                                       raw_checkpoint=raw_check)
        return {**result, 'raw_evidence':evidence, 'raw_manifest_digest':digest(evidence),
                'new_upstream_requests':0, 'new_simulated_queries':receipt['new_simulated_queries']}


def prepare_named_delayed_raw_drill_source(roots, release_id, candidate_id, *, account_id, receipt_id=None,
                                           raw_authorization_id, approved_by, expires_at, confirm):
    """Independent synthetic Data raw receipt→derived day publication, no actual provider or V body."""
    from prajna_core.shadow.delayed_forward_owner import open_verified_delayed_drill_account

    with open_verified_delayed_drill_account(roots, release_id, candidate_id, account_id=account_id,
                                              receipt_id=receipt_id) as (identity, approval, checkpoint):
        return _prepare_named_raw_drill(roots, identity, approval, account_checkpoint=checkpoint,
                                         raw_authorization_id=raw_authorization_id, approved_by=approved_by,
                                         expires_at=expires_at, confirm=confirm)
