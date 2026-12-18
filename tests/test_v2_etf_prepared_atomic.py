"""Race at the filesystem link boundary of the private preparation witness."""

import os

import pytest

from prajna_core.data.etf_prepared import _seal_ready  # noqa: PLC2701


def test_prepared_readiness_never_replaces_an_existing_marker(tmp_path, monkeypatch):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    ready = directory / "test.ready"
    link = os.link

    def competitor(*args, **kwargs):
        ready.write_bytes(b"unchanged independently published marker")
        return link(*args, **kwargs)

    monkeypatch.setattr(os, "link", competitor)
    with pytest.raises(FileExistsError):
        _seal_ready(ready, {"owner": "fixture"}, b"fixture data", lambda: None)
    assert ready.read_bytes() == b"unchanged independently published marker"
    assert list(directory.iterdir()) == [ready]
