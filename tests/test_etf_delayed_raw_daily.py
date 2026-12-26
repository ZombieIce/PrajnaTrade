"""One independent invented SDK day; never a provider or named economic account."""
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from prajna_core.adapters.baostock_daily import COLUMNS
from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data import etf_delayed_raw_daily as data
from prajna_core.data.etf_delayed_raw_provider import RealRawProviderUnavailable

MEMBERS = ['159980', '159981', '159985', '510360', '510880', '511010', '511260', '512100', '513300', '513500', '513520', '518880']
DAY = '2025-03-21'


def invented_capture():
    def table(role, rows):
        return {'fields':COLUMNS[role].split(','),'error_code':'0','rows':rows}
    codes = [('sz.' if symbol.startswith('1') else 'sh.')+symbol for symbol in MEMBERS]
    return canonical_json({'calendar':table('calendar',[[DAY,'1']]),
        'directory':{code:table('directory',[[code,'invented','2020-01-01','','5','1']]) for code in codes},
        'bars':{code:table('etf',[[DAY,code,'10','10','10','10','10','100','1000','3','1']]) for code in codes}}).encode('ascii')


def test_independent_raw_prepare_verify_repeat_withdraw_and_default_hold(tmp_path, isolated_market_roots, monkeypatch):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    root = tmp_path/'PrajnaData'
    root.mkdir(mode=0o700)
    (root/'trusted_store').mkdir(mode=0o700)
    roots = resolve_workspace(tmp_path)
    raw = invented_capture()
    raw_hash = sha256(raw).hexdigest()
    expires = (datetime.now(UTC)+timedelta(hours=1)).isoformat()
    state = {'transport':0,'metadata_checks':0,'active':True}

    def collected(actual_roots, report):
        assert actual_roots == roots and report['data_kind']=='synthetic'
        assert report['estimate']['attempt_limit']==1 and report['estimate']['queries']==25
        state['transport']+=1
        return raw,25,None

    # Only this explicit invented adapter can return bytes in the test.
    monkeypatch.setattr(data,'_collect_raw',collected)
    with pytest.raises(ValueError):
        data.preview_delayed_raw_daily(roots,day=data._clock().date().isoformat(),symbols=MEMBERS)
    real = data.preview_delayed_raw_daily(roots,day=DAY,symbols=MEMBERS)
    with pytest.raises(RealRawProviderUnavailable,match='Real raw HOLD: .*verifier not installed'):
        data.authorize_delayed_raw_daily(roots,day=DAY,symbols=MEMBERS,authorization_id='real-not-authorized',
            approved_by='not actually approved',expires_at=expires,confirm_plan_id=real['plan_id'])
    assert state['transport']==0

    def current():
        if not state['active']:
            raise ValueError('invented supplier right withdrawn')
        state['metadata_checks']+=1

    @contextmanager
    def entitlement(actual_roots,scope,plan):
        assert actual_roots==roots and scope['data_kind']==plan['data_kind']=='synthetic'
        current()
        yield {'scope_digest':digest(scope),'data_kind':'synthetic','provider_reference_digest':digest('invented provider'),
               'permission_digest':digest('invented local permission'),'permission_expires_at':expires,
               'license_reference':'fixture-v1'},current

    monkeypatch.setattr(data,'_open_provider_entitlement',entitlement)
    options = {'day':DAY,'symbols':MEMBERS,'synthetic_capture_sha256':raw_hash}
    preview = data.preview_delayed_raw_daily(roots,**options)
    auth = {'authorization_id':'invented-raw-only','approved_by':'invented operator','expires_at':expires,
            'confirm_plan_id':preview['plan_id']}
    with pytest.raises(ValueError,match='provider transfer provenance'):
        data.authorize_delayed_raw_daily(roots,**options,**auth)
    assert state['transport']==0

    proof = digest(['invented transfer',raw_hash,25])

    def verify_transfer(plan,received,count,started_at,received_at):
        current()
        assert plan == preview['plan'] and received == raw and count==25
        assert datetime.fromisoformat(started_at)<=datetime.fromisoformat(received_at)
        return proof

    def verify_retained(receipt):
        current()
        assert receipt['transfer_provenance_digest']==proof and receipt['capture']['sha256']==raw_hash

    @contextmanager
    def provenance(actual_roots,scope,plan,permission):
        assert actual_roots==roots and scope['data_kind']==permission['data_kind']=='synthetic'
        current()
        yield verify_transfer,verify_retained,current

    monkeypatch.setattr(data,'_open_provider_provenance',provenance)
    with pytest.raises(ValueError):
        data.update_delayed_raw_daily(roots,**options,authorization_id=auth['authorization_id'])
    grant = data.authorize_delayed_raw_daily(roots,**options,**auth)
    assert grant['data_kind']=='synthetic' and state['transport']==0
    receipt = data.update_delayed_raw_daily(roots,**options,authorization_id=auth['authorization_id'])
    assert receipt['raw_status']=='raw_ready' and receipt['incomplete_members']==[]
    assert receipt['b_ready'] is receipt['actual_forward'] is receipt['shadow_eligible'] is False
    assert 'independent_opening_status' in receipt['b_missing'] and 'independent_share_event_coverage' in receipt['b_missing']
    assert receipt['symbols']==MEMBERS and receipt['capture']['sha256']==raw_hash and receipt['request_count']==25
    assert receipt['new_upstream_requests']==0 and receipt['new_simulated_queries']==25 and state['transport']==1
    assert receipt['request_count_basis']=='invented_simulated'
    assert receipt['per_symbol_query_times']=='unknown' and receipt['clock_basis']=='actual_host_verified_whole_transfer'
    assert datetime.fromisoformat(receipt['request_started_at'])<=datetime.fromisoformat(receipt['received_at'])<=datetime.fromisoformat(receipt['first_verified_readback_at'])
    repeated = data.update_delayed_raw_daily(roots,**options,authorization_id=auth['authorization_id'],read_only=True)
    assert repeated['receipt_digest']==receipt['receipt_digest'] and repeated['first_verified_readback_at']==receipt['first_verified_readback_at']
    assert repeated['new_upstream_requests']==0 and state['transport']==1
    # A different raw scope cannot reuse the exact one-day approval.
    with pytest.raises(ValueError):
        data.update_delayed_raw_daily(roots,day=DAY,symbols=MEMBERS[:-1],synthetic_capture_sha256=raw_hash,
                                      authorization_id=auth['authorization_id'])
    assert state['transport']==1
    assert not (root/'market_data').exists()  # This stage never creates or opens the old history lake.
    # Published original physical pin blocks same-content replacement pre-body.
    original = root/'trusted_store'/data._NAMESPACE/('capture-'+raw_hash+'.bin')
    replacement = original.with_name('replacement.bin')
    replacement.write_bytes(raw)
    replacement.chmod(0o600)
    replacement.replace(original)
    with pytest.raises(ValueError,match='publication pin differs before body'):
        data.update_delayed_raw_daily(roots,**options,authorization_id=auth['authorization_id'],read_only=True)
    assert state['transport']==1
    data.revoke_delayed_raw_daily(roots,**options,authorization_id=auth['authorization_id'],confirm=True)
    with pytest.raises(ValueError,match='withdrawn'):
        data.update_delayed_raw_daily(roots,**options,authorization_id=auth['authorization_id'])
    assert state['transport']==1


def test_raw_metadata_exclusive_link_and_write_descriptor_pin_and_no_readonly_creation(tmp_path, isolated_market_roots, monkeypatch):
    import os

    from test_v2_factor_fixed import record_workspace

    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    root = tmp_path/'PrajnaData'
    root.mkdir(mode=0o700)
    (root/'trusted_store').mkdir(mode=0o700)
    roots = resolve_workspace(tmp_path)
    invented = invented_capture()
    options = {'day':DAY,'symbols':MEMBERS,'synthetic_capture_sha256':sha256(invented).hexdigest()}
    expires = (datetime.now(UTC)+timedelta(hours=1)).isoformat()

    @contextmanager
    def entitlement(actual_roots,scope,plan):
        assert actual_roots==roots and scope['data_kind']==plan['data_kind']=='synthetic'
        yield {'scope_digest':digest(scope),'data_kind':'synthetic','provider_reference_digest':digest('invented'),
               'permission_digest':digest('invented right'),'permission_expires_at':expires,
               'license_reference':'fixture-v1'},lambda:None

    @contextmanager
    def provenance(*_):
        yield lambda *_:pytest.fail('unapproved transfer'),lambda *_:pytest.fail('unapproved body'),lambda:None

    monkeypatch.setattr(data,'_open_provider_entitlement',entitlement)
    monkeypatch.setattr(data,'_open_provider_provenance',provenance)
    with pytest.raises((OSError,ValueError)):
        data.update_delayed_raw_daily(roots,**options,authorization_id='missing',read_only=True)
    directory = root/'trusted_store'/data._NAMESPACE
    assert not directory.exists()
    directory.mkdir(mode=0o700)
    fd = os.open(directory,os.O_RDONLY|os.O_DIRECTORY)
    original_link = os.link
    try:
        sentinel = b'external metadata sentinel'

        def preplaced(temp,name,**kwargs):
            external = directory/name
            external.write_bytes(sentinel)
            external.chmod(0o600)
            return original_link(temp,name,**kwargs)

        monkeypatch.setattr(data.os,'link',preplaced)
        with pytest.raises(ValueError,match='no overwrite'):
            data._publish_meta(fd,'metadata.json',{'invented':True},lambda:None)
        assert (directory/'metadata.json').read_bytes()==sentinel
        same = b'exact invented raw body'
        name = data._bytes_name('capture',sha256(same).hexdigest())

        def replace_linked(temp,target,**kwargs):
            result = original_link(temp,target,**kwargs)
            replacement = directory/'replacement.bin'
            replacement.write_bytes(same)
            replacement.chmod(0o600)
            replacement.replace(directory/target)
            return result

        monkeypatch.setattr(data.os,'link',replace_linked)
        with pytest.raises(ValueError):
            data._write_bytes(fd,'capture',same,lambda:None)
        assert (directory/name).read_bytes()==same  # foreign same-content inode retained, never adopted/deleted
        assert (directory/'metadata.json').read_bytes()==sentinel
    finally:
        os.close(fd)
