"""Purge jsDelivr for every earlier owner or repo name. Names already purged are recorded and skipped."""
import json
import os
import subprocess
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

LEDGER = '.sync-purged.json'
REFS = ('@main', '@latest', '@HEAD', '')
DEADLINE = 60 * int(os.environ.get('PURGE_MINUTES', 20))


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def read(url, headers=None):
    req = urllib.request.Request(url, headers={'User-Agent': 'gdata-purge', **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as res:
        return json.load(res)


def files(repo):
    headers = {'Accept': 'application/vnd.github+json'}
    if os.environ.get('GH_TOKEN'):
        headers['Authorization'] = 'Bearer ' + os.environ['GH_TOKEN']
    try:
        data = read(f'https://api.github.com/repos/{repo}/git/trees/main?recursive=1', headers)
    except Exception as e:
        print(f'::warning::could not list {repo}: {type(e).__name__}')
        return None
    if data.get('truncated'):
        print(f'::warning::file list for {repo} is truncated')
    return sorted(i['path'] for i in data['tree'] if i['type'] == 'blob' and not i['path'].startswith('.'))


def old_names(redir):
    """[(current repo, [earlier owner/name])] for the main repo and each storage repo."""
    me = redir.get('identity') or {}
    owner, repo = me.get('owner'), me.get('repo')
    if not owner or not repo:
        return []
    owners = [owner, *me.get('previous_owners', [])]
    groups = [(repo, me.get('previous_repos', []))]
    groups += [(r['name'], r.get('previous', [])) for r in redir.get('repos', {}).values()]
    out = []
    for current, previous in groups:
        now = f'{owner}/{current}'
        olds = [f'{o}/{n}' for o in owners for n in [current, *previous]]
        out.append((now, sorted({x for x in olds if x.lower() != now.lower()})))
    return out


def purge(path, stop):
    if time.time() > stop:
        return 'skipped'
    try:
        read('https://purge.jsdelivr.net/gh/' + urllib.parse.quote(path, safe='/@'))
        return 'ok'
    except Exception:
        return 'failed'


def run(redir, done, listing=files, send=purge):
    stop = time.time() + DEADLINE
    for current, olds in old_names(redir):
        todo = [name for name in olds if name not in done]
        if not todo:
            continue
        names = listing(current)
        if names is None:
            continue
        for old in reversed(todo):
            paths = [f'{old}{ref}/{name}' for name in names for ref in REFS]
            with ThreadPoolExecutor(6) as pool:
                results = list(pool.map(lambda p: send(p, stop), paths))
            bad = len(results) - results.count('ok')
            print(f'{old}: purged {results.count("ok")} of {len(paths)} paths')
            if bad <= len(paths) // 100:
                done.add(old)
    return done


def main():
    before = set(load(LEDGER, []))
    done = run(load('redir.json', {}), set(before))
    if done == before:
        return
    with open(LEDGER, 'w') as f:
        json.dump(sorted(done), f, indent=2)
        f.write('\n')
    git = lambda *a: subprocess.run(['git', *a]).returncode
    git('add', '-f', '--sparse', LEDGER)
    git('commit', '-qm', 'Record purged names', '--', LEDGER)
    for _ in range(3):
        if not git('push', '-q', 'origin', 'HEAD'):
            return
        git('pull', '-q', '--rebase', '--autostash', 'origin', 'main')
    print('::warning::could not record purged names, they will be purged again next run')


if __name__ == '__main__':
    main()
