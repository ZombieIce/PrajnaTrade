"""The loopback page and the research assistant share one owner-local collection."""

import json
from argparse import Namespace
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from test_v2_factor_fixed import record_workspace

from prajna_core.factor import etf_multi_board, etf_multi_collection, fixed
from prajna_core.workspace.roots import resolve_workspace
from prajna_core.workspace.setup import owner_workspace_reference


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
            server.shutdown()
            server.server_close()
            thread.join()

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


def test_group_choices_are_readable_and_do_not_merge_sources():
    common = {"data_kind": "synthetic", "version_id": "a" * 64, "frozen_id": "b" * 64,
              "build_id": "d" * 64, "dev_snapshot_id": "e" * 64,
              "name": "same", "selection": {"symbols": ["513300"], "start": "2024-01-01", "end": "2024-02-01"}}
    first = {**common, "receipt_id": "1" * 64}
    second = {**common, "receipt_id": "2" * 64, "frozen_id": "c" * 64,
              "selection": {**common["selection"], "symbols": ["518880"]}}
    groups = etf_multi_board.dataset_groups([first, second])
    assert len(groups) == 2
    assert set(tuple(group["receipts"]) for group in groups.values()) == {(first["receipt_id"],), (second["receipt_id"],)}
    page = etf_multi_board.dataset_chooser(groups)
    assert "same" in page and "513300" in page and "518880" in page and "2024-01-01" in page
    assert "合成" in page and "aaaa" in page and "bbbb" in page and "cccc" in page
    assert all(path in page for path in groups)
    third = {**first, "receipt_id": "3" * 64, "build_id": "f" * 64}
    sibling_groups = etf_multi_board.dataset_groups([first, third])
    assert len(sibling_groups) == 2  # Same version, dates, name and freeze are not enough.
    assert "dddd" in etf_multi_board.dataset_chooser(sibling_groups)
    assert "ffff" in etf_multi_board.dataset_chooser(sibling_groups)
    with pytest.raises(ValueError, match="same frozen source"):
        etf_multi_board.render_reports([first, third])
