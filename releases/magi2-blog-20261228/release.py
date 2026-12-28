import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp


SOURCE = Path(__file__).resolve().parent
ARTICLE = 'blog/magi-2-video-iz-teksta-i-foto/'
FILES = [ARTICLE + f for f in ('cover.webp', 'magi-2-robot-nabex.mp4', 'index.html')] + [
    'blog/index.html', 'ai-video-generator/index.html', 'sitemap.xml',
]


def digest(data):
    return sha256(data).hexdigest() if data is not None else None


def current(path):
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise ValueError(f'Unexpected symlink: {path}')
    return path.read_bytes() if path.exists() else None


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix='.magi2-release-', delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            temporary.write(data)
            temporary.close()
            temporary_path.chmod(0o644)
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('/var/www/nabex-site'))
    parser.add_argument('--backup-parent', type=Path, default=Path('/root'))
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if not (root / 'robots.txt').is_file():
        raise ValueError('The destination does not look like the public NABEX site')
    manifest = json.loads((SOURCE / 'manifest.json').read_bytes())
    if [item['name'] for item in manifest] != FILES:
        raise ValueError('Unexpected release file list')

    changes = []
    for item in manifest:
        name = item['name']
        payload = (SOURCE / 'site' / name).read_bytes()
        if len(payload) != item['size'] or digest(payload) != item['sha256']:
            raise ValueError(f'Release payload mismatch: {name}')
        before = current(root / name)
        if digest(before) == item['sha256']:
            continue
        if digest(before) != item['before']:
            raise ValueError(f'Live file changed since capture: {name}')
        changes.append((name, before, payload))

    print('Verified:', ', '.join(FILES), flush=True)
    if not args.apply or not changes:
        print(f'Pending writes: {len(changes)}', flush=True)
        return

    backup = Path(mkdtemp(prefix='nabex-magi2-blog-', dir=args.backup_parent))
    for name, before, _ in changes:
        if before is not None:
            atomic_write(backup / name, before)
    updated = []
    try:
        for name, before, payload in changes:
            path = root / name
            if current(path) != before:
                raise ValueError(f'Live file changed during release: {name}')
            atomic_write(path, payload)
            updated.append((path, before, payload))
        for path, _, payload in updated:
            if current(path) != payload:
                raise ValueError(f'Post-write check failed: {path}')
    except Exception:
        for path, before, payload in reversed(updated):
            if current(path) != payload:
                continue
            if before is None:
                path.unlink()
            else:
                atomic_write(path, before)
        raise
    print(f'Published {len(updated)} files. Backup: {backup}', flush=True)


if __name__ == '__main__':
    main()
