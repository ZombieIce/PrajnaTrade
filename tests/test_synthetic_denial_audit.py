"""Fast contract checks for the test-only file audit installed in synthetic CLI subprocesses."""

import os
import sys
from types import SimpleNamespace

import pytest
from test_v2_etf_research_bridge import DENIED_ACCESS_AUDIT


@pytest.fixture
def auditor(tmp_path):
    hooks = []
    env = {"PRAJNA_TEST_DENIAL_LAKE": str(tmp_path)}

    def stop(code):
        raise SystemExit(code)

    api = SimpleNamespace(environ=env, fsdecode=os.fsdecode, _exit=stop,
                          **{k: getattr(os, k) for k in ("O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC")})
    exec(DENIED_ACCESS_AUDIT, {"os": api, "sys": SimpleNamespace(addaudithook=hooks.append, stderr=sys.stderr)})

    def check(path, flags=os.O_RDONLY):
        hooks[0]("open", (str(path), None, flags))

    return env, check


def test_unchanged_permission_text_is_parsed_once(auditor, tmp_path):
    env, check = auditor
    split_calls = []

    class Measured(str):
        def split(self, *args):
            split_calls.append(None)
            return super().split(*args)

    env["PRAJNA_TEST_ALLOWED_PARTITIONS"] = Measured("aa,bb")
    for name in ("aa", "bb", "aa"):
        check(tmp_path / "daily_parquet" / name)
    assert len(split_calls) == 1


@pytest.mark.parametrize(("setting", "directory", "flags"), [
    ("PRAJNA_TEST_ALLOWED_PARTITIONS", "daily_parquet", os.O_RDONLY),
    ("PRAJNA_TEST_ALLOWED_REFERENCES", "daily_projections", os.O_RDONLY),
    ("PRAJNA_TEST_ALLOWED_METADATA_WRITES", "", os.O_WRONLY),
])
def test_equal_length_permission_change_and_revocation(auditor, tmp_path, setting, directory, flags):
    env, check = auditor
    a, b = (tmp_path / directory / n for n in ("aa", "bb"))
    env[setting] = "aa"
    check(a, flags)
    env[setting] = "bb"
    check(b, flags)
    for denied, value in ((a, "bb"), (b, ""), (b, " b"), (b, "b*")):
        env[setting] = value
        with pytest.raises(SystemExit) as failure:
            check(denied, flags)
        assert failure.value.code == 87


def test_file_update_is_visible_and_read_permission_never_allows_write(auditor, tmp_path):
    env, check = auditor
    path = tmp_path / "daily_parquet" / "aa"
    path.parent.mkdir()
    path.write_bytes(b"old")
    env["PRAJNA_TEST_ALLOWED_PARTITIONS"] = path.name
    check(path)
    assert path.read_bytes() == b"old"
    old_stat = path.stat()
    path.write_bytes(b"new")  # Model an update by the separate fixture owner.
    os.utime(path, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    check(path)
    assert path.read_bytes() == b"new"
    with pytest.raises(SystemExit) as failure:
        check(path, os.O_WRONLY)
    assert failure.value.code == 87
