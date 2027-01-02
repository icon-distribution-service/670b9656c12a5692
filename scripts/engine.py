import os
import shutil
import sys

import sync
import vms
from sync import git, load, save

MAX_FILE = 99 * 1024**2


def vm_repo(org, redir):
    for rid, r in redir.get('repos', {}).items():
        if r.get('vms'):
            info = org.by_id(rid)
            if info:
                return info['name']
    raise SystemExit('no VM repo yet, run Sync VM images first')


def main(built):
    org = sync.Org()
    redir = load('redir.json', {})
    sync.identify(redir)
    names = sorted(os.listdir(built))
    large = [n for n in names if os.path.getsize(os.path.join(built, n)) > MAX_FILE]
    if large:
        raise SystemExit('too large for GitHub: ' + ', '.join(large))
    d = vms.clone(vm_repo(org, redir))
    git('sparse-checkout', 'set', '--no-cone', '/engine/', cwd=d)
    folder = os.path.join(d, 'engine')
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(built, folder)
    save(os.path.join(folder, 'engine.json'), {'arch': 'x86_64', 'commit': os.environ['QEMU_COMMIT'], 'files': names})
    sync.commit('Update x86_64 engine', d)
    shutil.rmtree(d, ignore_errors=True)


if __name__ == '__main__':
    main(sys.argv[1])
