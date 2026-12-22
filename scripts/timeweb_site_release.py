"""Validate or restore the recorded Timeweb frontend; never write payment files."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile

REPO = Path(__file__).resolve().parents[1]
RELEASE = REPO / 'production/timeweb'
DESTINATION = Path('/var/www/nabex-site')
BACKUPS = Path('/root')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def safe_name(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or '..' in path.parts or '\\' in name or any(p.startswith('.') for p in path.parts):
        raise ValueError('Unsafe release path: ' + name)
    return path


def release_data():
    manifest = json.loads((RELEASE / 'manifest.json').read_text())
    protected = manifest['protected_files']
    if 'nabex-payments.js' not in protected or set(protected) & set(manifest['files']):
        raise ValueError('Payment protection is missing or overlaps the payload')
    payload = {}
    for name, entry in manifest['files'].items():
        safe_name(name)
        path = RELEASE / 'site' / name
        if path.is_symlink() or any(p.is_symlink() for p in path.parents):
            raise ValueError('Symlink in source: ' + name)
        data = path.read_bytes()
        if len(data) != entry['bytes'] or sha(data) != entry['sha256']:
            raise ValueError('Release integrity failed: ' + name)
        payload[name] = data
    for name in protected:
        safe_name(name)
    return manifest, payload


def target_file(root, name):
    safe_name(name)
    path = root / name
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise ValueError('Symlink in destination: ' + name)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Destination escapes site root')
    return path


def check_protected(root, manifest):
    for name, expected in manifest['protected_files'].items():
        if sha(target_file(root, name).read_bytes()) != expected:
            raise ValueError('Protected payment file differs; no writes performed: ' + name)


def atomic_write(path, data, reference):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.nabex-release-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        st = reference.stat()
        os.chmod(tmp, st.st_mode & 0o777 if reference.is_file() else 0o644)
        if hasattr(os, 'chown'):
            os.chown(tmp, st.st_uid, st.st_gid)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def publish(apply=False, root=None, backup_root=None):
    root = DESTINATION if root is None else Path(root)
    backup_root = BACKUPS if backup_root is None else Path(backup_root)
    if not root.is_dir() or root.resolve() == Path(root.anchor):
        raise ValueError('Expected an existing website directory')
    manifest, payload = release_data()
    check_protected(root, manifest)
    before, changes = {}, []
    for name, data in payload.items():
        path = target_file(root, name)
        old = path.read_bytes() if path.exists() else None
        before[name] = old
        entry = manifest['files'][name]
        allowed = {entry['sha256']}
        if entry.get('previous_sha256'):
            allowed.add(entry['previous_sha256'])
        if old is not None and sha(old) not in allowed:
            raise ValueError('Concurrent or unrecorded website change: ' + name)
        if old != data:
            changes.append(name)
    print('PREFLIGHT OK', len(payload), 'files;', len(changes), 'changes; payment protected')
    if not apply or not changes:
        return {'changes': changes, 'backup': None}
    backup = Path(tempfile.mkdtemp(prefix='nabex-static-release-', dir=backup_root))
    os.chmod(backup, 0o700)
    (backup / 'manifest.json').write_text(json.dumps(manifest, indent=2))
    (backup / 'previously-absent.json').write_text(json.dumps([n for n in changes if before[n] is None]))
    for name in changes:
        if before[name] is not None:
            saved = backup / 'files' / name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / name, saved)
    written = []
    try:
        for name in changes:
            check_protected(root, manifest)
            path = target_file(root, name)
            actual = path.read_bytes() if path.exists() else None
            if actual != before[name]:
                raise ValueError('Concurrent edit during publication: ' + name)
            atomic_write(path, payload[name], path if path.exists() else root)
            written.append(name)
        check_protected(root, manifest)
    except Exception:
        for name in reversed(written):
            path = target_file(root, name)
            if path.read_bytes() != payload[name]:
                print('ROLLBACK skipped concurrently edited file:', name)
                continue
            if before[name] is None:
                path.unlink()
            else:
                atomic_write(path, before[name], backup / 'files' / name)
        raise
    print('PUBLISHED', backup, 'PAYMENT UNCHANGED')
    return {'changes': changes, 'backup': str(backup)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Default is read-only preflight')
    parser.add_argument('--check-source', action='store_true', help='Verify the GitHub snapshot without connecting to a server')
    args = parser.parse_args()
    if args.check_source:
        manifest, payload = release_data()
        print('SOURCE VERIFIED', len(payload), 'files; protected:', ', '.join(manifest['protected_files']))
    else:
        publish(apply=args.apply)


if __name__ == '__main__':
    main()
