"""Conservative repository-local snapshot of competing GitHub Actions Mac jobs.

This snapshot cannot reserve runners or observe other repositories. Any API or
schema failure is a hard stop; an external coordinator must monitor contention.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


class Busy(ValueError):
    """An actual non-completed macOS job was observed."""


class SnapshotError(ValueError):
    """An incomplete or malformed snapshot must not authorize admission."""


def get_pages(path, key):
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
            raise SnapshotError('invalid list')
        count = body["total_count"]
        if type(count) is not int or count < 0 or (total is not None and count != total):
            raise SnapshotError("inconsistent size")
        total = count
        for entry in batch:
            ident = entry["id"]
            if type(ident) is not int or ident <= 0 or ident in seen:
                raise SnapshotError("unknown or duplicate identity")
            seen.add(ident)
        values.extend(batch)
        if len(batch) < 100:
            if len(values) != total:
                raise SnapshotError("incomplete result")
            return values
    raise SnapshotError('pagination limit')


def check():
    repo = os.environ['GITHUB_REPOSITORY']
    if len(repo.split('/')) != 2 or any(not part for part in repo.split('/')):
        raise SnapshotError('invalid repository')
    prefix = '/repos/' + '/'.join(urllib.parse.quote(part, safe='') for part in repo.split('/'))
    current = int(os.environ['GITHUB_RUN_ID'])
    runs = []
    for status in ('queued', 'in_progress', 'waiting', 'requested', 'pending'):
        runs.extend(get_pages(f'{prefix}/actions/runs?status={status}', 'workflow_runs'))
    seen = set()
    for run in runs:
        ident = int(run['id'])
        if ident == current or ident in seen:
            continue
        seen.add(ident)
        jobs = get_pages(f'{prefix}/actions/runs/{ident}/jobs?filter=latest', 'jobs')
        if not jobs:
            raise SnapshotError('active run has no inspectable jobs')
        for job in jobs:
            if job['status'] == 'completed':
                continue
            if job['status'] not in ('queued', 'in_progress', 'waiting', 'requested', 'pending'):
                raise SnapshotError('unknown phase')
            labels = job['labels']
            if (not isinstance(labels, list) or not labels
                    or any(not isinstance(label, str) or not label.strip() for label in labels)):
                raise SnapshotError('active job labels unavailable')
            text = ' '.join(str(x).lower() for x in labels)
            if 'macos' in text or 'mac-os' in text or 'mac os' in text:
                raise Busy('competing Mac job')
    print('Repository-local contention snapshot clear; external monitoring still required.')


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
        return "inconsistent_snapshot"
    return "inconclusive"


def main():
    try:
        check()
    except Exception as error:
        print(f"stage=mac_admission category={category(error)}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
