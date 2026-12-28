"""Owner-bound, append-only real B Data series. Actual provider adapters remain HOLD.

There is no public price/body/clock callback. Only installed Data adapters may
supply authoritative calendar, entitlement, raw proof and settled archives.
Offline tests explicitly replace those internal absent-by-default adapters.
"""
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import UTC, datetime, time
from itertools import pairwise
from threading import get_ident
from zoneinfo import ZoneInfo

from prajna_core.contracts.schema import digest, session, sha256_text, text
from prajna_core.data.daily_package import daily_decimal, package_instant
from prajna_core.data.etf_delayed_acquired import (
    ACQUIRED,
    acquired_pin,
    check_acquired_reference,
    project_acquired_day,
)
from prajna_core.data.etf_delayed_daily import checked_settled_daily_packet
from prajna_core.data.etf_delayed_daily_custody import (
    DelayedDailySourceUnavailable,
    packet_identity,
    read_pinned_day,
    real_delayed_scope,
)
from prajna_core.data.etf_shadow_observation_store import (
    day_object_name,
    observation_exists,
    observation_namespace,
    publish_observation,
    read_observation,
    source_object_name,
)

HISTORY = 'personal_real_delayed_daily_history_only'
FORWARD = 'personal_real_delayed_daily_forward_only'
_PURPOSES = (HISTORY, FORWARD)
_NS = 'etf-real-delayed-daily-series-v1'
_SH = ZoneInfo('Asia/Shanghai')


def _now():
    return datetime.now(UTC)


def _clock():
    at = _now()
    if at.utcoffset() is None:
        raise ValueError('Expected aware actual real delayed clock')
    return at.astimezone(_SH)


def _first_history_deadline(first):
    """Real B's first-day seed may never read bodies at or after the lock deadline."""
    prior = None

    def checkpoint():
        nonlocal prior
        at = _clock()
        if (at.date().isoformat() != first or at.time() >= time(9, 10)
                or (prior is not None and at < prior)):
            raise ValueError('Real delayed first-history cutoff or clock changed; HOLD before further body access')
        prior = at

    checkpoint()
    return checkpoint


def _open_provider_entitlement(roots, identity, approval):
    """Install only a lawful Data-owned provider permission lease."""
    raise DelayedDailySourceUnavailable('Real delayed Data HOLD: independent provider entitlement not installed')


def _open_provider_provenance(roots, identity, approval, metadata):
    """Install independent raw-data provenance/first readback lease, before any body."""
    raise DelayedDailySourceUnavailable('Real delayed Data HOLD: independent raw provenance not installed')


def _require_live_account(roots, identity, approval, account_checkpoint):
    """Only a real account owner's active authenticated custody can open Data."""
    try:
        from prajna_core.shadow.delayed_forward_owner import (
            require_live_real_delayed_account_checkpoint,
        )
    except ImportError:
        raise DelayedDailySourceUnavailable('Real delayed Data HOLD: live account custody is not installed') from None
    require_live_real_delayed_account_checkpoint(roots, identity, approval, account_checkpoint)


@contextmanager
def _provider(roots, identity, approval, account_checkpoint):
    if not callable(account_checkpoint):
        raise ValueError('Expected actual B account checkpoint')
    _require_live_account(roots, identity, approval, account_checkpoint)
    binding = real_delayed_scope(roots, identity, approval, _clock())
    with ExitStack() as held:
        metadata, entitlement = held.enter_context(_open_provider_entitlement(roots, identity, approval))
        read_raw, verify_entry, provenance = held.enter_context(_open_provider_provenance(roots, identity, approval, metadata))
        if not all(callable(method) for method in (entitlement, read_raw, verify_entry, provenance)):
            raise ValueError('Missing independent real Data custody methods')
        meta = deepcopy(metadata)

        def checkpoint():
            _require_live_account(roots, identity, approval, account_checkpoint)
            entitlement()
            provenance()
            if (metadata != meta or real_delayed_scope(roots, identity, approval, _clock()) != binding
                    or _clock() >= package_instant(meta['permission_expires_at'], 'provider expiry')):
                raise ValueError('Real delayed account or provider entitlement changed')

        if not isinstance(meta, dict) or set(meta) != {'provider_reference_digest', 'permission_digest',
                                                       'permission_expires_at', 'calendar', 'history_reference_digest'}:
            raise ValueError('Invalid independent provider metadata')
        for key in ('provider_reference_digest', 'permission_digest', 'history_reference_digest'):
            sha256_text(meta[key], key)
        calendar = meta['calendar']
        if not isinstance(calendar, list) or not calendar or calendar != sorted(set(session(d, 'provider calendar') for d in calendar)):
            raise ValueError('Expected ordered distinct independently provided trading calendar')
        checkpoint()

        def verified(purpose, entry):
            if entry.get('scope') != ACQUIRED:
                return verify_entry(purpose, entry)
            ref = entry.get('acquired')
            check_acquired_reference(ref, purpose, entry['day'], binding['members'])
            reader = verify_entry(purpose, deepcopy(entry))
            if (not callable(reader) or ref['version_id'] != entry['source_version']
                    or acquired_pin(roots, ref) != entry['packet_pin']):
                raise ValueError('Independent acquired reference or physical publication differs')
            return reader

        yield binding, meta, read_raw, verified, checkpoint


def _name(binding, *key):
    return source_object_name(digest([binding, *key]))


def _source(fd, binding, meta, identity, approval, *, prepared=False):
    name = _name(binding, 'source')
    if not observation_exists(fd, name):
        if not prepared:
            raise ValueError('Independent real delayed Data series not registered')
        at = _clock()
        threshold = max(binding['validation_end'], *(package_instant(v, 'B start').date().isoformat() for v in (
            identity['admitted_at'], approval['approved_at'], at.isoformat())))
        index = next((i for i, d in enumerate(meta['calendar']) if d > threshold), None)
        if index is None or index < 121:
            raise ValueError('Independent source calendar lacks first decision and prior 121 sessions')
        source = {'scope': 'real_delayed_daily_series_v1', 'data_kind': 'real', 'actual_forward': False,
                  'binding_digest': digest(binding), 'provider': meta, 'members': binding['members'],
                  'first_decision_day': meta['calendar'][index], 'seed_days': meta['calendar'][index-121:index],
                  'prepared_at': at.isoformat()}
        source['source_version'] = digest(source)
        publish_observation(fd, name, source)
    source = read_observation(fd, name)
    expected = {'scope': 'real_delayed_daily_series_v1', 'data_kind': 'real', 'actual_forward': False,
                'binding_digest': digest(binding), 'provider': meta, 'members': binding['members']}
    if (not isinstance(source, dict) or set(source) != set(expected) | {'first_decision_day', 'seed_days', 'prepared_at', 'source_version'}
            or any(source[k] != v for k, v in expected.items())
            or source['source_version'] != digest({k: v for k, v in source.items() if k != 'source_version'})):
        raise ValueError('Registered real delayed source identity differs')
    calendar, first = meta['calendar'], source['first_decision_day']
    prepared_at = package_instant(source['prepared_at'], 'registered preparation time')
    threshold = max(binding['validation_end'], *(package_instant(v, 'B start').date().isoformat() for v in (
        identity['admitted_at'], approval['approved_at'], prepared_at.isoformat())))
    index = next((i for i, d in enumerate(calendar) if d > threshold), None)
    if (prepared_at > _clock() or index is None or index < 121 or calendar[index] != first
            or source['seed_days'] != calendar[index-121:index]):
        raise ValueError('Registered first decision and independent seed calendar differ')
    return source


def _grant(fd, binding, source, purpose, approval):
    if purpose not in _PURPOSES:
        raise ValueError('Expected independent real delayed Data purpose')
    if observation_exists(fd, _name(binding, 'withdrawn', purpose)):
        raise ValueError('Independent real delayed Data grant withdrawn')
    grant = read_observation(fd, _name(binding, 'grant', purpose))
    expected = {'scope': 'real_delayed_daily_series_grant_v1', 'data_kind': 'real', 'purpose': purpose,
                'binding_digest': digest(binding), 'source_version': source['source_version']}
    if (not isinstance(grant, dict) or set(grant) != set(expected) | {'id', 'approved_by', 'approved_at', 'expires_at'}
            or any(grant[k] != v for k, v in expected.items())):
        raise ValueError('Independent real delayed Data grant differs')
    text(grant['id'], 'independent Data grant ID')
    text(grant['approved_by'], 'Data grant approver')
    approved, expires, account_start, account_end, provider_end = [package_instant(v, 'Data permission interval') for v in (
        grant['approved_at'], grant['expires_at'], approval['approved_at'], approval['expires_at'],
        source['provider']['permission_expires_at'])]
    if (not account_start <= approved <= _clock() < expires <= min(account_end, provider_end)
            or approved.date().isoformat() >= source['first_decision_day']):
        raise ValueError('Independent real delayed Data grant expired or falls after first decision')
    return grant


def prepare_real_delayed_daily_series(roots, identity, approval, *, account_checkpoint, confirm):
    if confirm is not True:
        raise ValueError('Explicit independent real delayed Data registration required')
    with _provider(roots, identity, approval, account_checkpoint) as (binding, meta, _, _, checkpoint):
        with observation_namespace(roots, namespace=_NS, write=True) as (fd, owner, current):
            if owner != binding['owner']:
                raise ValueError('Real delayed Data owner differs')
            checkpoint()
            current()
            return deepcopy(_source(fd, binding, meta, identity, approval, prepared=True))


def authorize_real_delayed_daily_series(roots, identity, approval, *, purpose, data_authorization_id, approved_by,
                                         expires_at, account_checkpoint, confirm):
    if confirm is not True or purpose not in _PURPOSES:
        raise ValueError('Explicit independent real delayed Data approval required')
    with _provider(roots, identity, approval, account_checkpoint) as (binding, meta, _, _, checkpoint):
        with observation_namespace(roots, namespace=_NS, write=True) as (fd, owner, current):
            if owner != binding['owner'] or observation_exists(fd, _name(binding, 'withdrawn', purpose)):
                raise ValueError('Real delayed Data owner or withdrawal differs')
            source = _source(fd, binding, meta, identity, approval)
            now, expires = _clock(), package_instant(expires_at, 'Data grant expiry')
            if (now.date().isoformat() >= source['first_decision_day'] or not now < expires <= min(
                    package_instant(approval['expires_at'], 'account expiry'), package_instant(meta['permission_expires_at'], 'provider expiry'))):
                raise ValueError('Independent real delayed grant interval differs')
            grant = {'scope': 'real_delayed_daily_series_grant_v1', 'data_kind': 'real', 'purpose': purpose,
                     'binding_digest': digest(binding), 'source_version': source['source_version'],
                     'id': text(data_authorization_id, 'independent Data authorization ID'),
                     'approved_by': text(approved_by, 'Data approver'), 'approved_at': now.isoformat(), 'expires_at': expires.isoformat()}
            name = _name(binding, 'grant', purpose)
            checkpoint()
            current()
            if observation_exists(fd, name):
                old = _grant(fd, binding, source, purpose, approval)
                if {k: v for k, v in grant.items() if k != 'approved_at'} != {k: v for k, v in old.items() if k != 'approved_at'}:
                    raise ValueError('Independent real delayed Data grant conflicts')
                grant = old
            else:
                publish_observation(fd, name, grant)
            return deepcopy(grant)


def _read_acquired_delayed_day(roots, *, purpose, day, members, calendar, reference, verify_entry, checkpoint):
    """Within the current Data lease only. Never accept a plain archive as B evidence."""
    if purpose not in _PURPOSES or not callable(verify_entry):
        raise ValueError('Expected independent real delayed Data custody')

    def check():
        checkpoint()
        reader = verify_entry(purpose, reference)
        if not callable(reader):
            raise ValueError('Missing independent facts reader')
        # Provider verification and physical checks can cross a cutoff.
        checkpoint()
        return reader

    if not isinstance(reference, dict) or not {"acquired", "packet_pin"} <= reference.keys():
        raise ValueError('Expected independent registered reference')
    body = project_acquired_day(roots, reference['acquired'], purpose=purpose, day=day, members=members,
                                calendar=calendar, checkpoint=check, now=_clock(),
                                pins=reference['packet_pin'])
    check()
    return body


def _entry(fd, binding, source, purpose, day, verify_entry):
    value = read_observation(fd, _name(binding, 'entry', purpose, day))
    expected = {'scope': 'real_delayed_daily_entry_v1', 'data_kind': 'real', 'purpose': purpose,
                'source_series_id': source['source_version'], 'day': day}
    acquired = isinstance(value, dict) and value.get('scope') == ACQUIRED
    if acquired:
        expected['scope'] = ACQUIRED
    extra = {'acquired'} if acquired else set()
    if (not isinstance(value, dict) or set(value) != set(expected) | extra | {'source_version', 'packet_digest', 'receipt_digest',
            'readback_digest', 'provenance_digest', 'packet_pin', 'source_previous_entry_digest', 'received_at', 'read_at',
            'published_at', 'published_entry_digest'}
            or any(value[k] != v for k, v in expected.items()) or value['published_entry_digest'] != digest({
                k: v for k, v in value.items() if k != 'published_entry_digest'})):
        raise ValueError('Real delayed daily entry differs from registered source')
    for key in ('source_version', 'packet_digest', 'receipt_digest', 'readback_digest', 'provenance_digest'):
        sha256_text(value[key], key)
    if value['source_previous_entry_digest'] is not None:
        sha256_text(value['source_previous_entry_digest'], 'previous daily entry')
    received, read, published = [package_instant(value[k], k) for k in ('received_at', 'read_at', 'published_at')]
    if not day < received.date().isoformat() or not received <= read <= published <= _clock():
        raise ValueError('Real delayed daily receipt/readback/publication chronology differs')
    verify_entry(purpose, value)  # independently verified receipt/provenance metadata, before any packet open
    if not acquired and list(packet_identity(fd, value['packet_digest'])) != value['packet_pin']:
        raise ValueError('Real delayed daily physical publication pin differs')
    return value


def _history_release(fd, binding, source, entries, *, publish=False, before_publish=None):
    body = {'scope': 'real_delayed_history_release_v1', 'source_series_id': source['source_version'],
            'entries': [entry['published_entry_digest'] for entry in entries]}
    body['history_source_version'] = digest(body)
    name = _name(binding, 'history-release')
    if publish:
        if before_publish is None:
            raise ValueError('History release publication requires current first-day cutoff check')
        before_publish()
        publish_observation(fd, name, body)
    if read_observation(fd, name) != body:
        raise ValueError('Independent real delayed history freeze differs')
    return body


def _daily_predecessor(fd, binding, source, day, verify_entry):
    if day == source['first_decision_day']:
        return None
    calendar = source['provider']['calendar']
    previous = calendar[calendar.index(day)-1]
    if previous < source['first_decision_day']:
        raise ValueError('Daily publication precedes approved first decision')
    return _entry(fd, binding, source, FORWARD, previous, verify_entry)['published_entry_digest']


def publish_real_delayed_daily(roots, identity, approval, *, purpose, account_checkpoint, confirm):
    """Only Data updates one eligible prior day or the fixed independent history; no caller body/date/version."""
    if confirm is not True or purpose not in _PURPOSES:
        raise ValueError('Explicit independently approved real delayed publication required')
    with _provider(roots, identity, approval, account_checkpoint) as (binding, meta, read_raw, verify_entry, checkpoint):
        with observation_namespace(roots, namespace=_NS, write=True) as (fd, owner, current):
            if owner != binding['owner']:
                raise ValueError('Real delayed Data owner differs')
            source = _source(fd, binding, meta, identity, approval)
            grant = _grant(fd, binding, source, purpose, approval)
            today, calendar = _clock().date().isoformat(), meta['calendar']
            if today not in calendar or today < source['first_decision_day']:
                raise ValueError('No eligible real delayed publication today')
            deadline = None
            if purpose == HISTORY:
                if today != source['first_decision_day']:
                    raise ValueError('Independent seed publication requires exact first decision session')
                deadline = _first_history_deadline(source['first_decision_day'])
                days = source['seed_days']
            else:
                if today <= source['first_decision_day']:
                    raise ValueError('Daily publication requires prior approved execution session')
                days = [calendar[calendar.index(today)-1]]
            entries = []
            for day in days:
                current()
                checkpoint()
                if deadline is not None:
                    deadline()
                if _grant(fd, binding, source, purpose, approval) != grant or day >= _clock().date().isoformat():
                    raise ValueError('Real delayed grant changed or requested day not settled')
                previous = _daily_predecessor(fd, binding, source, day, verify_entry) if purpose == FORWARD else None
                name = _name(binding, 'entry', purpose, day)
                if observation_exists(fd, name):
                    entry = _entry(fd, binding, source, purpose, day, verify_entry)
                    if entry['source_previous_entry_digest'] != previous:
                        raise ValueError('Real delayed previous published entry differs')
                else:
                    if deadline is not None:
                        deadline()
                    body, proofs = read_raw(purpose, day, binding['members'].copy())
                    if deadline is not None:
                        deadline()
                    if not isinstance(proofs, dict) or set(proofs) != {'receipt_digest', 'readback_digest', 'provenance_digest'}:
                        raise ValueError('Missing original native receipt/readback/provenance metadata')
                    for key, value in proofs.items():
                        sha256_text(value, key)
                    locator = None
                    if body.get('scope') == ACQUIRED:
                        ref = deepcopy(body)
                        check_acquired_reference(ref, purpose, day, binding['members'])
                        locator = {'scope': ACQUIRED, 'data_kind': 'real', 'purpose': purpose, 'day': day,
                                   'source_series_id': source['source_version'], 'source_version': ref['version_id'],
                                   'acquired': ref, 'packet_pin': acquired_pin(roots, ref), **proofs}

                        def publishing():
                            current()
                            checkpoint()
                            if _grant(fd, binding, source, purpose, approval) != grant:
                                raise ValueError('Real delayed grant changed during publication')
                            if deadline is not None:
                                deadline()

                        body = _read_acquired_delayed_day(roots, purpose=purpose, day=day, members=binding['members'],
                            calendar=calendar, reference=locator, verify_entry=verify_entry, checkpoint=publishing)
                    raw_version = sha256_text(body.get('source_version'), 'raw daily source version')
                    packet = checked_settled_daily_packet(body, day=day, source_version=raw_version, calendar=calendar,
                                                         members=binding['members'], checked_at=_clock())
                    if packet['incomplete_members']:
                        raise ValueError('Incomplete real delayed packet; no published day')
                    packet_digest = packet['packet_digest']
                    entry = {'scope': 'real_delayed_daily_entry_v1', 'data_kind': 'real', 'purpose': purpose,
                             'source_series_id': source['source_version'], 'day': day, 'source_version': raw_version,
                             'packet_digest': packet_digest, **proofs, 'source_previous_entry_digest': previous,
                             'received_at': body['received_at'], 'read_at': body['read_at'], 'published_at': _clock().isoformat()}
                    if locator is not None:
                        entry.update(locator)
                    # Provider custody and raw provenance have been independently
                    # opened before read_raw; check exact received packet again.
                    verify_entry(purpose, entry)
                    checkpoint()
                    current()
                    if deadline is not None:
                        deadline()
                    if locator is None:
                        publish_observation(fd, day_object_name(packet_digest), body)
                        entry['packet_pin'] = list(packet_identity(fd, packet_digest))
                    entry['published_entry_digest'] = digest(entry)
                    checkpoint()
                    if _grant(fd, binding, source, purpose, approval) != grant:
                        raise ValueError('Real delayed grant changed before publication')
                    if locator is not None:
                        verify_entry(purpose, entry)
                        publishing()
                    current()
                    if deadline is not None:
                        deadline()
                    publish_observation(fd, name, entry)
                if deadline is not None:
                    deadline()
                entries.append(entry)
            checkpoint()
            current()
            if purpose == HISTORY:
                def release_checkpoint():
                    checkpoint()
                    current()
                    if _grant(fd, binding, source, purpose, approval) != grant:
                        raise ValueError('Real delayed grant changed before history release')
                    deadline()

                return deepcopy(_history_release(fd, binding, source, entries, publish=True,
                                                 before_publish=release_checkpoint))
            return deepcopy(entries[0])


def _check_history_closes(packets):
    """Compare already selected unadjusted sessions without reading an earlier price."""
    for earlier, later in pairwise(packets):
        for symbol, row in later['rows'].items():
            close = earlier['rows'][symbol]['close']
            if close is None or daily_decimal(close, 'close') != daily_decimal(row['previous_close'], 'previous_close'):
                raise ValueError(f"Independent prior close conflicts with history for {later['previous_day']}")


@contextmanager
def open_real_delayed_series_lease(roots, identity, approval, *, account_checkpoint, finalize=None):
    if finalize is not None and not callable(finalize):
        raise ValueError('Expected actual transaction finalizer')
    with _provider(roots, identity, approval, account_checkpoint) as (binding, meta, _, verify_entry, provider_check):
        with observation_namespace(roots, namespace=_NS) as (fd, owner, current):
            if owner != binding['owner']:
                raise ValueError('Real delayed Data owner differs')
            source = _source(fd, binding, meta, identity, approval)
            grants = {p: _grant(fd, binding, source, p, approval) for p in _PURPOSES}
            if grants[HISTORY]['id'] == grants[FORWARD]['id']:
                raise ValueError('Real delayed history and daily uses require distinct grants')
            history = [_entry(fd, binding, source, HISTORY, day, verify_entry) for day in source['seed_days']]
            history_release = _history_release(fd, binding, source, history)
            reference = {'mode': 'delayed_daily_open_proxy', 'data_kind': 'real', 'actual_forward': False,
                         'clock_basis': 'actual_shanghai', 'source_version': source['source_version'],
                         'history_source_version': history_release['history_source_version'], 'history_count': len(history),
                         'history_grant_digest': digest(grants[HISTORY]), 'daily_grant_digest': digest(grants[FORWARD]),
                         'history_grant_approved_at': grants[HISTORY]['approved_at'],
                         'daily_grant_approved_at': grants[FORWARD]['approved_at'],
                         'members': binding['members'].copy(), 'calendar': deepcopy(meta['calendar']),
                         'first_decision_day': source['first_decision_day']}
            thread, live, attempted, committed = get_ident(), True, False, False
            seen = {}

            def current_check():
                if not live or committed or get_ident() != thread:
                    raise ValueError('Real delayed Data lease no longer live')
                current()
                provider_check()
                if (_source(fd, binding, meta, identity, approval) != source
                        or any(_grant(fd, binding, source, p, approval) != g for p, g in grants.items())
                        or read_observation(fd, _name(binding, 'history-release')) != history_release):
                    raise ValueError('Real delayed source, history or permission changed')
                current()

            def checkpoint():
                current_check()
                for (purpose, day), entry in seen.items():
                    if _entry(fd, binding, source, purpose, day, verify_entry) != entry:
                        raise ValueError('Published real delayed day changed')
                if seen:
                    current_check()
                else:
                    current()

            def read_one(purpose, entry, *, deadline=None):
                current_check()
                day = entry['day']
                if day >= _clock().date().isoformat() or _entry(fd, binding, source, purpose, day, verify_entry) != entry:
                    raise ValueError('Real delayed day outside approved settled scope')
                if deadline is not None:
                    deadline()
                if entry['scope'] == ACQUIRED:
                    def reading():
                        current_check()
                        if deadline is not None:
                            deadline()

                    body = _read_acquired_delayed_day(roots, purpose=purpose, day=day, members=binding['members'],
                        calendar=meta['calendar'], reference=entry, verify_entry=verify_entry, checkpoint=reading)
                    if digest(body) != entry['packet_digest']:
                        raise ValueError('Acquired projection differs from original delayed publication')
                else:
                    body = read_pinned_day(fd, entry['packet_digest'], tuple(entry['packet_pin']))
                if deadline is not None:
                    deadline()
                used = _clock()
                packet = checked_settled_daily_packet(body, day=day, source_version=entry['source_version'],
                                                      calendar=meta['calendar'], members=binding['members'], checked_at=used)
                if (packet['received_at'], packet['read_at']) != (entry['received_at'], entry['read_at']):
                    raise ValueError('Published daily receipt/readback differs from checked packet')
                packet.update(data_kind='real', clock_basis='actual_shanghai', actual_read_at=used.isoformat(),
                              source_series_id=source['source_version'], published_entry_digest=entry['published_entry_digest'],
                              receipt_digest=entry['receipt_digest'], readback_digest=entry['readback_digest'],
                              provenance_digest=entry['provenance_digest'])
                if purpose == HISTORY:
                    packet.update(source_version=history_release['history_source_version'], raw_source_version=entry['source_version'])
                else:
                    packet['source_previous_entry_digest'] = entry['source_previous_entry_digest']
                seen[purpose, day] = entry
                current_check()
                if deadline is not None:
                    deadline()
                return packet

            def seed():
                checkpoint()
                deadline = _first_history_deadline(source['first_decision_day'])
                # Check all 121 direct immutable records/current source before first body.
                if any(_entry(fd, binding, source, HISTORY, e['day'], verify_entry) != e for e in history):
                    raise ValueError('Independent real delayed seed changed')
                packets = [read_one(HISTORY, entry, deadline=deadline) for entry in history]
                if any(entry['scope'] == ACQUIRED for entry in history):
                    _check_history_closes(packets)
                deadline()
                return packets

            def previous():
                checkpoint()
                today, calendar = _clock().date().isoformat(), meta['calendar']
                if today not in calendar or today <= source['first_decision_day']:
                    raise ValueError('Expected current trading session after first real B decision')
                day = calendar[calendar.index(today)-1]
                entry = _entry(fd, binding, source, FORWARD, day, verify_entry)
                if entry['source_previous_entry_digest'] != _daily_predecessor(fd, binding, source, day, verify_entry):
                    raise ValueError('Real delayed daily lineage differs')
                return read_one(FORWARD, entry)

            def verify_committed_entries(history_entries, daily_entries):
                """Check the exact sealed ledger references against current Data metadata, no body."""
                current_check()
                if not isinstance(history_entries, list) or not isinstance(daily_entries, list):
                    raise ValueError('Expected exact sealed real delayed Data references')
                if not history_entries and not daily_entries:
                    return
                if len(history_entries) != len(history):
                    raise ValueError('Sealed real delayed history does not cover the exact independent seed')
                calendar = meta['calendar']
                start = calendar.index(source['first_decision_day'])
                expected_days = calendar[start:start+len(daily_entries)]
                if len(expected_days) != len(daily_entries):
                    raise ValueError('Sealed real delayed daily references exceed authorized calendar')

                def match(claim, entry, *, daily, previous=None):
                    required = {'day', 'raw_source_version', 'published_entry_digest', 'packet_digest',
                                'received_at', 'read_at', 'actual_read_at', 'receipt_digest', 'readback_digest', 'provenance_digest'}
                    if daily:
                        required.add('source_previous_entry_digest')
                    if (not isinstance(claim, dict) or set(claim) != required
                            or any(claim[key] != entry[key] for key in ('day', 'published_entry_digest', 'packet_digest',
                                                                         'received_at', 'read_at', 'receipt_digest', 'readback_digest',
                                                                         'provenance_digest'))
                            or claim['raw_source_version'] != entry['source_version']):
                        raise ValueError('Sealed real delayed Data reference differs from published metadata')
                    if daily and (claim['source_previous_entry_digest'] != previous
                                  or entry['source_previous_entry_digest'] != previous):
                        raise ValueError('Sealed real delayed daily reference lineage differs')
                    actual_read = package_instant(claim['actual_read_at'], 'sealed actual packet read')
                    if not package_instant(entry['published_at'], 'immutable published time') <= actual_read <= _clock():
                        raise ValueError('Sealed real delayed actual read cannot precede immutable publication or follow now')
                    seen[entry['purpose'], entry['day']] = entry

                for claim, expected in zip(history_entries, history, strict=True):
                    entry = _entry(fd, binding, source, HISTORY, expected['day'], verify_entry)
                    if entry != expected:
                        raise ValueError('Independent real delayed history publication changed')
                    match(claim, entry, daily=False)
                previous = None
                for claim, day in zip(daily_entries, expected_days, strict=True):
                    if day >= _clock().date().isoformat():
                        raise ValueError('Sealed real delayed daily reference includes current or future body')
                    entry = _entry(fd, binding, source, FORWARD, day, verify_entry)
                    match(claim, entry, daily=True, previous=previous)
                    previous = entry['published_entry_digest']
                checkpoint()

            def commit():
                nonlocal attempted, committed
                if finalize is None or attempted:
                    raise ValueError('No unconsumed real delayed Data finalizer')
                checkpoint()
                attempted = True
                finalize()
                committed = True

            checkpoint.verify_committed_entries = verify_committed_entries
            checkpoint.read_seed_history = seed
            checkpoint.read_previous_daily = previous
            checkpoint.finalize = commit
            checkpoint()
            try:
                yield deepcopy(reference), checkpoint
            finally:
                live = False


def revoke_real_delayed_daily_series(roots, identity, approval, *, purpose, account_checkpoint, confirm):
    """Data operator withdrawal is independent of continued provider permission."""
    if confirm is not True or purpose not in _PURPOSES or not callable(account_checkpoint):
        raise ValueError('Explicit independent real delayed Data withdrawal required')
    _require_live_account(roots, identity, approval, account_checkpoint)
    binding = real_delayed_scope(roots, identity, approval, _clock())
    with observation_namespace(roots, namespace=_NS, write=True) as (fd, owner, current):
        source = read_observation(fd, _name(binding, 'source'))
        if owner != binding['owner'] or source.get('binding_digest') != digest(binding):
            raise ValueError('Real delayed withdrawal owner or source differs')
        _require_live_account(roots, identity, approval, account_checkpoint)
        current()
        publish_observation(fd, _name(binding, 'withdrawn', purpose), {'source_version': source['source_version'], 'purpose': purpose})
        return {'status': 'withdrawn', 'data_kind': 'real', 'actual_forward': False, 'purpose': purpose}


def prepare_named_real_delayed_daily_series(roots, release_id, candidate_id, *, account_id, receipt_id, confirm):
    """Data operator: register independent source metadata from current actual account custody."""
    from prajna_core.shadow.delayed_forward_owner import open_verified_real_delayed_account

    with open_verified_real_delayed_account(roots, release_id, candidate_id, account_id=account_id,
                                            receipt_id=receipt_id) as (identity, approval, checkpoint):
        return prepare_real_delayed_daily_series(roots, identity, approval, account_checkpoint=checkpoint, confirm=confirm)


def authorize_named_real_delayed_daily_series(roots, release_id, candidate_id, *, account_id, receipt_id, purpose,
                                              data_authorization_id, approved_by, expires_at, confirm):
    from prajna_core.shadow.delayed_forward_owner import open_verified_real_delayed_account

    with open_verified_real_delayed_account(roots, release_id, candidate_id, account_id=account_id,
                                            receipt_id=receipt_id) as (identity, approval, checkpoint):
        return authorize_real_delayed_daily_series(roots, identity, approval, purpose=purpose,
            data_authorization_id=data_authorization_id, approved_by=approved_by, expires_at=expires_at,
            account_checkpoint=checkpoint, confirm=confirm)


def publish_named_real_delayed_daily(roots, release_id, candidate_id, *, account_id, receipt_id, purpose, confirm):
    from prajna_core.shadow.delayed_forward_owner import open_verified_real_delayed_account

    with open_verified_real_delayed_account(roots, release_id, candidate_id, account_id=account_id,
                                            receipt_id=receipt_id) as (identity, approval, checkpoint):
        return publish_real_delayed_daily(roots, identity, approval, purpose=purpose,
                                          account_checkpoint=checkpoint, confirm=confirm)


def revoke_named_real_delayed_daily_series(roots, release_id, candidate_id, *, account_id, receipt_id, purpose, confirm):
    from prajna_core.shadow.delayed_forward_owner import open_verified_real_delayed_account

    with open_verified_real_delayed_account(roots, release_id, candidate_id, account_id=account_id,
                                            receipt_id=receipt_id) as (identity, approval, checkpoint):
        return revoke_real_delayed_daily_series(roots, identity, approval, purpose=purpose,
                                                account_checkpoint=checkpoint, confirm=confirm)
