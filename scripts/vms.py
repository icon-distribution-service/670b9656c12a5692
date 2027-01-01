import hashlib
import os
import secrets
import shutil
import tempfile
import time
import urllib.request
import zipfile

import sync
from sync import git, load, save

CHUNK = 2 * 1024**2
BATCH = 500 * 1024**2
MIN_BYTES = 50 * 1024**2
DEBIAN = 'https://cdimage.debian.org/cdimage/archive/9.8.0-live/i386/iso-hybrid/'
MX = 'https://sourceforge.net/projects/mx-linux/files/Old/MX-18.2/'
IMAGES = [
    {'id': 'reactos', 'name': 'ReactOS', 'memory_mb': 512, 'catalog': ['ReactOS-0.4.11'],
     'url': 'https://sourceforge.net/projects/reactos/files/ReactOS/0.4.15/ReactOS-0.4.15-x86-live.zip/download'},
    {'id': 'mx-18.2', 'name': 'MX Linux 18.2', 'memory_mb': 1024, 'catalog': ['MX-18.2_386'],
     'url': MX + 'MX-18.2_386.iso/download', 'sums': MX + 'MX-18.2_386.iso.sha256/download'},
    {'id': 'debian-9.8', 'name': 'Debian 9.8', 'memory_mb': 1024, 'catalog': ['debian-9.8.0-i386-DVD-1'],
     'url': DEBIAN + 'debian-live-9.8.0-i386-lxde.iso', 'sums': DEBIAN + 'SHA256SUMS'},
]


def download(url, path, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Wget/1.21'})
            with urllib.request.urlopen(req, timeout=120) as res, open(path, 'wb') as f:
                shutil.copyfileobj(res, f, 1 << 20)
            return
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(5 * (i + 1))


def digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def fetch_iso(image, work):
    path = os.path.join(work, 'download')
    download(image['url'], path)
    if '.zip/' in image['url']:
        with zipfile.ZipFile(path) as z:
            member = max((m for m in z.infolist() if m.filename.lower().endswith('.iso')), key=lambda m: m.file_size)
            iso = os.path.join(work, 'image.iso')
            with z.open(member) as src, open(iso, 'wb') as out:
                shutil.copyfileobj(src, out, 1 << 20)
        os.remove(path)
        path = iso
    if os.path.getsize(path) < MIN_BYTES:
        raise ValueError('download is too small to be a disk image')
    sha = digest(path)
    if image.get('sums'):
        sums = os.path.join(work, 'sums')
        download(image['sums'], sums)
        with open(sums) as f:
            if sha not in f.read().lower().split():
                raise ValueError('checksum does not match')
    return path, sha


def split(iso, repo, image, commit):
    folder = os.path.join(repo, 'images', image['id'])
    size, offset, pending = os.path.getsize(iso), 0, 0
    with open(iso, 'rb') as f:
        for block in iter(lambda: f.read(CHUNK), b''):
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, f'disk-{offset}-{offset + CHUNK}.iso'), 'wb') as out:
                out.write(block.ljust(CHUNK, b'\0'))
            offset += CHUNK
            pending += CHUNK
            if pending >= BATCH:
                commit(f'Add {image["id"]} parts')
                pending = 0
    commit(f'Add {image["id"]}')
    return size


def vm_repo(org, redir):
    repos = redir.setdefault('repos', {})
    for rid, r in list(repos.items()):
        if r.get('vms'):
            info = org.by_id(rid)
            if info:
                return rid, info['name']
            repos.pop(rid)
    name = secrets.token_hex(8)
    rid = str(org.create(name)['id'])
    repos[rid] = {'name': name, 'previous': [], 'bytes': 0, 'sources': [], 'vms': True}
    save('redir.json', redir)
    sync.commit(f'Add VM repo {name}')
    return rid, name


def clone(name):
    d = tempfile.mkdtemp(prefix='vms-')
    git('clone', '-q', '--depth', '1', '--filter=blob:none', '--no-checkout', f'{sync.GIT_BASE}/{sync.ORG}/{name}.git', d)
    git('sparse-checkout', 'set', '--no-cone', '/manifest.json', cwd=d)
    if git('ls-remote', '--heads', 'origin', cwd=d):
        git('checkout', '-q', 'main', cwd=d)
    else:
        git('symbolic-ref', 'HEAD', 'refs/heads/main', cwd=d)
    return d


def main():
    org = sync.Org()
    redir = load('redir.json', {})
    sync.identify(redir)
    rid, name = vm_repo(org, redir)
    d = clone(name)
    manifest = load(os.path.join(d, 'manifest.json'), {'images': {}})
    failed = []

    def commit(msg):
        sync.commit(msg, d)

    for image in IMAGES:
        if image['id'] in manifest['images']:
            continue
        with tempfile.TemporaryDirectory() as work:
            try:
                iso, sha = fetch_iso(image, work)
            except Exception as e:
                print(f'::error::{image["id"]}: {e}')
                failed.append(image['id'])
                continue
            size = split(iso, d, image, commit)
        manifest['images'][image['id']] = {
            'name': image['name'], 'catalog': image['catalog'], 'memory_mb': image['memory_mb'],
            'url': f'images/{image["id"]}/disk.iso', 'size': size, 'chunk': CHUNK, 'sha256': sha}
        save(os.path.join(d, 'manifest.json'), manifest)
        commit(f'List {image["id"]}')
        print(image['id'], size // 1024**2, 'MB')

    total = sum((v['size'] + CHUNK - 1) // CHUNK * CHUNK for v in manifest['images'].values())
    redir['repos'][rid].update(name=name, bytes=total)
    save('redir.json', redir)
    save('vms/forward.json', {'id': int(rid), 'repo': f'{sync.ORG}/{name}'})
    sync.commit('Update VM forward')
    shutil.rmtree(d, ignore_errors=True)
    if failed:
        raise SystemExit('images not added: ' + ', '.join(failed))


if __name__ == '__main__':
    main()
