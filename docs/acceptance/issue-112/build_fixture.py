"""Build the synthetic operator-report screenshot fixture via existing CLI test helpers."""

import os
import sys
import time
from datetime import date, datetime, timedelta
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from cli_helpers import ok, write_json
from test_formal_validation_cli import formal_scenario, validate_current
from test_shadow_cli import shadow_feed, shadow_update
from test_version_review_cli import approve_version, observation_input

from prajnatrade.data import ETF_SYMBOLS
from prajnatrade.shadow import Ledger


def main(root: Path) -> None:
    root.mkdir()
    first = date(2026, 12, 1)
    approval_time = datetime.fromisoformat(f"{first}T08:00:00+08:00")
    os.environ["PRAJNATRADE_TEST_NOW"] = approval_time.isoformat()
    # Freeze identity inputs so repeated captures show the same release ID.
    ids = count(1)
    with (
        patch("prajnatrade.experiment.uuid", SimpleNamespace(uuid4=lambda: UUID(int=next(ids)))),
        patch("prajnatrade.experiment.time", wraps=time) as experiment_clock,
    ):
        experiment_clock.time.return_value = approval_time.timestamp()
        scenario = formal_scenario(root)
    assert ok(validate_current(scenario))["outcome"] == "passed"
    calendar = write_json(root / "calendar.json", {
        "schema_version": 1,
        "data_kind": "synthetic",
        "source": "synthetic operator trading calendar",
        "sessions": [(first + timedelta(days=i)).isoformat() for i in range(32)],
    })
    approval = ok(approve_version(
        scenario["project"], scenario["store"], scenario["opened"]["round_id"],
        scenario["version"]["version_id"], calendar,
        write_json(root / "observation.json", observation_input()),
    ))
    tracking = approval["tracking"]
    start = date.fromisoformat(tracking["enabled_signal_date"])
    sessions = [(start + timedelta(days=i)).isoformat() for i in range(-30, 4)]
    symbols = sorted(ETF_SYMBOLS)
    # Trigger a reallocation and an unheld-symbol anomaly on the second day.
    feed = write_json(root / "feed.json", shadow_feed(
        sessions,
        derived={symbols[1]: [10.0] * 31 + [11.0, 11.0, 11.0]},
        actions=[{"type": "cash_dividend", "symbol": symbols[-1], "date": sessions[31]}],
    ))
    ledger = root / "ledger"
    Ledger(ledger).close()
    for session in sessions[30:32]:
        ok(shadow_update(ledger, scenario["store"], feed, session, at_close=True))
    (root / "release-id").write_text(tracking["release_id"] + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
