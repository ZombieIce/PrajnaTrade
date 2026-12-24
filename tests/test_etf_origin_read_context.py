"""A locked run binds expected roots, not an authorization or a live inode."""
import json
import os

import pytest

from prajna_core.workspace import setup
from prajna_core.workspace.roots import WorkspaceRoots


def _managed(tmp_path):
    root = tmp_path / "invented"
    r = WorkspaceRoots(root, root / "PrajnaTrade", root / "PrajnaStrategies", root / "PrajnaData", root / ".venv")
    for path in (r.state_path.parent, r.strategies, r.platform, r.environment, r.data):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    r.state_path.write_text(json.dumps({"schema_version": 1, "roots": r.to_json(), "repository": "invented",
        "revision": "0" * 40, "installation": {"roots_sha256": setup._roots_hash(r)}}))
    return r


def test_managed_owner_sample_is_fresh_and_parses_state_only_once(tmp_path, monkeypatch):
    r = _managed(tmp_path)
    reference = setup.owner_workspace_reference(r)
    reads = []
    read = setup.read_workspace_state

    def counted(path):
        reads.append(path)
        return read(path)

    from prajna_core.workspace.setup import RunWorkspaceBinding

    bound = RunWorkspaceBinding(r)
    monkeypatch.setattr(setup, "read_workspace_state", counted)
    for i in range(2):
        assert bound.current_owner() == reference
        assert len(reads) == i + 1
    raw = r.state_path.read_bytes()
    st = r.state_path.stat()
    r.state_path.write_bytes(raw.replace(b"PrajnaData", b"PrajnaDatz"))
    os.utime(r.state_path, ns=(st.st_atime_ns, st.st_mtime_ns))
    with pytest.raises(ValueError):
        bound.current_owner()


def test_root_identity_is_observed_again_after_directory_replacement(tmp_path):
    from prajna_core.workspace.setup import RunWorkspaceBinding

    roots = _managed(tmp_path)
    bound = RunWorkspaceBinding(roots)
    before = bound.current_owner()
    original = tmp_path / "old"
    roots.root.rename(original)
    _managed(tmp_path)
    assert bound.current_owner() != before


def invented_scope(tmp_path):
    from prajna_core.contracts.data import DateRange
    from prajna_core.contracts.schema import canonical_json
    from prajna_core.data import etf_personal_dataset as etf

    roots = _managed(tmp_path)
    lake = roots.data / "market_data"
    lake.mkdir(mode=0o700)
    request = etf._DatasetIntake(roots, "invented", setup.owner_workspace_reference(roots), etf._lake_identity(roots),
                                 ("510300",), DateRange("2024-01-02", "2024-01-03"), "synthetic", "invented")
    path = etf._local_origin(request)
    path.parent.mkdir(mode=0o700)
    expected = {**request.origin(), "withdrawals": [], "freeze": None}
    path.write_text(canonical_json(expected))
    return request, expected


def test_run_and_original_observe_same_invented_origin_and_refuse_its_replacement(tmp_path, monkeypatch):
    from prajna_core.data import etf_personal_dataset as etf

    request, expected = invented_scope(tmp_path)
    roots = request.roots
    lake = roots.data / "market_data"
    context = etf._RunReadContext(setup.RunWorkspaceBinding(roots), b"")
    observed = []
    placement = setup._validate_placement

    def counted(*args, **kwargs):
        observed.append(1)
        return placement(*args, **kwargs)

    monkeypatch.setattr(setup, "_validate_placement", counted)
    assert etf._check_origin(request) == expected and len(observed) == 2
    assert etf._check_origin(request, context) == expected and len(observed) == 3
    (roots.state_path.parent / "etf-research").mkdir()
    for binding in (None, context):
        with pytest.raises(ValueError):
            etf._check_origin(request, binding)
    (roots.state_path.parent / "etf-research").rmdir()
    lake.rename(roots.data / "retained-market")
    lake.mkdir(mode=0o700)
    for binding in (None, context):
        with pytest.raises(ValueError):
            etf._check_origin(request, binding)


def test_each_checkpoint_reopens_immutable_source_and_keeps_existing_json_semantics(tmp_path):
    from prajna_core.contracts.schema import canonical_json, digest
    from prajna_core.data import etf_personal_dataset as etf

    request, _ = invented_scope(tmp_path)
    body = {"dataset": "invented", "kind": "synthetic"}
    raw = (canonical_json(body) + "\n").encode("ascii")
    key = digest(body)
    path = etf._source_path(request, key)
    path.write_bytes(raw)
    run = etf._RunReadContext(setup.RunWorkspaceBinding(request.roots), raw)
    source = etf._PinnedSource(request, key, body, {}, {}, {}, None, run)
    view = etf.PersonalDatasetView(source, {}, {}, [True])
    view.checkpoint()
    path.write_text(json.dumps(body, indent=2))
    view.checkpoint()  # Same body, distinct serialization.
    old = path.stat()
    path.write_bytes(path.read_bytes().replace(b"invented", b"modified"))
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    with pytest.raises(ValueError, match="source changed"):
        view.checkpoint()
