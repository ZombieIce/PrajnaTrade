"""One requested phase. Each book commits independently and replays its own head."""

import sqlite3
from contextlib import closing

from prajna.app import _grant, _named_window, _open, _tip, check_shadow_phase, execute


def matching(live, replay, name):
    """Compare frozen facts and terms without per-account control metadata."""
    if replay["study"].get("reference_of") != name or "reference_of" in live["study"]:
        raise PermissionError("Missing frozen reference")

    def facts(window):
        study = {k: v for k, v in window["study"].items() if k != "reference_of"}
        return study, {k: v for k, v in window.items() if k not in ("intake", "name", "expires", "study")}

    if facts(live) != facts(replay):
        raise ValueError("Mismatched Shadow windows")


def check_pair(root, tracking, reference, *, requested=None, workspace=None, etf_workspace=None,
               initialize=False, settle_day=False, expected_heads=None):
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
            if tips[0] != tips[1] and requested != tips[0] and not (source and settle_day and tips[0] == (requested[0], "open")):
                raise ValueError("Resume the incomplete pair before advancing")
    if source and requested:
        # after-close may first open a missing book; explicit advance is exactly one phase.
        names = tracking, reference
        waiting = {}
        for name, tip in zip(names, tips, strict=True):
            step = (requested[0], "open") if settle_day and (not tip or tip[0] != requested[0]) else requested
            report = check_shadow_phase(root, name, pair=names, advance=step, settle_day=settle_day,
                                        expected_head=expected_heads[name] if expected_heads is not None else None,
                                        workspace=workspace, etf_workspace=etf_workspace)
            if report:
                waiting[name] = report
        if waiting:
            return waiting
        if "shadow_calendar" in live["study"] and requested[0] != live["development"][0]:
            from .daily import prepare_day

            suffix = "-" + requested[0].replace("-", "")
            for name in names:
                prepare_day(source, name + suffix, etf=bool(etf_workspace), check_only=True)
            matching(*windows(suffix, False), tracking)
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


def advance(root, names, day, phase, *, expected_heads=None, paired=False, workspace=None, etf_workspace=None):
    """Retry the same request after interruption. Never backfill a missed decision."""
    names = tuple(names)
    if not names or len(set(names)) != len(names) or (paired and len(names) != 2):
        raise ValueError("Expected distinct accounts")
    if expected_heads is not None and set(expected_heads) != set(names):
        raise ValueError("Expected a prior head for every account")
    if workspace and etf_workspace:
        raise ValueError("Expected one named Shadow workspace")
    inputs = dict(workspace=workspace, etf_workspace=etf_workspace)
    if paired:
        waiting = check_pair(root, *names, requested=(day, phase), expected_heads=expected_heads, **inputs)
        if waiting:
            return waiting

    def settle(name):
        return execute(root, name, mode="shadow", advance=(day, phase), **inputs,
                       pair=names if paired and (workspace or etf_workspace) else None,
                       expected_head=None if expected_heads is None else expected_heads[name])

    return run_each(names, settle, paired)
