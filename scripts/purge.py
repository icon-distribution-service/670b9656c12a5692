import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

REFS = ('@main', '@latest', '@HEAD', '')


def git(*args):
    return subprocess.run(['git', *args], capture_output=True, check=True).stdout.decode('utf-8', 'surrogateescape')


def changed(since):
    base = 'HEAD~1'
    if since and since.strip('0'):
        try:
            git('fetch', '-q', '--depth=1', '--filter=blob:none', 'origin', since)
            base = since
        except subprocess.CalledProcessError:
            print(f'::warning::cannot fetch {since}, purging the last commit only')
    names = git('diff', '--name-only', '--no-renames', '-z', base, 'HEAD').split('\0')
    return [name for name in names if name and not name.startswith('.')]


def purge(path):
    url = 'https://purge.jsdelivr.net/gh/' + urllib.parse.quote(path, safe='/@', errors='surrogateescape')
    request = urllib.request.Request(url, headers={'User-Agent': 'jsdelivr-purge'})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.load(response)
            return 'throttled' if any(e.get('throttled') for e in data.get('paths', {}).values()) else 'ok'
        except urllib.error.HTTPError as error:
            if error.code != 429 and error.code < 500:
                break
        except (OSError, ValueError):
            pass
        time.sleep(5 * 2 ** attempt)
    return 'failed'


def main():
    repo = os.environ['GITHUB_REPOSITORY']
    names = changed(os.environ.get('SINCE', ''))
    paths = [f'{repo}{ref}/{name}' for name in names for ref in REFS]
    print(f'{len(names)} changed files, {len(paths)} paths to purge')
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(purge, paths))
    print(f"purged {results.count('ok')} of {len(paths)} paths")
    for kind in ('throttled', 'failed'):
        if results.count(kind):
            print(f'::warning::{results.count(kind)} paths {kind}')


if __name__ == '__main__':
    main()
