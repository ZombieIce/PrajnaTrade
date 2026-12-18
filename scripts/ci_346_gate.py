"""Conservative repository-local snapshot of competing GitHub Actions Mac jobs.

This snapshot cannot reserve runners or observe other repositories. Any API or
schema failure is a hard stop; an external coordinator must monitor contention.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


class Busy(ValueError):
    """An actual non-completed macOS job was observed."""


class SnapshotError(ValueError):
    """An incomplete or malformed snapshot must not authorize admission."""


class CountMismatch(SnapshotError):
    """A short run listing with no visible foreign work. Never usable as evidence."""

    def __init__(self, total, received):
        super().__init__("runs_incomplete")
        self.direction = "missing_rows" if received < total else "excess_rows"


def check_job(job):
    if job["status"] == "completed":
        return
    if job["status"] not in ("queued", "in_progress", "waiting", "requested", "pending"):
        raise SnapshotError("job_state_unknown")
    labels = job["labels"]
    if (not isinstance(labels, list) or not labels
            or any(not isinstance(label, str) or not label.strip() for label in labels)):
        raise SnapshotError("job_labels_missing")
    if any("macos" in label.lower().replace("-", "").replace(" ", "") for label in labels):
        raise Busy("competing Mac job")


def get_pages(path, key, *, current=None):
    kind = "runs" if key == "workflow_runs" else "jobs"
    values = []
    total = None
    seen = set()
    for page in range(1, 51):
        url = f"{os.environ['GITHUB_API_URL']}{path}{'&' if '?' in path else '?'}per_page=100&page={page}"
        req = urllib.request.Request(url, headers={
            'Authorization': 'Bearer ' + os.environ['GH_TOKEN'],
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28',
        })
        with urllib.request.urlopen(req, timeout=20) as response:
            body = json.load(response)
        batch = body[key]
        if not isinstance(batch, list):
            raise SnapshotError(kind + '_list')
        count = body["total_count"]
        if type(count) is not int or count < 0 or (total is not None and count != total):
            raise SnapshotError(kind + "_size")
        total = count
        for entry in batch:
            ident = entry["id"]
            if type(ident) is not int or ident <= 0:
                raise SnapshotError(kind + "_identity")
            if ident in seen:
                raise SnapshotError(kind + "_duplicate")
            seen.add(ident)
            if key == "jobs":
                check_job(entry)
        values.extend(batch)
        if len(batch) < 100:
            if len(values) != total:
                # Never reinterpret a truncated page as a full one. Only a
                # self-only or empty run listing may be discarded and re-read.
                if key == "workflow_runs" and current and seen <= {current}:
                    raise CountMismatch(total, len(values))
                raise SnapshotError(kind + "_incomplete")
            return values
    raise SnapshotError(kind + '_limit')


def snapshot():
    repo = os.environ['GITHUB_REPOSITORY']
    if len(repo.split('/')) != 2 or any(not part for part in repo.split('/')):
        raise SnapshotError('invalid_repository')
    prefix = '/repos/' + '/'.join(urllib.parse.quote(part, safe='') for part in repo.split('/'))
    current = int(os.environ['GITHUB_RUN_ID'])
    if current <= 0:
        raise SnapshotError("invalid_repository")
    runs = []
    for status in ('queued', 'in_progress', 'waiting', 'requested', 'pending'):
        try:
            runs.extend(get_pages(f"{prefix}/actions/runs?status={status}", "workflow_runs", current=current))
        except CountMismatch as error:
            if any(run["id"] != current for run in runs):
                raise SnapshotError("runs_incomplete") from None
            print(f"stage=mac_admission category=runs_incomplete query={status} "
                  f"direction={error.direction}", flush=True)
            raise
    seen = set()
    for run in runs:
        ident = int(run['id'])
        if ident == current or ident in seen:
            continue
        seen.add(ident)
        jobs = get_pages(f'{prefix}/actions/runs/{ident}/jobs?filter=latest', 'jobs')
        if not jobs:
            raise SnapshotError('jobs_empty')


def check():
    # Admission reads only. No test, job or workflow is restarted. Each
    # snapshot starts at page one and covers all five active run states.
    consecutive = 0
    for index in range(4):
        if index:
            time.sleep(3)
        try:
            snapshot()
        except CountMismatch:
            consecutive = 0
            continue
        consecutive += 1
        if consecutive == 2:
            print(f"Repository-local contention snapshot clear after {index + 1} observations; "
                  "external monitoring still required.")
            return
    raise SnapshotError("runs_incomplete")


def category(error):
    if isinstance(error, Busy):
        return "competing_mac"
    if isinstance(error, urllib.error.HTTPError):
        return {4: "http_4xx", 5: "http_5xx"}.get(error.code // 100, "http_error")
    if isinstance(error, TimeoutError) or (
        isinstance(error, urllib.error.URLError) and isinstance(error.reason, TimeoutError)
    ):
        return "timeout"
    if isinstance(error, urllib.error.URLError):
        return "network"
    if isinstance(error, json.JSONDecodeError):
        return "malformed_json"
    if isinstance(error, SnapshotError):
        allowed = {f"{kind}_{suffix}" for kind in ("runs", "jobs")
                   for suffix in ("list", "size", "identity", "duplicate", "incomplete", "limit")}
        allowed.update({"jobs_empty", "job_state_unknown", "job_labels_missing", "invalid_repository"})
        value = error.args[0] if len(error.args) == 1 else None
        return value if type(value) is str and value in allowed else "inconsistent_snapshot"
    return "inconclusive"


def main():
    try:
        check()
    except Exception as error:
        print(f"stage=mac_admission category={category(error)}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
