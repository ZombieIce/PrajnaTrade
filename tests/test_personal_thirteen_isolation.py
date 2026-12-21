"""Collect only the installed thirteen-ETF native case by default."""

from acceptance_personal_thirteen_installed import (  # noqa: F401 - collect the unchanged pytest fixture and case
    named_fixture_workspace,
    test_installed_bundled_thirteen_trials_restore_and_compare,
)
from test_workspace_setup import platform as platform
