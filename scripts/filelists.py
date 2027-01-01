#!/usr/bin/env python3
"""filelists/<folder>.json lists every file under distribution/<folder> so game downloads need no GitHub API calls.

Covers this repo and every storage repo in redir.json (looked up by ID, since syncs rename them)."""
import hashlib, json, os, time, urllib.error, urllib.request


def api(repo, path, body=None, method=None):
    url = f'https://api.github.com/{repo}/{path}'.rstrip('/')
    headers = {'Authorization': 'Bearer ' + os.environ['GH_TOKEN'], 'User-Agent': 'filelists'}
    data = None if body is None else json.dumps(body).encode()
    for attempt in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (403, 429, 500, 502, 503) or attempt == 4: raise
        except OSError:
            if attempt == 4: raise
        time.sleep(10 * 2 ** attempt)


def files(repo, sha, prefix=''):
    tree = api(repo, f'git/trees/{sha}?recursive=1')
    if not tree.get('truncated'):
        yield from (prefix + i['path'] for i in tree['tree'] if i['type'] == 'blob')
        return
    for i in api(repo, f'git/trees/{sha}')['tree']:
        if i['type'] == 'tree': yield from files(repo, i['sha'], f"{prefix}{i['path']}/")
        elif i['type'] == 'blob': yield prefix + i['path']


def subtrees(repo, sha):
    return {i['path']: i['sha'] for i in api(repo, f'git/trees/{sha}')['tree'] if i['type'] == 'tree'}


def update(repo):
    for attempt in range(5):
        parent = api(repo, 'git/ref/heads/main')['object']['sha']
        base = api(repo, f'git/commits/{parent}')['tree']['sha']
        top = subtrees(repo, base)
        old = {}
        if 'filelists' in top:
            old = {i['path']: i['sha'] for i in api(repo, f"git/trees/{top['filelists']}")['tree']}
        new = {}
        if 'distribution' in top:
            for name, sha in subtrees(repo, top['distribution']).items():
                new[name + '.json'] = json.dumps(sorted(files(repo, sha)), separators=(',', ':'))
        blob = lambda text: hashlib.sha1(b'blob %d\0' % len(text.encode()) + text.encode()).hexdigest()
        entry = {'mode': '100644', 'type': 'blob'}
        changes = [dict(entry, path='filelists/' + n, content=t) for n, t in new.items() if old.get(n) != blob(t)]
        changes += [dict(entry, path='filelists/' + n, sha=None) for n in old if n.endswith('.json') and n not in new]
        if not changes:
            return print(f'{repo}: {len(new)} lists up to date')
        tree = api(repo, 'git/trees', {'base_tree': base, 'tree': changes})['sha']
        commit = api(repo, 'git/commits', {'message': 'Update file lists', 'tree': tree, 'parents': [parent]})['sha']
        try:
            api(repo, 'git/refs/heads/main', {'sha': commit}, 'PATCH')
            return print(f'{repo}: updated {len(changes)} lists')
        except urllib.error.HTTPError as e:     # someone else pushed first: rebuild on top of it
            if e.code != 422 or attempt == 4: raise
            time.sleep(5)


def main():
    main_repo = api('repositories', os.environ['GITHUB_REPOSITORY_ID'])['full_name']
    with urllib.request.urlopen(f'https://raw.githubusercontent.com/{main_repo}/main/redir.json', timeout=60) as r:
        stores = json.load(r).get('repos', {})
    failed = False
    for rid in [os.environ['GITHUB_REPOSITORY_ID'], *stores]:
        try:
            update('repos/' + api('repositories', rid)['full_name'])
        except (urllib.error.URLError, OSError) as e:
            failed = True
            print(f'::warning::repo {rid}: {e}')
    if failed: raise SystemExit('some file lists could not be updated')


if __name__ == '__main__':
    main()
