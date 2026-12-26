"""Detached invented provider-right shape, actual independent persisted attempt, no actual transport."""
import os
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Thread

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_delayed_raw_daily as data
from prajna_core.data.etf_delayed_raw_attempt import (
    hold_real_raw_attempt,
    require_live_real_raw_attempt,
)
from prajna_core.data.etf_shadow_observation_store import observation_namespace

MEMBERS = ['159980','159981','159985','510360','510880','511010','511260','512100','513300','513500','513520','518880']


@pytest.mark.parametrize('crash_before_consume', [False, True])
def test_real_raw_transport_requires_one_live_persisted_owner_attempt_and_cleans_after_failure(tmp_path, isolated_market_roots, monkeypatch, crash_before_consume):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    root = tmp_path/'PrajnaData'
    root.mkdir(mode=0o700)
    (root/'trusted_store').mkdir(mode=0o700)
    roots = resolve_workspace(tmp_path)
    options = {'day':'2025-03-21','symbols':MEMBERS}
    report = data.preview_delayed_raw_daily(roots, **options)
    scope, plan = report['raw_scope'], report['plan']
    expires = (datetime.now(UTC)+timedelta(hours=1)).isoformat()
    permission = {'scope_digest':digest(scope),'data_kind':'real','provider_reference_digest':digest('invented provider right'),
                  'permission_digest':digest('invented independent permission'),'permission_expires_at':expires,
                  'license_reference':'invented-real-shape-only'}
    state = {'calls':0,'thread_refused':False}

    @contextmanager
    def entitlement(*_):
        yield permission, lambda:None

    @contextmanager
    def provenance(*_):
        yield lambda *_:pytest.fail('no original transfer'),lambda *_:pytest.fail('no original receipt'),lambda:None

    monkeypatch.setattr(data,'_open_provider_entitlement',entitlement)
    monkeypatch.setattr(data,'_open_provider_provenance',provenance)
    grant = data.authorize_delayed_raw_daily(roots, **options, authorization_id='invented-once', approved_by='invented owner',
        expires_at=expires,confirm_plan_id=report['plan_id'])
    with pytest.raises(ValueError,match='No current matching'):
        require_live_real_raw_attempt(roots,scope,plan,permission,consume=True)

    def collect(actual_roots, actual_report):
        state['calls'] += 1
        assert actual_roots==roots and actual_report['plan']==plan
        if crash_before_consume:
            return None  # durable attempt exists, but collector never consumed it
        refs = require_live_real_raw_attempt(roots,scope,plan,permission,consume=True)
        assert refs['grant_digest']==digest(grant) and len(refs['attempt_digest'])==64
        assert require_live_real_raw_attempt(roots,scope,plan,permission)==refs
        with pytest.raises(ValueError,match='No current matching'):
            require_live_real_raw_attempt(roots,scope,plan,permission,consume=True)
        with pytest.raises(ValueError,match='No current matching'):
            require_live_real_raw_attempt(roots,{**scope,'session':'2025-03-20'},plan,permission)

        def other_thread():
            try:
                require_live_real_raw_attempt(roots,scope,plan,permission)
            except ValueError:
                state['thread_refused']=True
        thread=Thread(target=other_thread)
        thread.start()
        thread.join()
        return None  # no underlying transport, no raw packet/receipt

    monkeypatch.setattr(data,'_collect_raw',collect)
    with pytest.raises(ValueError,match='transfer incomplete'):
        data.update_delayed_raw_daily(roots,**options,authorization_id='invented-once')
    assert state=={'calls':1,'thread_refused':not crash_before_consume}
    with pytest.raises(ValueError,match='No current matching'):
        require_live_real_raw_attempt(roots,scope,plan,permission,consume=True)
    with observation_namespace(roots, namespace=data._NAMESPACE, write=True) as (fd,_,_):
        with pytest.raises(ValueError,match='already exists' if crash_before_consume else 'already consumed'):
            with hold_real_raw_attempt(roots,scope,plan,permission,fd,lambda:None):
                pass
    if crash_before_consume:
        # Independent old failure probe: a bare directory FD, no flock and
        # a fake checkpoint still cannot reopen the orphaned durable attempt.
        fd = os.open(roots.data/'trusted_store'/data._NAMESPACE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with pytest.raises(ValueError,match='already exists'):
                with hold_real_raw_attempt(roots,scope,plan,permission,fd,lambda:None):
                    pytest.fail('Orphan attempt must not reacquire collector authority')
        finally:
            os.close(fd)
    with pytest.raises(ValueError,match='no automatic retry'):
        data.update_delayed_raw_daily(roots,**options,authorization_id='invented-once')
    assert state['calls']==1
