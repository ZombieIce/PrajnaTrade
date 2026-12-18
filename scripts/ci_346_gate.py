"""Conservative repository-local snapshot of competing GitHub Actions Mac jobs.

This snapshot cannot reserve runners or observe other repositories. Any API or
schema failure is a hard stop; an external coordinator must monitor contention.
"""
import json
import os
import sys
import urllib.parse
import urllib.request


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
            raise ValueError('invalid list')
        count = body["total_count"]
        if type(count) is not int or count < 0 or (total is not None and count != total):
            raise ValueError("inconsistent size")
        total = count
        for entry in batch:
            ident = entry["id"]
            if type(ident) is not int or ident <= 0 or ident in seen:
                raise ValueError("unknown or duplicate identity")
            seen.add(ident)
        values.extend(batch)
        if len(batch) < 100:
            if len(values) != total:
                raise ValueError("incomplete result")
            return values
    raise ValueError('pagination limit')


def check():
    repo = os.environ['GITHUB_REPOSITORY']
    if len(repo.split('/')) != 2 or any(not part for part in repo.split('/')):
        raise ValueError('invalid repository')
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
            raise ValueError('active run has no inspectable jobs')
        for job in jobs:
            if job['status'] == 'completed':
                continue
            if job['status'] not in ('queued', 'in_progress', 'waiting', 'requested', 'pending'):
                raise ValueError('unknown phase')
            labels = job['labels']
            if (not isinstance(labels, list) or not labels
                    or any(not isinstance(label, str) or not label.strip() for label in labels)):
                raise ValueError('active job labels unavailable')
            text = ' '.join(str(x).lower() for x in labels)
            if 'macos' in text or 'mac-os' in text or 'mac os' in text:
                raise ValueError('competing Mac job')
    print('Repository-local contention snapshot clear; external monitoring still required.')


if __name__ == '__main__':
    try:
        check()
    except Exception:
        print('Repository-local contention check failed or inconclusive.', file=sys.stderr)
        raise SystemExit(1) from None
