from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import socket
import tempfile
from urllib.request import urlopen


PATHS = ('blog/ozvuchka-video-svoim-tekstom/index.html', 'blog/index.html', 'sitemap.xml')
LIVE = Path('/var/www/nabex-site')


def digest(data):
    return sha256(data).hexdigest() if data is not None else None


def current(path):
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise ValueError(f'Unexpected symlink: {path}')
    return path.read_bytes() if path.exists() else None


def atomic(path, data, reference):
    path.parent.mkdir(exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.nabex-voiceover-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        st = reference.stat()
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            os.chown(name, st.st_uid, st.st_gid)
        os.chmod(name, st.st_mode & 0o777)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def main():
    parser = ArgumentParser()
    parser.add_argument('--commit')
    parser.add_argument('--local-bundle', type=Path)
    parser.add_argument('--root', type=Path, default=LIVE)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if args.local_bundle:
        if args.root == LIVE or args.commit:
            parser.error('The local bundle is for a fixture directory only')
        fetch = lambda name: (args.local_bundle / name).read_bytes()
    else:
        if not re.fullmatch(r'[a-f0-9]{40}', args.commit or ''):
            parser.error('A full commit SHA is required')
        if args.root != LIVE or socket.gethostname() != 'nsk-1-vm-jfgc':
            raise RuntimeError('Unexpected NABEX site server')
        prefix = f'https://raw.githubusercontent.com/sonimz1307-pixel/AstraBot/{args.commit}/releases/voiceover-blog-20270102/'

        def fetch(name):
            with urlopen(prefix + name, timeout=15) as reply:
                data = reply.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise ValueError('Unexpected release payload size')
            return data

    manifest = json.loads(fetch('manifest.json'))
    if tuple(item['name'] for item in manifest) != PATHS:
        raise ValueError('Unexpected release files')
    changes = []
    for item in manifest:
        name = item['name']
        path = args.root / name
        payload = fetch('site/' + name)
        if len(payload) != item['size'] or digest(payload) != item['sha256']:
            raise ValueError(f'Release payload mismatch: {name}')
        before = current(path)
        if before == payload:
            continue
        if digest(before) != item['before']:
            raise ValueError(f'Live file changed since capture: {name}')
        changes.append((path, before, payload))
    print('VOICEOVER_BLOG_PREFLIGHT', len(changes), flush=True)
    if not args.apply or not changes:
        return

    backup = Path(tempfile.mkdtemp(prefix='nabex-voiceover-blog-', dir='/var/backups' if not args.local_bundle else None))
    for path, before, _ in changes:
        if before is not None:
            saved = backup / path.relative_to(args.root)
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, saved)
    written = []
    try:
        for path, before, payload in changes:
            if current(path) != before:
                raise ValueError(f'Concurrent blog change: {path.name}')
            atomic(path, payload, path if before is not None else args.root / 'blog/index.html')
            written.append((path, before, payload))
        for path, _, payload in written:
            if current(path) != payload:
                raise RuntimeError(f'Post-write verification failed: {path.name}')
    except Exception:
        for path, before, payload in reversed(written):
            if current(path) != payload:
                continue
            if before is None:
                path.unlink()
            else:
                atomic(path, before, backup / path.relative_to(args.root))
        raise
    print('VOICEOVER_BLOG_PUBLISHED', len(written), backup, flush=True)


if __name__ == '__main__':
    main()
