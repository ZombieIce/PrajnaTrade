"""Fixed invented single-day SDK capture for the explicit synthetic raw→B rehearsal only."""
from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256

from prajna_core.adapters.baostock_daily import COLUMNS
from prajna_core.contracts.schema import canonical_json, digest

RECIPE = 'daily-delayed-raw-drill-v1'
ORIGINAL_TWELVE = ('159980', '159981', '159985', '510360', '510880', '511010',
                   '511260', '512100', '513300', '513500', '513520', '518880')


def fixed_raw_capture(day, members):
    if tuple(members) != ORIGINAL_TWELVE:
        raise ValueError('Fixed raw drill requires exact original twelve ETF members')
    def table(role, rows):
        return {'fields': COLUMNS[role].split(','), 'error_code': '0', 'rows': rows}
    codes = [('sz.' if code[0] == '1' else 'sh.')+code for code in members]
    variants = {0: '11', 1: '9', 7: '12'}
    bars = {}
    for index, code in enumerate(codes):
        close = variants.get(index, '10')
        high, low = max(Decimal('10'), Decimal(close)), min(Decimal('10'), Decimal(close))
        amount = format(Decimal(close)*100, 'f')
        bars[code] = table('etf', [[day, code, '10', format(high,'f'), format(low,'f'), close, '10', '100', amount, '3', '1']])
    return canonical_json({'calendar': table('calendar', [[day, '1']]),
        'directory': {code:table('directory', [[code, 'invented', '1990-01-01', '', '5', '1']]) for code in codes},
        'bars': bars}).encode('ascii')


def _expected(scope, plan):
    if (scope.get('fixture_recipe') != RECIPE or scope['data_kind'] != 'synthetic' or plan['data_kind'] != 'synthetic'
            or plan['source'] != 'synthetic-baostock-sdk'):
        raise ValueError('Fixed raw drill cannot grant actual provider rights')
    raw = fixed_raw_capture(scope['session'], scope['symbols'])
    if sha256(raw).hexdigest() != plan['fixture_sha256']:
        raise ValueError('Fixed raw drill capture does not match the registered invented recipe')
    return raw


@contextmanager
def fixed_raw_entitlement(roots, scope, plan):
    _expected(scope, plan)
    permission = {'scope_digest': digest(scope), 'data_kind': 'synthetic',
                  'provider_reference_digest': digest([RECIPE, 'invented_only']),
                  'permission_digest': digest([RECIPE, scope, plan['fixture_sha256']]),
                  'permission_expires_at': '2099-12-31T00:00:00+08:00', 'license_reference': 'fixture-v1'}
    yield permission, lambda: _expected(scope, plan)


@contextmanager
def fixed_raw_provenance(roots, scope, plan, permission):
    expected = _expected(scope, plan)
    count = 1+2*len(scope['symbols'])

    def proof(started, received):
        return digest([RECIPE, scope, plan['fixture_sha256'], count, started, received])

    def verify_transfer(actual_plan, raw, requests, started, received):
        if actual_plan != plan or raw != expected or requests != count:
            raise ValueError('Fixed raw drill transfer differs from invented source')
        return proof(started, received)

    def verify_retained(receipt):
        if (receipt['capture']['sha256'] != plan['fixture_sha256'] or receipt['request_count'] != count
                or receipt['transfer_provenance_digest'] != proof(receipt['request_started_at'], receipt['received_at'])):
            raise ValueError('Fixed raw drill receipt differs from invented source')

    yield verify_transfer, verify_retained, lambda: _expected(scope, plan)


def collect_fixed_raw(report):
    scope, plan = report['raw_scope'], report['plan']
    raw = _expected(scope, plan)
    return raw, 1+2*len(scope['symbols']), None
