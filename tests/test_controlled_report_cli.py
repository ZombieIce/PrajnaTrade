"""Exercise the shared Controlled report publication boundary through the operator CLI."""

import subprocess
import sysconfig
from pathlib import Path

import pytest
from cli_helpers import cli, ok
from test_protected_eval_cli import base as base
from test_protected_eval_cli import create_plan, eval_store, plan_input


@pytest.mark.parametrize("suffix", [".html", ".json"])
def test_evaluation_report_refuses_an_initialized_project(base: dict, suffix: str) -> None:
    store = eval_store(base, f"export-project-{suffix}")
    plan = create_plan(base, store, base["candidate_a"], plan_input(), name=f"export-{suffix}")
    output = base["project"] / "exports" / f"controlled{suffix}"
    result = cli(
        "evaluation", "report", "--store", str(store), "--plan-id", plan["plan_id"],
        "--output", str(output),
    )
    assert result.returncode == 2
    assert "project" in result.stderr.lower()
    assert not output.parent.exists()


@pytest.mark.parametrize("suffix", [".html", ".json"])
def test_evaluation_report_refuses_an_unrelated_git_worktree(
    base: dict, tmp_path: Path, suffix: str,
) -> None:
    store = eval_store(base, f"export-git-{suffix}")
    plan = create_plan(base, store, base["candidate_a"], plan_input(), name=f"git-{suffix}")
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "init", "--quiet", str(checkout)], check=True, capture_output=True)
    output = checkout / "exports" / f"controlled{suffix}"
    result = cli(
        "evaluation", "report", "--store", str(store), "--plan-id", plan["plan_id"],
        "--output", str(output),
    )
    assert result.returncode == 2
    assert "Git working tree" in result.stderr
    assert not output.parent.exists()


@pytest.mark.parametrize(
    ("target", "diagnostic"),
    [
        ("evidence", "trusted"),
        ("symbolic-parent", "symbolic link"),
        ("symbolic-file", "symbolic link"),
        ("hard-linked-file", "unlinked"),
        ("agent", "agent"),
        ("known-project", "project"),
        ("sandbox", "sandbox"),
        ("lock", "reserved"),
        ("agent-store", "agent"),
    ],
)
def test_evaluation_export_refuses_unsafe_destinations(
    base: dict, tmp_path: Path, target: str, diagnostic: str,
) -> None:
    store = eval_store(base, f"export-{target}")
    plan = create_plan(base, store, base["candidate_a"], plan_input(), name=f"export-{target}")
    original = tmp_path / "original.json"
    original.write_text("original report")
    output = tmp_path / "report.json"
    options = ()
    if target == "evidence":
        output = store / "plans" / f"{plan['plan_id']}.json"
        original = output
    elif target == "symbolic-parent":
        real = tmp_path / "real"
        real.mkdir()
        alias = tmp_path / "alias"
        alias.symlink_to(real, target_is_directory=True)
        output = alias / "report.json"
    elif target == "symbolic-file":
        output.symlink_to(original)
    elif target == "hard-linked-file":
        output.hardlink_to(original)
    elif target == "agent":
        options = ("--agent-root", str(tmp_path / "unused"), "--agent-root", str(tmp_path))
    elif target == "known-project":
        options = ("--project", str(tmp_path))
    elif target == "sandbox":
        output = Path(sysconfig.get_path("stdlib")).resolve() / "never-write-this-report.json"
    elif target == "lock":
        output = tmp_path / ".controlled.html.lock.json"
    elif target == "agent-store":
        options = ("--agent-root", str(store))
    previous = original.read_bytes()
    result = cli(
        "evaluation", "report", "--store", str(store), "--plan-id", plan["plan_id"],
        "--output", str(output), *options,
    )
    assert result.returncode == 2
    assert diagnostic in result.stderr.lower()
    assert original.read_bytes() == previous


def test_evaluation_report_export_uses_private_files_and_new_directories(
    base: dict, tmp_path: Path,
) -> None:
    store = eval_store(base, "private-export")
    plan = create_plan(base, store, base["candidate_a"], plan_input(), name="private-export")
    output = tmp_path / "new" / "nested" / "report.JSON"
    result = ok(cli(
        "evaluation", "report", "--store", str(store), "--plan-id", plan["plan_id"],
        "--output", str(output),
    ))
    assert result["format"] == "json"
    assert output.stat().st_mode & 0o777 == 0o600
    assert output.parent.stat().st_mode & 0o777 == 0o700
    assert output.parent.parent.stat().st_mode & 0o777 == 0o700


def test_evaluation_export_to_a_missing_store_preserves_plan_not_found(tmp_path: Path) -> None:
    store = tmp_path / "missing-store"
    output = store / "reports" / "report.json"
    result = cli(
        "evaluation", "report", "--store", str(store), "--plan-id", "0" * 64,
        "--output", str(output),
    )
    assert result.returncode == 2
    assert '"code": "PLAN_NOT_FOUND"' in result.stdout
    assert not store.exists()
