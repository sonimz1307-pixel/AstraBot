"""Prepare a release manifest from two independent local directories. No publication."""
import argparse
import hashlib
import json
from pathlib import Path

TARGETS = ("index.html", "premium-header.css", "premium-header.js", "premium-theme.css")

def digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Not a regular file: {path.name}")
    return hashlib.sha256(path.read_bytes()).hexdigest()

def inventory(root):
    result = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("Symlink in release input")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("Special file in release input")
        name = path.relative_to(root).as_posix()
        if name not in TARGETS:
            result[name] = digest(path)
    return result

def manifest(snapshot, preview):
    snapshot, preview = Path(snapshot).resolve(), Path(preview).resolve()
    if not snapshot.is_dir() or not preview.is_dir():
        raise ValueError("Missing input directory")
    if snapshot == preview or snapshot.is_relative_to(preview) or preview.is_relative_to(snapshot):
        raise ValueError("Independent directories required")
    if inventory(snapshot) != inventory(preview):
        raise ValueError("Non-release files differ")
    files = {}
    for name in TARGETS:
        old, new = snapshot / name, preview / name
        before = digest(old) if old.exists() or old.is_symlink() else None
        after = digest(new)
        if name == "index.html" and (before is None or before == after):
            raise ValueError("Expected index replacement")
        if name != "index.html" and before is not None and before != after:
            raise ValueError("Unexpected existing premium asset")
        files[name] = {"before": before, "after": after}
    return {"schema": 1, "files": files, "non_release_files_verified": True}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot")
    parser.add_argument("preview")
    args = parser.parse_args()
    report = manifest(args.snapshot, args.preview)
    canonical = json.dumps(report, sort_keys=True, separators=(",",":")).encode()
    print(json.dumps({"manifest": report, "approval_sha256": hashlib.sha256(canonical).hexdigest()}, indent=2, sort_keys=True))

if __name__ == "__main__":
    main()
