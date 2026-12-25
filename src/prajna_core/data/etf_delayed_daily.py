"""Mode B: select one prior settled daily packet, without real-time assertions.

This is a narrow internal Data reader seam, not an entitlement issuer. The
registered reader must be bound to the independent current source lease and
verify immutable packet/receipt/readback custody. No real provider adopter is
installed here. No original Validation store, network or strict phase A path
is used by this module.
"""

import re
from copy import deepcopy
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

from prajna_core.contracts.schema import digest, session, sha256_text
from prajna_core.data.daily_package import daily_decimal, package_instant
from prajna_core.data.etf_events import validated_events

_SHANGHAI = ZoneInfo('Asia/Shanghai')
_ROLES = {'candidate', 'benchmark', 'buy_hold'}
_PACKET_FIELDS = {'session', 'source_version', 'price_basis', 'received_at', 'read_at', 'rows'}
_ROW_FIELDS = {'symbol', 'open', 'close', 'previous_close', 'status', 'opening_status', 'share_events'}


def delayed_daily_members(account_roles):
    if not isinstance(account_roles, dict) or set(account_roles) != _ROLES:
        raise ValueError('Expected exact original three forward account roles')
    result = set()
    for role in account_roles.values():
        values = role.get('members') if isinstance(role, dict) else None
        if (not isinstance(values, list) or not values
                or any(not isinstance(item, str) or (item != 'CASH' and not re.fullmatch(r'[0-9]{6}', item)) for item in values)
                or len(set(values)) != len(values)):
            raise ValueError('Expected exact canonical members of each account role')
        result.update(values)
    result.discard('CASH')
    if not result:
        raise ValueError('Expected original market members')
    return sorted(result)


def _checked_row(row, symbol, day, calendar):
    if not isinstance(row, dict) or set(row) != _ROW_FIELDS or row['symbol'] != symbol:
        raise ValueError('Settled daily row scope differs')
    if row['status'] not in ('normal', 'suspended', 'placeholder') or row['opening_status'] not in (
            'normal', 'suspended', 'unknown'):
        raise ValueError('Expected explicit daily status and independent opening coverage')
    for field in ('open', 'close', 'previous_close'):
        if row[field] is not None:
            daily_decimal(row[field], field)
    events = row['share_events']
    if events is not None:
        if (not isinstance(events, list) or len(events) > 1 or any(not isinstance(event, dict)
                or event.get('symbol') != symbol or event.get('effective_date') != day for event in events)
                or validated_events(events, [symbol], calendar) != events):
            raise ValueError('Unknown, conflicting or invalid share event coverage')
        if events and events[0]['full_day_halt'] and (row['status'] != 'suspended'
                or row['opening_status'] != 'suspended' or row['open'] is not None or row['close'] is not None):
            raise ValueError('Daily source conflicts with a confirmed share-event halt')
    if row['status'] == 'suspended' and (row['opening_status'] == 'normal'
            or row['open'] is not None or row['close'] is not None):
        raise ValueError('Full-day suspension contradicts daily prices or opening status')
    if row['status'] == 'placeholder' and row['opening_status'] == 'normal':
        raise ValueError('Placeholder cannot establish a normal opening')
    # Opening status is never derived from daily tradestatus, nor is any
    # late first-trade proxy silently converted into a true 09:30 fact.
    if row['share_events'] is None or row['previous_close'] is None:
        return False
    if row['status'] == 'suspended':
        return row['opening_status'] == 'suspended'  # complete halt evidence, not a price
    if row['status'] != 'normal' or row['opening_status'] == 'unknown' or row['close'] is None:
        return False
    return row['opening_status'] == 'suspended' or row['open'] is not None


def read_previous_daily(*, calendar, decision_day, checked_at, account_roles, source_version, read_registered_day):
    """Read exactly previous trading day and all three ledger members under a live lease.

    ``read_registered_day(day, members)`` is supplied only by an independently
    verified Data custody adapter. It returns one checked day with original
    source version and actual original receipt/readback times. This detached
    projection cannot authorize account activation, trading or provider access.
    """
    if (not isinstance(calendar, (list, tuple)) or not calendar
            or list(calendar) != sorted(set(session(day, 'registered trading date') for day in calendar))):
        raise ValueError('Expected ordered distinct authoritative trading sessions')
    decision_day = session(decision_day, 'decision day')
    if decision_day not in calendar or calendar.index(decision_day) == 0:
        raise ValueError('No exact previous trading session for the decision day')
    if (not isinstance(checked_at, datetime) or checked_at.utcoffset() is None
            or checked_at > datetime.now(UTC)):
        raise ValueError('Expected actual aware non-future daily check time')
    local = checked_at.astimezone(_SHANGHAI)
    if local.date().isoformat() != decision_day:
        raise ValueError('Decision session differs from actual Shanghai check date')
    previous = calendar[calendar.index(decision_day) - 1]
    members = delayed_daily_members(account_roles)
    sha256_text(source_version, 'exact registered daily source version')
    # Before any requested-body access, reject invalid dates and scope. Never
    # use the current day or future day as a daily source; never scan a prefix.
    body = deepcopy(read_registered_day(previous, members.copy()))
    return checked_settled_daily_packet(body, day=previous, source_version=source_version,
                                        calendar=calendar, members=members, checked_at=local)


def checked_settled_daily_packet(body, *, day, source_version, calendar, members, checked_at):
    """Checked daily shape under a prior independent Data lease; not an authorization."""
    local = checked_at.astimezone(_SHANGHAI)
    previous = session(day, 'settled daily session')
    if previous not in calendar or previous >= local.date().isoformat():
        raise ValueError('Only settled daily sessions before Shanghai today')
    if (not isinstance(body, dict) or set(body) != _PACKET_FIELDS
            or body['session'] != previous or body['source_version'] != source_version
            or body['price_basis'] != 'unadjusted'):
        raise ValueError('Daily source session, version or raw price basis differs')
    received, read = (package_instant(body[key], key) for key in ('received_at', 'read_at'))
    # Historical BaoStock ingestion already refuses today or future dates.
    # Preserve that restriction even for a cached prior-session packet.
    if not (previous < received.date().isoformat() and received <= read <= local):
        raise ValueError('Settled daily receipt and actual readback chronology differs')
    rows = body['rows']
    if not isinstance(rows, dict) or set(rows) != set(members):
        raise ValueError('Daily member coverage must match original three-account union')
    incomplete = [symbol for symbol in members if not _checked_row(rows[symbol], symbol, previous, calendar)]
    cutoff = datetime.combine(local.date(), time(9, 10), _SHANGHAI)
    return {'previous_day': previous, 'decision_day': local.date().isoformat(), 'source_version': source_version,
            'received_at': body['received_at'], 'read_at': body['read_at'], 'members': members, 'rows': rows,
            'packet_digest': digest(body), 'can_lock_today': not incomplete and local < cutoff,
            'incomplete_members': incomplete, 'actual_forward': False, 'data_mode': 'delayed_daily_open_proxy'}
