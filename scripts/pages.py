import hashlib
import io
import json
import os
import re
import secrets
import shutil
import tempfile
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from PIL import Image

import sync
from sync import git, load, save

UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'
IMG = 'https://image.tmdb.org/t/p/'
LIMIT = 45 * 1024**2
SHELVES = [('trending', 0, 'Trending Now'), ('pop', 132, 'Pop'), ('hiphop', 116, 'Hip-Hop & Rap'),
           ('rock', 152, 'Rock'), ('dance', 113, 'Dance & EDM'), ('rnb', 165, 'R&B & Soul'),
           ('latin', 197, 'Latin'), ('electro', 106, 'Electronic'), ('country', 84, 'Country'),
           ('alternative', 85, 'Alternative Rock'), ('house', None, 'House'), ('techno', None, 'Techno'),
           ('trap', None, 'Trap'), ('reggaeton', None, 'Reggaeton'), ('indie', None, 'Indie'),
           ('metal', 464, 'Metal'), ('jazz', 129, 'Jazz & Blues'), ('ambient', None, 'Ambient'),
           ('classical', 98, 'Classical'), ('reggae', 144, 'Reggae')]
PROVIDERS = {'movie': '8 2 10 15 337 1899 531 99 283 257 526 43'.split(),
             'tv': '8 350 10 531 15 1899 318 337 283 99 328'.split()}
EDITOR = {
    'movie': '9342 293 370172 661374 207 378785 335984 13353 27205 106646 334533 693134 765245 264660 92591 976893 13187 11527 120 157336 762 666243 545611 329 330459 279 823219 22 18971 26388 152601 11886 1362 578 78 348'.split(),
    'tv': '456 73021 1434 1695 1408 93740 60625 1396 44217 90228 13916 71912 61222 93405 87108 105248 82738 615 4625 513 110948 110492 125988 87917 42009 86831 261579'.split()}


def fetch(url, headers=None, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=30) as res:
                return res.read()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def api(url, headers=None):
    data = json.loads(fetch(url, headers))
    if isinstance(data, dict) and data.get('error'):
        raise ValueError(f'API error from {url}')
    return data


def music(old):
    shelves, fresh = {}, 0
    for sid, genre, title in SHELVES:
        try:
            url = (f'https://api.deezer.com/chart/{genre}/tracks?limit=30' if genre is not None
                   else 'https://api.deezer.com/search?' + urllib.parse.urlencode({'q': title + ' hits', 'limit': 30}))
            tracks, seen = [], set()
            for t in api(url).get('data') or []:
                if not t.get('id') or not t.get('title') or t['id'] in seen:
                    continue
                seen.add(t['id'])
                album = t.get('album') or {}
                tracks.append({'id': t['id'], 'title': t['title'], 'titleShort': t.get('title_short') or t['title'],
                               'artist': (t.get('artist') or {}).get('name', ''), 'album': album.get('title', ''),
                               'cover': album.get('cover_medium') or album.get('cover') or '',
                               'duration': t.get('duration')})
            if not tracks:
                raise ValueError('empty shelf')
            shelves[sid] = tracks
            fresh += 1
        except Exception as e:
            print(f'music {sid}: {e}')
            if sid in old:
                shelves[sid] = old[sid]
        time.sleep(0.25)
    if not fresh:
        raise SystemExit('no music shelf could be fetched')
    return {'shelves': shelves}


def tmdb_token():
    if os.environ.get('TMDB_TOKEN'):
        return os.environ['TMDB_TOKEN'].strip()
    for site in ('https://aether.cx/', 'https://cdn.jsdelivr.net/gh/rtischeduler/Aether-@main/ref/aether.cx/'):
        try:
            page = fetch(site if site == 'https://aether.cx/' else site + 'index.html').decode()
            src = re.search(r'<script[^>]*\ssrc=["\']([^"\']*assets/index-[^"\']+\.js)["\']', page, re.I)
            if not src:
                continue
            code = fetch(urllib.parse.urljoin(site, src[1].lstrip('./'))).decode()
            key = re.search(r'TMDB_READ_API_KEY\s*:\s*"(eyJ[\w.\-]+)"', code)
            if key:
                return key[1]
        except Exception as e:
            print(f'token from {site}: {e}')
    raise SystemExit('no TMDB token, add the TMDB_TOKEN secret')


def tv():
    token = tmdb_token()
    items, rows, genres, editor = {}, {}, {}, {}

    def tmdb(path, **params):
        query = urllib.parse.urlencode({'language': 'en-US', **params})
        return api(f'https://api.themoviedb.org/3{path}?{query}',
                   {'accept': 'application/json', 'authorization': 'Bearer ' + token})

    def keep(r, kind):
        key = f"{kind}:{r['id']}"
        items[key] = {'id': r['id'], 'media_type': kind, 'title': r.get('title') or r.get('name'),
                      'poster_path': IMG + 'w342' + r['poster_path'],
                      'backdrop_path': IMG + 'w1280' + r['backdrop_path'] if r.get('backdrop_path') else '',
                      'release_date': r.get('release_date') or r.get('first_air_date') or '',
                      'vote_average': r.get('vote_average'), 'overview': r.get('overview') or ''}
        return key

    def row(kind, path, params=None, pages=1):
        params = params or {}
        keys = []
        try:
            for page in range(1, pages + 1):
                for r in tmdb(path, **params, page=page).get('results') or []:
                    if r.get('poster_path'):
                        key = keep(r, r.get('media_type') or kind)
                        if key not in keys:
                            keys.append(key)
        except Exception as e:
            print(f'tv {path}: {e}')
            return
        if keys:
            rows[f'{path}?{urllib.parse.urlencode(params)}'] = keys

    for kind in ('movie', 'tv'):
        row(kind, f'/trending/{kind}/week', pages=3)
        row(kind, f'/discover/{kind}', {'sort_by': 'popularity.desc'})
        row(kind, f'/discover/{kind}', {'sort_by': 'vote_average.desc', 'vote_count.gte': '1000' if kind == 'movie' else '500'})
        if kind == 'tv':
            row(kind, '/discover/tv', {'with_origin_country': 'KR', 'with_original_language': 'ko'})
        for provider in PROVIDERS[kind]:
            row(kind, f'/discover/{kind}', {'with_watch_providers': provider, 'watch_region': 'US'})
        genres[kind] = [{'id': str(g['id']), 'name': g['name']} for g in tmdb(f'/genre/{kind}/list')['genres']]
        for genre in genres[kind]:
            row(kind, f'/discover/{kind}', {'with_genres': genre['id']})
        editor[kind] = []
        for tid in EDITOR[kind]:
            try:
                r = tmdb(f'/{kind}/{tid}')
                if r.get('poster_path'):
                    editor[kind].append(keep(r, kind))
            except Exception as e:
                print(f'tv editor {kind}:{tid}: {e}')
    if len(rows) < 20:
        raise SystemExit('too few TV rows fetched')
    return {'items': items, 'rows': rows, 'genres': genres, 'editor': editor}


def art_name(url):
    return hashlib.sha1(url.encode()).hexdigest()[:16] + '.webp'


def shrink(data):
    out = io.BytesIO()
    Image.open(io.BytesIO(data)).convert('RGB').save(out, 'WEBP', quality=72, method=4)
    return out.getvalue()


def download(folder, urls):
    os.makedirs(folder, exist_ok=True)
    wanted = {art_name(u): u for u in urls if u}
    for name in os.listdir(folder):
        if name not in wanted:
            os.remove(os.path.join(folder, name))

    def one(item):
        name, url = item
        path = os.path.join(folder, name)
        if os.path.exists(path):
            return
        try:
            data = fetch(url, tries=3)
            if len(data) > 64:
                with open(path, 'wb') as f:
                    f.write(shrink(data))
        except Exception as e:
            print(f'art {url}: {e}')

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, wanted.items()))


def size_of(folder):
    return sum(os.path.getsize(os.path.join(d, f)) for d, _, files in os.walk(folder) for f in files)


def pages_repo(org, redir):
    repos = redir.setdefault('repos', {})
    for rid, r in list(repos.items()):
        if r.get('pages'):
            info = org.by_id(rid)
            if info:
                return rid, info['name']
            repos.pop(rid)
    name = secrets.token_hex(8)
    rid = str(org.create(name)['id'])
    repos[rid] = {'name': name, 'previous': [], 'bytes': 0, 'sources': [], 'pages': True}
    save('redir.json', redir)
    sync.commit(f'Add pages repo {name}')
    return rid, name


def clone(name):
    d = tempfile.mkdtemp(prefix='pages-')
    git('clone', '-q', '--depth', '1', f'{sync.GIT_BASE}/{sync.ORG}/{name}.git', d)
    if git('ls-remote', '--heads', 'origin', cwd=d):
        git('checkout', '-q', 'main', cwd=d)
    else:
        git('symbolic-ref', 'HEAD', 'refs/heads/main', cwd=d)
    for k in ('user.name', 'user.email'):
        git('config', k, git('config', k).strip(), cwd=d)
    return d


def main():
    org = sync.Org()
    redir = load('redir.json', {})
    sync.identify(redir)
    rid, name = pages_repo(org, redir)
    d = clone(name)
    tv_dir, music_dir = os.path.join(d, 'pages/TV'), os.path.join(d, 'pages/Music')

    songs = music(load(os.path.join(music_dir, 'source.json'), {}).get('shelves', {}))
    shows = tv()
    save(os.path.join(music_dir, 'source.json'), songs)

    posters = [i['poster_path'] for i in shows['items'].values()]
    featured = [k for path, keys in shows['rows'].items() if path.startswith('/trending/') for k in keys[:20]]
    featured += [k for keys in shows['editor'].values() for k in keys]
    backdrops = {shows['items'][k]['backdrop_path'].replace('/w1280/', '/w780/')
                 for k in featured if shows['items'][k]['backdrop_path']}
    tracks = [t for shelf in songs['shelves'].values() for t in shelf]

    download(os.path.join(tv_dir, 'art'), posters + sorted(backdrops))
    download(os.path.join(music_dir, 'art'), [t['cover'] for t in tracks])
    total = size_of(tv_dir) + size_of(music_dir)
    print(f'{total / 1024**2:.1f} MB in {name}')
    if total > LIMIT:
        raise SystemExit('art is over the jsDelivr package limit, not publishing')

    sync.commit('Update page art', d)
    sha = git('rev-parse', 'HEAD', cwd=d).strip()
    base = f'https://cdn.jsdelivr.net/gh/{sync.ORG}/{name}@{sha}/pages'

    def hosted(kind, url):
        file = art_name(url)
        if url and os.path.exists(os.path.join(d, 'pages', kind, 'art', file)):
            return f'{base}/{kind}/art/{file}'
        return url

    for item in shows['items'].values():
        item['poster_path'] = hosted('TV', item['poster_path'])
        small = item['backdrop_path'].replace('/w1280/', '/w780/')
        if small in backdrops and hosted('TV', small) != small:
            item['backdrop_path'] = hosted('TV', small)
    for t in tracks:
        t['cover'] = hosted('Music', t['cover'])

    for folder, data in ((tv_dir, shows), (music_dir, songs)):
        with open(os.path.join(folder, 'catalog.json'), 'w') as f:
            json.dump(data, f, separators=(',', ':'))
    sync.commit('Update page catalogs', d)

    redir['repos'][rid].update(name=name, bytes=total)
    save('redir.json', redir)
    save('pages/forward.json', {'id': int(rid), 'repo': f'{sync.ORG}/{name}'})
    sync.commit('Update pages forward')
    shutil.rmtree(d, ignore_errors=True)


if __name__ == '__main__':
    main()
