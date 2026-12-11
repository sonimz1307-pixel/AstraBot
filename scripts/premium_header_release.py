"""Exact-scope local release operations. No network or service changes."""
import argparse
import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path
from .premium_header_manifest import TARGETS, manifest

def sha(data):
    return hashlib.sha256(data).hexdigest()

def read(path):
    if path.is_symlink():
        raise ValueError("Symlink rejected")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Expected independent regular file")
    return path.read_bytes()

def atomic(path, data, mode, owner=None):
    fd, tmp = tempfile.mkstemp(prefix=".premium-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            if owner is not None:
                os.fchown(stream.fileno(), *owner)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def metadata(path):
    s = path.stat()
    return {"mode": stat.S_IMODE(s.st_mode), "uid": s.st_uid, "gid": s.st_gid}

def replace(path, data, meta):
    atomic(path, data, meta["mode"], (meta["uid"], meta["gid"]))

def digest(data):
    return None if data is None else sha(data)

def validate(site, expected):
    for name in TARGETS:
        if digest(read(site/name)) != expected[name]:
            raise ValueError("Unexpected current digest: " + name)

def publish(site, snapshot, preview, backup, approved_manifest_sha):
    site, snapshot, preview, backup = map(Path, (site,snapshot,preview,backup))
    if any(p.is_symlink() for p in (site,snapshot,preview,backup)):
        raise ValueError("Symlink directory rejected")
    site, snapshot, preview, backup = map(Path.resolve, (site,snapshot,preview,backup))
    if any(a == b or a.is_relative_to(b) or b.is_relative_to(a)
           for i,a in enumerate((site,snapshot,preview,backup))
           for b in (site,snapshot,preview,backup)[i+1:]):
        raise ValueError("Independent directories required")
    report = manifest(snapshot,preview)
    canonical = json.dumps(report, sort_keys=True, separators=(",",":")).encode()
    if sha(canonical) != approved_manifest_sha:
        raise ValueError("Approved manifest mismatch")
    before = {n:r["before"] for n,r in report["files"].items()}
    after = {n:r["after"] for n,r in report["files"].items()}
    validate(site,before)
    proposed = {n:read(preview/n) for n in TARGETS}
    if any(digest(proposed[n]) != after[n] for n in TARGETS):
        raise ValueError("Preview changed")
    backup.mkdir(mode=0o700, exist_ok=False)
    originals = {n:read(site/n) for n in TARGETS}
    metas = {n:metadata(site/n) for n in TARGETS if originals[n] is not None}
    if any(digest(originals[n]) != before[n] for n in TARGETS):
        raise ValueError("Production changed during backup")
    for n,data in originals.items():
        if data is not None:
            atomic(backup/n,data,0o600)
    record = {"files":report["files"],"metadata":metas}
    atomic(backup/"release.json",json.dumps(record).encode(),0o600)
    validate(site,before)
    changed = []
    try:
        for n in (*TARGETS[1:], TARGETS[0]):
            if before[n] == after[n]:
                continue
            if digest(read(site/n)) != before[n]:
                raise ValueError("Target changed during publication")
            meta = metas.get(n, {"mode":0o644,"uid":metas["index.html"]["uid"],"gid":metas["index.html"]["gid"]})
            replace(site/n,proposed[n],meta)
            changed.append(n)
        validate(site,after)
    except Exception:
        for n in reversed(changed):
            if digest(read(site/n)) != after[n]:
                raise RuntimeError("Concurrent change; manual recovery required")
        for n in reversed(changed):
            if originals[n] is None:
                (site/n).unlink()
            else:
                replace(site/n,originals[n],metas[n])
        raise
    return record

def rollback(site, backup):
    site, backup = Path(site), Path(backup)
    if site.is_symlink() or backup.is_symlink():
        raise ValueError("Symlink directory rejected")
    record = json.loads(read(backup/"release.json"))
    if set(record["files"]) != set(TARGETS):
        raise ValueError("Invalid manifest scope")
    before = {n:r["before"] for n,r in record["files"].items()}
    after = {n:r["after"] for n,r in record["files"].items()}
    originals = {n:read(backup/n) for n in TARGETS}
    if any(digest(originals[n]) != before[n] for n in TARGETS):
        raise ValueError("Backup integrity failure")
    validate(site,after)
    for n in TARGETS:
        if before[n] == after[n]:
            continue
        if digest(read(site/n)) != after[n]:
            raise ValueError("Concurrent change; stop")
        if originals[n] is None:
            (site/n).unlink()
        else:
            replace(site/n,originals[n],record["metadata"][n])
    validate(site,before)

# No executable production entrypoint until isolated tests and owner approval.
