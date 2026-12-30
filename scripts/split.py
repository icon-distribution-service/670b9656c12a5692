import base64
import json
import os
import re
import secrets
import subprocess
import time
import urllib.error
import urllib.request
from urllib.parse import unquote

import purge
import sync

LIMIT = 20_000_000
PART = 19_000_000
BATCH = 1
CDN_MAX = 20 * 1024 * 1024
DONE_PART = re.compile(r'\.part\d+$')
FULL = int(os.environ.get('PARTS_REPO_BYTES', 5 * 1024**3))
MANIFEST = 'parts.json'
BLOCK = re.compile(r'<script id="split-parts">.*?</script>\n', re.S)
STREAMING = re.compile(r'(streamingAssetsUrl\s*:\s*)(["\'])(?![a-z]+:)([^"\'\n]*)\2(?=\s*[,}\n])')
BASE = re.compile(r'<base[^>]*?href\s*=\s*["\'][^"\']*?/gh/[^/"\']+/[^/"\']+/([^"\']*/)["\']', re.I)

SHIM = '''<script id="split-parts">(function(m,owner){
var realFetch=window.fetch,open=XMLHttpRequest.prototype.open,send=XMLHttpRequest.prototype.send;
function find(u){try{var a=new URL(u,document.baseURI),p=decodeURIComponent(a.pathname);for(var k in m)if(p.endsWith("/"+k))return{url:a,key:k,count:m[k][0],size:m[k][1],repo:m[k][2]}}catch(e){}}
function type(f){return f.url.pathname.endsWith(".wasm")?"application/wasm":"application/octet-stream"}
function join(f){var list=[];for(var i=1;i<=f.count;i++){var a="https://cdn.jsdelivr.net/gh/"+owner+"/"+f.repo+"@main/"+f.key.split("/").map(encodeURIComponent).join("/")+".part"+i;list.push(realFetch(a).then(function(r){if(!r.ok)throw new Error("missing part "+r.url);return r.blob()}))}return Promise.all(list).then(function(b){return new Blob(b,{type:type(f)})})}
window.fetch=function(input,init){var request=typeof Request!=="undefined"&&input instanceof Request,f=find(request?input.url:String(input));if(!f)return realFetch.apply(this,arguments);var method=((init&&init.method)||(request&&input.method)||"GET").toUpperCase();function wrap(body){var r=new Response(body,{status:200,headers:{"Content-Type":type(f),"Content-Length":String(f.size)}});Object.defineProperty(r,"url",{value:f.url.href});return r}return method==="HEAD"?Promise.resolve(wrap(null)):join(f).then(wrap)};
XMLHttpRequest.prototype.open=function(method,url,async){this.__split=async===false||String(method).toUpperCase()!=="GET"?null:find(url);return open.apply(this,arguments)};
XMLHttpRequest.prototype.send=function(){var xhr=this,f=xhr.__split,args=arguments;if(!f)return send.apply(xhr,args);join(f).then(function(blob){open.call(xhr,"GET",URL.createObjectURL(blob),true);send.call(xhr)},function(){send.apply(xhr,args)})};
})(__MAP__,__OWNER__);</script>
'''


def api(repo, path, body=None, method=None, raw=False):
    headers = {'Authorization': 'Bearer ' + os.environ['GH_TOKEN'], 'User-Agent': 'split',
               'Accept': 'application/vnd.github.raw+json' if raw else 'application/vnd.github+json'}
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f'https://api.github.com/repos/{repo}/{path}'.rstrip('/'), data, headers, method=method)
    for attempt in range(8):
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                return response.read() if raw else json.load(response)
        except urllib.error.HTTPError as error:
            if error.code not in (403, 409, 429, 500, 502, 503) or attempt == 7:
                raise
            wait = int(error.headers.get('Retry-After') or 0)
        except OSError:
            if attempt == 7:
                raise
            wait = 0
        time.sleep(wait or min(15 * 2 ** attempt, 900))


def walk(call, repo, sha, prefix=''):
    tree = call(repo, f'git/trees/{sha}?recursive=1')
    if not tree.get('truncated'):
        for item in tree['tree']:
            if item['type'] == 'blob':
                yield prefix + item['path'], item
        return
    for item in call(repo, f'git/trees/{sha}')['tree']:
        if item['type'] == 'blob':
            yield prefix + item['path'], item
        elif item['type'] == 'tree':
            yield from walk(call, repo, item['sha'], f"{prefix}{item['path']}/")


def head(call, repo):
    branch = call(repo, '')['default_branch']
    sha = call(repo, f'git/ref/heads/{branch}')['object']['sha']
    return branch, sha, call(repo, f'git/commits/{sha}')['tree']['sha']


def commit(call, repo, entries, message):
    for attempt in range(5):
        branch, parent, base = head(call, repo)
        tree = call(repo, 'git/trees', {'base_tree': base, 'tree': entries})['sha']
        if tree == base:
            return
        sha = call(repo, 'git/commits', {'message': message, 'tree': tree, 'parents': [parent]})['sha']
        try:
            call(repo, f'git/refs/heads/{branch}', {'sha': sha}, 'PATCH')
            return
        except urllib.error.HTTPError as error:
            if error.code != 422 or attempt == 4:
                raise
            time.sleep(5)


def entry(path, sha):
    return {'path': path, 'mode': '100644', 'type': 'blob', 'sha': sha}


def create(org, name):
    body = {'name': name, 'private': False, 'auto_init': True}
    made = org.call('POST', f'/orgs/{sync.ORG}/repos', body) or org.call('POST', '/user/repos', body)
    return str(made['id'])


def rotate(org, state, save):
    renames = []
    for rid, info in list(state['repos'].items()):
        live = org.by_id(rid)
        if not live:
            print(f"parts repo {info['name']} is gone, splitting its files again")
            del state['repos'][rid]
            state['files'] = {k: v for k, v in state['files'].items() if v[3] != rid}
            continue
        for old in (info['name'], live['name']):
            if old not in info['previous']:
                info['previous'].append(old)
        info['name'] = live['name']
        info['bytes'] = max(info['bytes'], live.get('size', 0) * 1024)
        renames.append(info)
    save()
    for info in renames:
        new = secrets.token_hex(8)
        try:
            org.rename(info['name'], new)
            info['name'] = new
        except urllib.error.URLError as error:
            print(f"::warning::could not rename {info['name']}: {error}")
    save()


def place(org, state, size, save):
    for rid, info in state['repos'].items():
        if info['bytes'] + size <= FULL:
            return rid
    name = secrets.token_hex(8)
    rid = create(org, name)
    state['repos'][rid] = {'name': name, 'previous': [], 'bytes': 0}
    save()
    print(f'created parts repo {name}')
    return rid


def explain(error):
    try:
        detail = error.read().decode(errors='replace')[:500]
    except Exception:
        detail = ''
    return f'{error.code} {error.reason} {error.url} {detail}'.replace('\n', ' ')


def split_repo(call, org, source, files, state, save):
    pending, done, failed = {}, {}, []

    def flush():
        for rid, entries in pending.items():
            commit(call, f"{sync.ORG}/{state['repos'][rid]['name']}", entries, 'Add file parts')
        for path, (record, changed) in done.items():
            state['files'][path] = record
            if changed:
                name = state['repos'][record[3]]['name']
                for i in range(1, record[0] + 1):
                    purge.purge(f'{sync.ORG}/{name}@main/{path}.part{i}')
        if done:
            save()
        pending.clear()
        done.clear()

    for path, item in sorted(files.items()):
        size = item.get('size', 0)
        if size <= LIMIT or path == MANIFEST or path.startswith('.'):
            continue
        if DONE_PART.search(path) and size <= CDN_MAX:
            continue
        known = state['files'].get(path)
        if known and known[2] == item['sha']:
            continue
        try:
            count = -(-size // PART)
            rid = known[3] if known else place(org, state, size, save)
            target = f"{sync.ORG}/{state['repos'][rid]['name']}"
            data = call(source, f"git/blobs/{item['sha']}", raw=True)
            entries = pending.setdefault(rid, [])
            for i in range(count):
                chunk = base64.b64encode(data[i * PART:(i + 1) * PART]).decode()
                sha = call(target, 'git/blobs', {'content': chunk, 'encoding': 'base64'})['sha']
                entries.append(entry(f'{path}.part{i + 1}', sha))
            for i in range(count + 1, known[0] + 1 if known else 0):
                entries.append(entry(f'{path}.part{i}', None))
            state['repos'][rid]['bytes'] += size
            done[path] = [count, size, item['sha'], rid], bool(known)
            print(f'{source}: {path} -> {count} parts in {target}')
            flush()
        except urllib.error.HTTPError as error:
            print(f'::warning::{source}: {path}: {explain(error)}')
            failed.append(path)
            pending.clear()
            done.clear()
    return failed


def fit(text, state):
    new = BLOCK.sub('', text)
    new = STREAMING.sub(lambda m: f'{m[1]}new URL({m[2]}{m[3]}{m[2]}, document.baseURI).href', new)
    base = BASE.search(new)
    folder = unquote(base[1]) if base else None
    plain = unquote(new)
    wanted = {k: [v[0], v[1], state['repos'][v[3]]['name']] for k, v in sorted(state['files'].items())
              if (folder and k.startswith(folder)) or f'/{k}' in plain}
    if not wanted:
        return new
    safe = lambda value: json.dumps(value, separators=(',', ':')).replace('<', '\\u003c')
    block = SHIM.replace('__MAP__', safe(wanted)).replace('__OWNER__', safe(sync.ORG))
    for pattern in (r'<head\b[^>]*>\n?', r'<!doctype[^>]*>\n?', r'<html\b[^>]*>\n?'):
        found = re.search(pattern, new, re.I)
        if found:
            return new[:found.end()] + block + new[found.end():]
    return block + new


def fit_pages(state, folder='html'):
    count = 0
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not name.lower().endswith(('.html', '.htm')):
            continue
        with open(path, encoding='utf-8', errors='surrogateescape', newline='') as f:
            old = f.read()
        new = fit(old, state)
        if new != old:
            with open(path, 'w', encoding='utf-8', errors='surrogateescape', newline='') as f:
                f.write(new)
            count += 1
    return count


def git(*args):
    subprocess.run(['git', *args], check=True)


def run(call, org, repo):
    sync.ORG = repo.split('/')[0]
    state = {'repos': {}, 'files': {}}
    if os.path.exists(MANIFEST):
        with open(MANIFEST, encoding='utf-8') as f:
            state = json.load(f)

    def save():
        content = json.dumps(state, indent=1, sort_keys=True) + '\n'
        sha = call(repo, 'git/blobs', {'content': content, 'encoding': 'utf-8'})['sha']
        commit(call, repo, [entry(MANIFEST, sha)], 'Update split file list')

    rotate(org, state, save)
    with open('redir.json', encoding='utf-8') as f:
        storage = [f"{sync.ORG}/{r['name']}" for r in json.load(f).get('repos', {}).values()]
    seen, complete = set(), True
    for source in [repo, *storage]:
        try:
            files = dict(walk(call, source, head(call, source)[2]))
            seen |= set(files)
            if split_repo(call, org, source, files, state, save):
                complete = False
        except urllib.error.HTTPError as error:
            complete = False
            print(f'::warning::{source}: {explain(error)}')
    if complete:
        stale = [k for k in state['files'] if k not in seen]
        for k in stale:
            del state['files'][k]
        if stale:
            save()
    return state, complete


def main():
    if not os.environ.get('GH_TOKEN'):
        raise SystemExit('Add the GDATA_TOKEN secret first')
    repo = api_name(os.environ['GITHUB_REPOSITORY_ID'])
    state, complete = run(api, sync.Org(), repo)

    git('pull', '-q', '--rebase', 'origin', 'main')
    print('updated', fit_pages(state), 'pages')
    git('add', '-u', 'html')
    if subprocess.run(['git', 'diff', '--cached', '--quiet']).returncode:
        git('commit', '-qm', 'Load split files in game pages')
        for attempt in range(5):
            if not subprocess.run(['git', 'push', '-q', 'origin', 'HEAD:main']).returncode:
                break
            git('pull', '-q', '--rebase', '-X', 'theirs', 'origin', 'main')
        else:
            raise SystemExit('could not push pages')
    if not complete:
        raise SystemExit('some repos could not be split, see warnings')


def api_name(rid):
    request = urllib.request.Request(f'https://api.github.com/repositories/{rid}', headers={
        'Authorization': 'Bearer ' + os.environ['GH_TOKEN'], 'User-Agent': 'split'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)['full_name']


if __name__ == '__main__':
    main()
