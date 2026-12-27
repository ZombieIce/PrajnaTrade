"""The loopback page and the research assistant share one owner-local collection."""

from argparse import Namespace
import json
from threading import Thread
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import pytest

from prajna_core.factor import etf_multi_board, etf_multi_collection, fixed
from prajna_core.workspace.roots import resolve_workspace
from prajna_core.workspace.setup import owner_workspace_reference
from test_v2_factor_fixed import record_workspace


@pytest.mark.isolation
def test_owner_collection_horizon_persists_after_service_restart(tmp_path):
    record_workspace(tmp_path)
    roots = resolve_workspace(tmp_path)
    body = {"schema":"etf-multi-report-v1", "workspace_ref":owner_workspace_reference(roots),
            "data_kind":"synthetic", "study_id":"synthetic", "factor":"etf_momentum", "parameters":{"days":20}, "factor_version":"f"*64,
            "version_id":"v", "frozen_id":"f", "selection":{"symbols":["513300"]},
            "windows":[1,5,20], "status":"computed", "coverage":{}, "horizons":[]}
    from prajna_core.factor.storage import study_archive
    study_archive(roots, create=True)
    key = fixed.record(roots, "etf_multi_receipts", body)
    selected = {**body, "receipt_id":key}
    page = tmp_path/"test-view.html"
    page.write_text('<script id="report" type="application/json">'+json.dumps(
        [{k:selected[k] for k in (*etf_multi_board._VIEW_KEYS,*etf_multi_board._VIEW_OPTIONAL) if k in selected}])+'</script><script>'
        'const token="__PRAJNA_COLLECTION_TOKEN__"</script>')
    checked = etf_multi_board.checked_page(roots,page,[key])
    with pytest.raises((ValueError, OSError)):
        etf_multi_board.checked_page(roots,page,["a"*64])

    def operate(**kw):
        return etf_multi_collection.operate(roots, Namespace(**kw))

    def session(action):
        server,address = etf_multi_board.local_server(roots,checked,[key])
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            base="http://"+address
            with urlopen(base+"/") as r:
                token=r.read().decode().split('const token="')[1].split('"')[0]
            def query(body=None, *, origin=base, use_token=True):
                headers={"X-Board":token} if use_token else {}
                if body is not None:
                    headers.update({"Origin":origin,"Content-Type":"application/json"})
                request=Request(base+"/collection", data=None if body is None else json.dumps(body).encode(), headers=headers)
                with urlopen(request) as result:
                    return json.load(result)
            action(query)
        finally:
            server.shutdown(); server.server_close(); thread.join()

    def first(query):
        with pytest.raises(HTTPError) as exc:
            query({"action":"save","receipt":key,"horizon":5},origin="http://untrusted.example")
        assert exc.value.code==403
        with pytest.raises(HTTPError):
            query({"action":"save","receipt":"a"*64,"horizon":5})
        assert not query()["entries"]
        assert query({"action":"save","receipt":key,"horizon":5})["entries"][0]["favorite_horizon"]==5
        assert query({"action":"rate","receipt":key,"evaluation":"observing","reason":"synthetic test"})["entries"][0]["favorite"]
    session(first)
    ans=operate(collection_action="list")["entries"][0]
    assert ans["favorite"] and ans["evaluation"]=="observing" and ans["favorite_horizon"]==5

    def second(query):
        entry=query()["entries"][0]
        assert entry["favorite"] and entry["favorite_horizon"]==5
        result=query({"action":"remove","receipt":key})["entries"][0]
        assert not result["favorite"] and result["evaluation"]=="observing"
    session(second)
    assert not operate(collection_action="list")["entries"][0]["favorite"]
    assert fixed.lookup(roots,"etf_multi_receipts",key)==body
