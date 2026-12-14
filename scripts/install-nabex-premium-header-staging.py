#!/usr/bin/env python3
"""Safely install the reviewed NABEX premium header into Timeweb staging only.

This script never writes to /var/www/nabex-site (production), never restarts
services, and never changes Git branches or application/backend data.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

REVIEW_ROOT = Path("/root/nabex-header-review-20261211-185003-62664")
SNAPSHOT = REVIEW_ROOT / "snapshot"
PREVIEW = REVIEW_ROOT / "preview"
STAGING = Path("/srv/nabex-frontend-manager/staging")
PRODUCTION = Path("/var/www/nabex-site")
BACKUP_ROOT = Path("/root/nabex-backups")
TARGETS = ("premium-header.css", "premium-header.js", "premium-theme.css", "index.html")


def stop(message: str, code: int = 2) -> None:
    print(f"STOP: {message}", file=sys.stderr)
    raise SystemExit(code)


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    return sha_bytes(path.read_bytes())


def require_real_dir(path: Path, label: str) -> None:
    if path.is_symlink() or not path.is_dir():
        stop(f"{label} is missing, not a directory, or is a symlink: {path}")


def require_regular(path: Path, label: str, allow_missing: bool = False) -> os.stat_result | None:
    if path.is_symlink():
        stop(f"Symlink rejected: {label} ({path})")
    if not path.exists():
        if allow_missing:
            return None
        stop(f"Required file is missing: {label} ({path})")
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        stop(f"Expected an independent regular file: {label} ({path})")
    return info


def inventory(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            stop(f"Symlink found while comparing files: {path}")
        if path.is_dir():
            continue
        if not path.is_file():
            stop(f"Special file found while comparing files: {path}")
        rel = path.relative_to(root).as_posix()
        if rel not in TARGETS:
            result[rel] = sha_file(path)
    return result


def normalized_index(path: Path) -> str:
    """Remove only the premium header release surface before comparing page content."""
    value = path.read_text(encoding="utf-8")
    header_pattern = r'<header\b[^>]*class="[^"]*\bsite-topbar\b[^"]*"[^>]*>.*?</header>'
    headers = list(re.finditer(header_pattern, value, re.S))
    if len(headers) != 1:
        stop(f"Expected exactly one site-topbar in {path}; refusing an ambiguous index comparison.")
    value = re.sub(header_pattern, "<!-- NABEX HEADER SLOT -->", value, count=1, flags=re.S)
    value = re.sub(r'<link\b[^>]*(?:premium-header|premium-theme)\.css[^>]*>', "", value, flags=re.I)
    value = re.sub(r'<script\b[^>]*premium-header\.js[^>]*>\s*</script>', "", value, flags=re.I)
    value = re.sub(r'<button\b[^>]*class="[^"]*\b(?:mobile-theme-toggle|workspace-theme-toggle)\b[^"]*"[^>]*>.*?</button>', "", value, flags=re.S)
    return value


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: Path, data: bytes, mode: int, uid: int, gid: int) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=".nabex-premium-", dir=str(path.parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchown(stream.fileno(), uid, gid)
            os.fchmod(stream.fileno(), mode)
        os.replace(temp_path, path)
        fsync_dir(path.parent)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def main() -> None:
    if os.geteuid() != 0:
        stop("Run this script as root from the Timeweb server console.")

    for path, label in ((REVIEW_ROOT, "review directory"), (SNAPSHOT, "snapshot"),
                        (PREVIEW, "preview"), (STAGING, "staging"),
                        (PRODUCTION, "production root")):
        require_real_dir(path, label)

    manifest_path = REVIEW_ROOT / "manifest.json"
    require_regular(manifest_path, "review manifest")
    try:
        manifest_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
        report = manifest_doc["manifest"]
        approval_sha = manifest_doc["approval_sha256"]
        canonical = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
        if sha_bytes(canonical) != approval_sha:
            stop("Review manifest approval digest is invalid.")
    except SystemExit:
        raise
    except Exception as exc:
        stop(f"Review manifest is unreadable: {exc}")

    if report.get("non_release_files_verified") is not True:
        stop("Review manifest does not confirm unchanged non-release files.")
    if set(report.get("files", {})) != set(TARGETS):
        stop("Review manifest has an unexpected file scope.")

    # Verify that the exact review inputs and their release manifest still agree.
    for name in TARGETS:
        source = PREVIEW / name
        require_regular(source, f"reviewed {name}")
        expected = report["files"][name].get("after")
        if sha_file(source) != expected:
            stop(f"Reviewed preview changed after approval: {name}")
    require_regular(SNAPSHOT / "index.html", "snapshot index")
    original_index_sha = report["files"]["index.html"].get("before")
    if not original_index_sha or sha_file(SNAPSHOT / "index.html") != original_index_sha:
        stop("Snapshot index does not match the reviewed manifest.")
    if sha_file(PREVIEW / "index.html") == original_index_sha:
        stop("Preview index is not different from the original snapshot.")

    preview_html = (PREVIEW / "index.html").read_text(encoding="utf-8")
    preview_js = (PREVIEW / "premium-header.js").read_text(encoding="utf-8")
    for required in ("site-topbar--premium", "premium-header.css", "premium-theme.css",
                     "premium-header.js", "data-nabex-language", "data-header-action=\"toggle-theme\""):
        if required not in preview_html:
            stop(f"Preview index is missing required integration marker: {required}")
    for required in ("nabex:interfaceTheme", "nabex:interfaceLanguage", "legacy.dispatchEvent"):
        if required not in preview_js:
            stop(f"Premium header JavaScript is missing required behavior: {required}")

    # Production is read-only here: refuse a stale preview if its source page changed.
    production_index = PRODUCTION / "index.html"
    require_regular(production_index, "current production index")
    if sha_file(production_index) != original_index_sha:
        stop("Production index changed after this preview was built. No staging files were changed; rebuild the preview first.")

    # Only the four release files may differ between the reviewed snapshot and staging.
    snapshot_inventory = inventory(SNAPSHOT)
    preview_inventory = inventory(PREVIEW)
    staging_inventory = inventory(STAGING)
    if snapshot_inventory != preview_inventory:
        stop("Preview contains changes outside the four approved release files.")
    if snapshot_inventory != staging_inventory:
        stop("Staging contains unrelated file differences from the reviewed snapshot. No files were changed.")
    if normalized_index(STAGING / "index.html") != normalized_index(SNAPSHOT / "index.html"):
        stop("Staging index contains changes outside the premium header surface. No files were changed.")

    # Validate all existing staging targets before taking a backup.
    before: dict[str, dict | None] = {}
    for name in TARGETS:
        path = STAGING / name
        info = require_regular(path, f"staging {name}", allow_missing=True)
        if info is None:
            before[name] = None
        else:
            data = path.read_bytes()
            before[name] = {
                "sha256": sha_bytes(data),
                "mode": stat.S_IMODE(info.st_mode),
                "uid": info.st_uid,
                "gid": info.st_gid,
                "data": data,
            }

    if before["index.html"] is None:
        stop("Staging index.html is missing; refusing to create a new site root.")

    # If already installed exactly, do not create another backup or rewrite files.
    if all(before[name] is not None and before[name]["sha256"] == sha_file(PREVIEW / name)
           for name in TARGETS):
        print("STAGING ALREADY MATCHES THE REVIEWED PREMIUM HEADER. No changes made.")
        print(f"Preview source: {PREVIEW}")
        print(f"Review manifest SHA-256: {approval_sha}")
        return

    print("\nThis operation changes ONLY the Timeweb staging directory:")
    print(f"  {STAGING}")
    print("Production, main branch, backend, payments and databases will not be changed.")
    if input("Type INSTALL STAGING to continue: ").strip() != "INSTALL STAGING":
        stop("Confirmation not received; no files were changed.", 0)

    if BACKUP_ROOT.is_symlink():
        stop("Backup directory is a symlink.")
    BACKUP_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(BACKUP_ROOT, 0o700)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    backup_dir = BACKUP_ROOT / f"before-premium-header-staging-{stamp}"
    backup_dir.mkdir(mode=0o700, exist_ok=False)

    backup_record = {
        "scope": "staging-only",
        "review_root": str(REVIEW_ROOT),
        "review_manifest_sha256": approval_sha,
        "created_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "files": {},
    }
    for name in TARGETS:
        entry = before[name]
        if entry is None:
            backup_record["files"][name] = {"present": False, "before_sha256": None,
                                           "after_sha256": sha_file(PREVIEW / name)}
            continue
        data = entry["data"]
        backup_file = backup_dir / name
        backup_file.write_bytes(data)
        os.chmod(backup_file, 0o600)
        if sha_file(backup_file) != entry["sha256"]:
            stop(f"Backup verification failed for {name}; staging was not changed.")
        backup_record["files"][name] = {
            "present": True,
            "before_sha256": entry["sha256"],
            "after_sha256": sha_file(PREVIEW / name),
            "mode": entry["mode"],
            "uid": entry["uid"],
            "gid": entry["gid"],
        }
    (backup_dir / "backup-manifest.json").write_text(
        json.dumps(backup_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(backup_dir / "backup-manifest.json", 0o600)
    fsync_dir(backup_dir)

    # Re-check all current staging target digests immediately before replacement.
    for name in TARGETS:
        path = STAGING / name
        expected = None if before[name] is None else before[name]["sha256"]
        current = None if not path.exists() else sha_file(path)
        if current != expected:
            stop(f"Staging target changed during backup: {name}. No installation performed.")

    base_info = (STAGING / "index.html").stat()
    changed: list[str] = []
    after_hashes = {name: sha_file(PREVIEW / name) for name in TARGETS}
    try:
        # Install CSS/JS first and HTML last, so the page never references missing assets.
        for name in (*TARGETS[:-1], "index.html"):
            old = before[name]
            if old is not None and old["sha256"] == after_hashes[name]:
                continue
            mode = old["mode"] if old is not None else 0o644
            uid = old["uid"] if old is not None else base_info.st_uid
            gid = old["gid"] if old is not None else base_info.st_gid
            atomic_write(STAGING / name, (PREVIEW / name).read_bytes(), mode, uid, gid)
            changed.append(name)
        for name in TARGETS:
            if sha_file(STAGING / name) != after_hashes[name]:
                raise RuntimeError(f"Post-install digest mismatch: {name}")
        if inventory(STAGING) != snapshot_inventory:
            raise RuntimeError("An unrelated staging file changed during installation")
    except Exception as exc:
        # Roll back only files that still contain exactly the bytes installed by this script.
        for name in reversed(changed):
            path = STAGING / name
            if not path.exists() or sha_file(path) != after_hashes[name]:
                raise RuntimeError(f"Concurrent change detected for {name}; manual recovery required. Backup: {backup_dir}") from exc
        for name in reversed(changed):
            old = before[name]
            path = STAGING / name
            if old is None:
                path.unlink()
                fsync_dir(STAGING)
            else:
                atomic_write(path, old["data"], old["mode"], old["uid"], old["gid"])
        raise

    print("STAGING INSTALL SUCCESS")
    print("Production unchanged; no services restarted; no backend/API/payment files touched.")
    print(f"Backup: {backup_dir}")
    print(f"Staging: {STAGING}")
    print(f"Reviewed preview: {PREVIEW}")
    for name in TARGETS:
        print(f"{name} SHA256={after_hashes[name]}")
    print("Next: open the staging site in a browser and verify RU/EN, both themes, mobile layout, and Workspace navigation.")


if __name__ == "__main__":
    main()
