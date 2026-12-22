"""Publish only a reviewed blog commit after checking the live file baseline.

Dry run by default. Run on nabex-site-new; never deploy the whole frontend.
"""
from pathlib import Path, PurePosixPath
from urllib.request import urlopen
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile

ROOT = Path('/var/www/nabex-site')
BLOG = ROOT / 'blog'

def digest(data):
    return hashlib.sha256(data).hexdigest()

def target_path(relative):
    name = PurePosixPath(relative)
    if name.is_absolute() or '..' in name.parts or not name.parts:
        raise ValueError('Invalid blog path')
    target = BLOG.joinpath(*name.parts)
    for item in (BLOG, *target.parents, target):
        if item.is_symlink():
            raise ValueError(f'Symlink is not a release target: {item}')
    if not target.resolve().is_relative_to(BLOG.resolve()):
        raise ValueError('Release target escaped the blog directory')
    return target

def replace_file(target, data, reference):
    handle, temporary = tempfile.mkstemp(prefix='.blog-release-', dir=target.parent)
    try:
        with os.fdopen(handle, 'wb') as stream:
            stream.write(data)
        st = reference.stat()
        os.chmod(temporary, st.st_mode & 0o777)
        os.chown(temporary, st.st_uid, st.st_gid)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch('[0-9a-f]{40}', args.commit):
        parser.error('Provide the full reviewed commit SHA')
    url = f'https://codeload.github.com/sonimz1307-pixel/AstraBot/tar.gz/{args.commit}'
    print('FETCHING PINNED BLOG ARCHIVE', args.commit, flush=True)
    with urlopen(url, timeout=30) as response:
        data = response.read(64 * 1024 * 1024 + 1)
    if len(data) > 64 * 1024 * 1024:
        raise RuntimeError('Release archive exceeds the size limit')
    archive = tarfile.open(fileobj=io.BytesIO(data), mode='r:gz')
    roots = {PurePosixPath(member.name).parts[0] for member in archive.getmembers() if member.name}
    if len(roots) != 1:
        raise RuntimeError('Unexpected repository archive structure')
    prefix = next(iter(roots)) + '/'
    def fetch(path):
        member = archive.getmember(prefix + path)
        if not member.isfile() or member.size > 2 * 1024 * 1024:
            raise RuntimeError(f'Invalid blog archive member: {path}')
        with archive.extractfile(member) as stream:
            return stream.read()
    manifest = json.loads(fetch('docs/blog-source-manifest.json'))
    payment = ROOT / 'nabex-payments.js'
    payment_before = digest(payment.read_bytes())
    release = {}
    previous = {}
    for relative, entry in manifest['files'].items():
        target = target_path(relative)
        current = target.read_bytes() if target.exists() else None
        expected = entry.get('captured_sha256')
        if expected is None and entry.get('origin') != 'authored theme asset':
            expected = entry['sha256']
        actual = digest(current) if current is not None else None
        allowed = {expected, entry['sha256']}
        if entry.get('previous_release_sha256'):
            allowed.add(entry['previous_release_sha256'])
        if actual not in allowed:
            raise RuntimeError(f'Live baseline changed; stop without writes: {relative}')
        data = fetch('web_workspace_frontend/blog/' + relative)
        if digest(data) != entry['sha256'] or len(data) != entry['bytes']:
            raise RuntimeError(f'Download integrity mismatch: {relative}')
        if current != data:
            release[relative] = data
            previous[relative] = current
    archive.close()
    if digest(payment.read_bytes()) != payment_before:
        raise RuntimeError('Payment file changed during preflight; no blog writes performed')
    print('PREFLIGHT OK', len(release), 'changed blog files', flush=True)
    if not args.apply or not release:
        return
    backup = Path(tempfile.mkdtemp(prefix='nabex-blog-release-', dir='/root'))
    for relative, current in previous.items():
        if current is not None:
            saved = backup / relative
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target_path(relative), saved)
    (backup / 'release.json').write_text(json.dumps({'commit':args.commit,'files':list(release)}, indent=2))
    written = []
    try:
        # Publish shared assets before the HTML that references them.
        for relative in sorted(release, key=lambda p: p.endswith('.html')):
            target = target_path(relative)
            current = target.read_bytes() if target.exists() else None
            if current != previous[relative]:
                raise RuntimeError(f'Concurrent blog change: {relative}')
            reference = target if target.exists() else BLOG / 'index.html'
            replace_file(target, release[relative], reference)
            written.append(relative)
        assert digest(payment.read_bytes()) == payment_before, 'Payment file changed during release'
        for relative, data in release.items():
            assert target_path(relative).read_bytes() == data, relative
    except Exception:
        for relative in reversed(written):
            target = target_path(relative)
            if target.read_bytes() != release[relative]:
                print('Concurrent edit left untouched:', relative, flush=True)
                continue
            if previous[relative] is None:
                target.unlink()
            else:
                replace_file(target, previous[relative], backup / relative)
        print('BLOG ROLLBACK', backup, flush=True)
        raise
    print('BLOG PUBLISHED', args.commit, backup, 'PAYMENT UNCHANGED', payment_before, flush=True)

if __name__ == '__main__':
    main()
