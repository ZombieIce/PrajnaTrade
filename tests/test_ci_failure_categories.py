"""Fixed public hints from synthetic Linux JUnit; neither evidence nor a retry signal."""
import hashlib
import runpy
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

CHECK = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/ci.py"))["checked_cases"]


@pytest.mark.parametrize("lane,tag,attrs,category,stage", [
    ("fast", "failure", {"type": "builtins.KeyError", "message": "ValueError: private"}, "lookup", "call"),
    ("ml4t", "failure", {"type": "AttributeError"}, "attribute", "call"),
    ("fast", "failure", {"type": "builtins.TypeError"}, "type", "call"),
    ("fast", "failure", {"message": "RuntimeError: private"}, "runtime", "call"),
    ("ml4t", "failure", {"message": "IndexError"}, "lookup", "call"),
    ("fast", "error", {"message": 'failed on setup with "OSError: private"'}, "io", "setup"),
    ("fast", "error", {"type": "ValueError", "message": "collection failure"}, "value", "collect"),
    ("fast", "error", {"type": "ArithmeticError", "message": 'failed on teardown with "private"'}, "arithmetic", "teardown"),
    ("fast", "failure", {"type": "private.ValueError", "message": "ValueError: private"}, "unknown", "call"),
    ("fast", "failure", {"type": "/private/TypeError", "message": "RuntimeError: private"}, "unknown", "call"),
    ("fast", "failure", {"type": "", "message": "ValueError: private"}, "unknown", "call"),
    ("fast", "failure", {"message": "/private/TypeError: private"}, "unknown", "call"),
    ("fast", "failure", {"message": "private\nValueError: private"}, "unknown", "call"),
    ("fast", "failure", {"message": "ValueError:/private/fake"}, "unknown", "call"),
    ("fast", "failure", {"type": "AssertionError.private", "message": "private"}, "unknown", "call"),
    ("fast", "failure", {"type": "ValueError", "message": "assert private"}, "assertion", "call"),
    ("mac", "failure", {"type": "TypeError", "message": "ValueError: private"}, "unknown", "call"),
])
def test_only_closed_hints_leave_the_verifier(tmp_path, capsys, lane, tag, attrs, category, stage):
    suite = ET.Element("testsuite")
    case = ET.SubElement(suite, "testcase", classname="private.module", name="case[private]")
    ET.SubElement(case, tag, attrs).text = "/private/trace\nTypeError: private"
    report = tmp_path / "private.xml"
    ET.ElementTree(suite).write(report)
    for code in (0, 17):
        with pytest.raises(SystemExit) as rejected:
            CHECK(report, code, lane)
        assert rejected.value.code == (code or 1)
        output = capsys.readouterr()
        key = hashlib.sha256(b"private.module::case[private]").hexdigest()
        assert output.out == ""
        assert output.err == (f"pytest reported a case failure or error; first_failed_id_sha256={key}; "
                              f"category={category} stage={stage}; no coverage receipt\n")


def test_actual_pytest_junit_hints_do_not_publish_the_test_or_message(tmp_path, capsys):
    (tmp_path / "test_private.py").write_text("def test_private():\n    raise ValueError('private-detail')\n")
    report = tmp_path / "junit.xml"
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", f"--junitxml={report}"], cwd=tmp_path,
                            capture_output=True, timeout=30)
    assert result.returncode == 1
    with pytest.raises(SystemExit) as rejected:
        CHECK(report, result.returncode, "fast")
    assert rejected.value.code == 1
    output = capsys.readouterr()
    assert "category=value stage=call; no coverage receipt" in output.err
    assert "private" not in output.err and output.out == ""
