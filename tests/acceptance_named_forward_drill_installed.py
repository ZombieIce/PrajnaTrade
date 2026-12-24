"""Opt-in same-install native synthetic personal Validation and forward drill."""
import pytest
from acceptance_named_shadow_replay_installed import (
    assert_installed_personal_forward_drill,
    assert_personal_forward_drill_revoked,
)
from acceptance_personal_thirteen_installed import named_fixture_workspace  # noqa: F401
from test_personal_validation_short_installed import exercise_installed_personal_validation
from test_v2_observed_discovery import MACOS
from test_workspace_setup import platform as platform


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_same_install_personal_forward_drill(named_fixture_workspace):  # noqa: F811
    workspace, console = named_fixture_workspace
    evidence = exercise_installed_personal_validation(
        workspace,
        console,
        shadow_bridge=(assert_installed_personal_forward_drill, assert_personal_forward_drill_revoked),
    )
    assert evidence["status"] == "completed"
    assert evidence["shadow"]["status"] == "synthetic_first_day_and_revocation_pass", evidence["shadow"]
