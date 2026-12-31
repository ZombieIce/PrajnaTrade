"""One requested phase. Each book commits independently and replays its own head."""

import sqlite3
from contextlib import closing

from prajna.app import _grant, _named_window, _open, _tip, execute


def matching(live, replay, name):
    """Compare frozen facts and terms without per-account control metadata."""
    if replay["study"].get("reference_of") != name or "reference_of" in live["study"]:
        raise PermissionError("Missing frozen reference")

    def facts(window):
        study = {k: v for k, v in window["study"].items() if k != "reference_of"}
        return study, {k: v for k, v in window.items() if k not in ("intake", "name", "expires", "study")}

    if facts(live) != facts(replay):
        raise ValueError("Mismatched Shadow windows")


def check_pair(root, tracking, reference, *, requested=None, workspace=None, etf_workspace=None, initialize=False):
    """Only the decision clock may differ between a tracker and its historical replay."""
    source = workspace or etf_workspace
    if source:
        def windows(suffix, read_only):
            return [_named_window(source, key + suffix, mode="shadow", etf=bool(etf_workspace), read_only=read_only)
                    for key in (tracking, reference)]
        live, replay = windows("", not initialize)
        matching(live, replay, tracking)
        if initialize:
            return
        if requested and "shadow_calendar" in live["study"] and requested[0] != live["development"][0]:
            matching(*windows("-" + requested[0].replace("-", ""), False), tracking)
    elif initialize:
        raise ValueError("Expected a named Shadow workspace")
    with closing(_open(root)) as db:
        db.execute("BEGIN")
        if not source:
            live, replay = (_grant(db, key, "shadow") for key in (tracking, reference))
        if requested:
            tips = []
            for name in (tracking, reference):
                tip = _tip(db, name)
                row = tip[1] if tip else None
                tips.append((row["day"], row["phase"]) if row else None)
            if tips[0] != tips[1] and requested != tips[0] and not (source and tips[0] == (requested[0], "open")):
                raise ValueError("Resume the incomplete pair before advancing")
    if not source and (live.pop("clock", None) != "wall" or replay.pop("clock", None) is not None or live != replay):
        raise ValueError("Expected matching tracking and replay grants")


def run_each(names, operation, paired):
    """Independent accounts can fail separately. Paired settlement remains ordered."""
    reports = {}
    for name in names:
        try:
            reports[name] = operation(name)
        except (OSError, RuntimeError, ValueError, KeyError, sqlite3.Error):
            if paired or len(names) == 1:
                raise
            reports[name] = {"status": "unavailable"}
        if paired and reports[name]["status"] == "waiting":
            break
    return reports


def advance(root, names, day, phase, *, expected_heads=None, paired=False):
    """Retry the same request after interruption. Never backfill a missed decision."""
    names = tuple(names)
    if not names or len(set(names)) != len(names) or (paired and len(names) != 2):
        raise ValueError("Expected distinct accounts")
    if expected_heads is not None and set(expected_heads) != set(names):
        raise ValueError("Expected a prior head for every account")
    if paired:
        check_pair(root, *names, requested=(day, phase))

    def settle(name):
        return execute(root, name, mode="shadow", advance=(day, phase),
                       expected_head=None if expected_heads is None else expected_heads[name])

    return run_each(names, settle, paired)
