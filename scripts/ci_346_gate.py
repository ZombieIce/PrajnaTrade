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
        values.extend(batch)
        if len(batch) < 100:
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
            labels = job['labels']
            if not isinstance(labels, list) or not labels:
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
