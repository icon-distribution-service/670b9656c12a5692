import gzip
import io
import json
import os
import secrets
import shutil
import tarfile
import time
import urllib.request

import sync
from sync import git, load, save
from pages import clone

WEBLLM = '0.2.89'
RUNTIME = f'https://registry.npmjs.org/@mlc-ai/web-llm/-/web-llm-{WEBLLM}.tgz'
LIBS = 'https://raw.githubusercontent.com/mlc-ai/binary-mlc-llm-libs/main/web-llm-models/v0_2_87/base/'
MODELS = {
    'fast': ('SmolLM2-360M-Instruct-q4f16_1-MLC', 'SmolLM2-360M-Instruct-q4f16_1_cs1k-webgpu.wasm', ['shader-f16']),
    'compat': ('SmolLM2-360M-Instruct-q4f32_1-MLC', 'SmolLM2-360M-Instruct-q4f32_1_cs1k-webgpu.wasm', []),
    'smart': ('Qwen3-0.6B-q4f16_1-MLC', 'Qwen3-0.6B-q4f16_1_cs1k-webgpu.wasm', ['shader-f16']),
}
SKIP = ('.gitattributes', 'README.md', 'logs.txt')
MAX_FILE = 99 * 1024**2


def fetch(url, path=None, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'llm-sync'})
            with urllib.request.urlopen(req, timeout=120) as res:
                if not path:
                    return res.read()
                with open(path + '.part', 'wb') as f:
                    shutil.copyfileobj(res, f, 1 << 20)
            os.replace(path + '.part', path)
            return None
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(3 * (i + 1))


def llm_repo(org, redir):
    repos = redir.setdefault('repos', {})
    for rid, r in list(repos.items()):
        if r.get('llm'):
            info = org.by_id(rid)
            if info:
                return rid, info['name']
            repos.pop(rid)
    name = secrets.token_hex(8)
    rid = str(org.create(name)['id'])
    repos[rid] = {'name': name, 'previous': [], 'bytes': 0, 'sources': [], 'llm': True}
    save('redir.json', redir)
    sync.commit(f'Add model repo {name}')
    return rid, name


def pack(d, rel, load_bytes):
    path = os.path.join(d, rel)
    if not os.path.exists(path + '.gz'):
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            load_bytes(path)
        with open(path, 'rb') as f:
            data = f.read()
        small = gzip.compress(data, 9, mtime=0)
        if len(small) < len(data) * 0.95:
            with open(path + '.gz', 'wb') as f:
                f.write(small)
            os.remove(path)
    gz = os.path.exists(path + '.gz')
    rel, path = (rel + '.gz', path + '.gz') if gz else (rel, path)
    size = os.path.getsize(path)
    if size > MAX_FILE:
        raise SystemExit(f'{rel} is too large for GitHub')
    return {'path': rel, 'bytes': size, 'gz': gz}


def unpack_runtime(path):
    with tarfile.open(fileobj=io.BytesIO(fetch(RUNTIME)), mode='r:gz') as tar:
        data = tar.extractfile('package/lib/index.js').read()
    with open(path, 'wb') as f:
        f.write(data)


def model(d, mid, lib, features):
    api = f'https://huggingface.co/api/models/mlc-ai/{mid}/tree/main'
    names = [e['path'] for e in json.loads(fetch(api)) if e['type'] == 'file' and e['path'] not in SKIP]
    if 'tensor-cache.json' not in names or 'mlc-chat-config.json' not in names:
        raise SystemExit(f'{mid} is missing its manifest files')
    files = []
    for name in names:
        url = f'https://huggingface.co/mlc-ai/{mid}/resolve/main/{name}'
        files.append({'name': name, **pack(d, f'models/{mid}/{name}', lambda path: fetch(url, path))})
    return {'id': mid, 'features': features, 'files': files,
            'lib': {'name': lib, **pack(d, f'lib/{lib}', lambda path: fetch(LIBS + lib, path))}}


def main():
    org = sync.Org()
    redir = load('redir.json', {})
    sync.identify(redir)
    rid, name = llm_repo(org, redir)
    d = clone(name)
    manifest = {'runtime': pack(d, f'runtime/web-llm-{WEBLLM}.bin', unpack_runtime), 'models': {}}
    sync.commit('Add runtime', d)
    for tier, spec in MODELS.items():
        manifest['models'][tier] = model(d, *spec)
        sync.commit(f'Add {spec[0]}', d)
        print(tier, sum(f['bytes'] for f in manifest['models'][tier]['files']) // 1024**2, 'MB')
    save(os.path.join(d, 'manifest.json'), manifest)
    sync.commit('Update manifest', d)
    total = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(d) if '.git' not in r.split(os.sep) for f in fs)
    redir['repos'][rid].update(name=name, bytes=total)
    save('redir.json', redir)
    save('llm/forward.json', {'id': int(rid), 'repo': f'{sync.ORG}/{name}'})
    sync.commit('Update model forward')
    shutil.rmtree(d, ignore_errors=True)


if __name__ == '__main__':
    main()
