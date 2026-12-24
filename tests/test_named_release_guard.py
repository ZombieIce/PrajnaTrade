"""Local owner-controlled lease serialization, without any market payload."""
from threading import Event, Thread

import pytest

from prajna_core.governance.release_lock import named_release_guard


def test_release_revocation_writer_waits_for_short_read_lease(tmp_path):
    root = tmp_path / "trusted_store"
    root.mkdir(mode=0o700)
    entered, finished = Event(), Event()

    def revoke():
        entered.set()
        with named_release_guard(root, exclusive=True):
            finished.set()

    with named_release_guard(root):
        thread = Thread(target=revoke)
        thread.start()
        assert entered.wait(1)
        assert not finished.wait(0.1)
    assert finished.wait(1)
    thread.join(timeout=1)
    assert not thread.is_alive()
    assert list(root.iterdir()) == []  # no creation on release inspection


@pytest.mark.parametrize("mode", ("ordinary", "personal_validation", "personal_real_market_simulation"))
def test_active_same_thread_lease_scope_and_expiration(tmp_path, mode):
    """Unit seam: an invented tuple tests private context behavior, not admission."""
    from contextvars import copy_context
    from threading import get_ident
    from types import SimpleNamespace

    from prajna_core.governance import named_validation as named

    other_path = tmp_path / "other"
    other_path.mkdir()
    roots = SimpleNamespace(root=tmp_path, to_json=lambda: {"root": str(tmp_path)})
    other = SimpleNamespace(root=other_path, to_json=lambda: {"root": str(other_path)})
    kind = "real" if mode == "personal_real_market_simulation" else "synthetic"
    validation_mode = "personal_validation" if kind == "real" else mode
    release = SimpleNamespace(release_id="invented-not-a-release", data_kind=kind)
    bundle = {"test": [], "candidate": {"execution_rules": {"validation_mode": validation_mode},
              "runtime_identity": {"engine": "prajna-named-etf-validation-v1", "data_kind": kind,
                                   "historical_runtime_status": "unknown",
                                   "execution_provenance": "current_managed_installation_only"}}}
    report = {"status": "invented"}
    calls = []
    live = [True]

    def checkpoint():
        if not live[0]:
            raise ValueError("Expired test lease")
        calls.append("current")

    token = named._ACTIVE_NAMED_RELEASE.set((named._lease_roots(roots), get_ident(), release, bundle, report, checkpoint))
    try:
        read = named._current_named_lease(roots, release.release_id, mode)
        assert read[0] == release and calls == ["current"]
        read[1]["test"].append("cannot mutate held snapshot")
        assert bundle["test"] == []
        with pytest.raises(ValueError, match="different Validation mode"):
            named._current_named_lease(roots, release.release_id, "ordinary" if mode == "personal_validation" else "personal_validation")
        with pytest.raises(ValueError, match="another owner"):
            named._current_named_lease(other, release.release_id, mode)
        with pytest.raises(ValueError, match="another owner"):
            named._current_named_lease(roots, "wrong", mode)
        ctx = copy_context()
        denied = Event()

        def other_thread():
            try:
                ctx.run(named._current_named_lease, roots, release.release_id, mode)
            except ValueError:
                denied.set()

        thread = Thread(target=other_thread)
        thread.start()
        assert denied.wait(1)
        thread.join(timeout=1)
        with pytest.raises(ValueError, match="already holds"):
            with named.open_named_release_lease(roots, release.release_id, "0" * 64):
                pass
        live[0] = False
        with pytest.raises(ValueError, match="Expired"):
            named._current_named_lease(roots, release.release_id, mode)
    finally:
        named._ACTIVE_NAMED_RELEASE.reset(token)
    assert named._current_named_lease(roots, release.release_id, mode) is None
