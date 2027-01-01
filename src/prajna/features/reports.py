"""Immutable comparison outputs in the existing independent research record."""
import hashlib
import json
from importlib.metadata import distribution, version
from pathlib import Path

from prajna.contracts.schema import canonical_json, digest


def code_build():
    """Identify the installed product bytes, independent of checkout location."""
    root = Path(__file__).resolve().parents[1]
    files = [[p.relative_to(root).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest()]
             for p in sorted(root.rglob("*")) if p.is_file() and "__pycache__" not in p.parts]
    return digest([files, distribution("prajnatrade").read_text("METADATA"), version("duckdb"), version("pyarrow")])


def save(db, scope, envelope, reports):
    db.execute("CREATE TABLE IF NOT EXISTS main.factor_reports(scope TEXT, factor TEXT, body TEXT, seal TEXT, "
               "PRIMARY KEY(scope,factor))")
    for report in reports:
        factor = report["id"]
        body = canonical_json(dict(envelope, report=report))
        seal = digest([scope, factor, body])
        db.execute("INSERT OR IGNORE INTO main.factor_reports VALUES (?,?,?,?)", (scope, factor, body, seal))
        if db.execute("SELECT body,seal FROM main.factor_reports WHERE scope=? AND factor=?",
                      (scope, factor)).fetchone() != (body, seal):
            raise ValueError("Changed fixed comparison report")


def reopen(db, scope, envelope, factor=None):
    if not db.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='factor_reports'").fetchone():
        raise ValueError("No saved comparison at this build, window and horizon")
    result = []
    for fid, body, seal in db.execute("SELECT factor,body,seal FROM main.factor_reports WHERE scope=? "
                                      "AND (? IS NULL OR factor=?) ORDER BY rowid", (scope, factor, factor)):
        saved = json.loads(body)
        report = saved.pop("report", {})
        if (seal != digest([scope, fid, body]) or saved != envelope
                or report.get("id") != fid or digest(report.get("definition")) != fid):
            raise ValueError("Changed saved comparison")
        result.append(report)
    if not result:
        raise ValueError("No saved comparison at this build, window and horizon")
    return result
