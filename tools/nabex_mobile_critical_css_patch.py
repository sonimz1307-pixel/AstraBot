#!/usr/bin/env python3
"""Safely add the audited NABEX mobile critical CSS and defer the full stylesheet.

Default mode is a dry run. Apply only with --apply. The script refuses to modify
files unless the on-disk styles.css matches the exact CSS captured by the
read-only Production audit (normalized for UTF-8 BOM and line endings).
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import os
import re
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_ROOT = Path('/var/www/nabex-site')
EXPECTED_STYLES_SHA256 = 'f8f547e0fdd1b82695c8f94e08648237ea834ba28e75eb28b09f9ae439ff40fe'
EXPECTED_CRITICAL_SHA256 = '8af3abebf75b78dfebc2b64a7f3c2ad6b7a0dffdccdc7f4b2ab467a174025dda'
CRITICAL_CSS_GZIP_B64 = (
    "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"
    "cYbor0VKLqjAlv8H3G6VMMG9AAA="
)
PATCH_MARKER = '<style id="nabex-mobile-critical-css"'
LINK_RE = re.compile(
    r"""<link\b(?=[^>]*\brel\s*=\s*["']stylesheet["'])(?=[^>]*\bhref\s*=\s*["'](?P<href>(?:https://nabex\.ru/|(?:\./|/)?styles\.css(?:\?[^"']*)?))["'])[^>]*>""",
    re.IGNORECASE,
)


def fail(message: str, code: int = 2) -> None:
    print(f'STOP: {message}', file=sys.stderr)
    raise SystemExit(code)


def normalized_sha256(path: Path) -> str:
    try:
        text = path.read_bytes().decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        fail(f'{path} is not valid UTF-8: {exc}')
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def atomic_write(path: Path, content: bytes, old_stat: os.stat_result) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=path.name + '.tmp.', dir=str(path.parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_path, stat.S_IMODE(old_stat.st_mode))
        try:
            os.chown(temp_path, old_stat.st_uid, old_stat.st_gid)
        except (AttributeError, PermissionError, OSError):
            pass
        os.replace(temp_path, path)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def make_patch(index_text: str, href: str, newline: str, critical_css: str) -> str:
    if PATCH_MARKER in index_text:
        fail('the mobile critical CSS patch is already present; no files changed')
    matches = list(LINK_RE.finditer(index_text))
    if len(matches) != 1:
        fail(f'expected exactly one stylesheet link to styles.css, found {len(matches)}; no files changed')
    if index_text.lower().count('</head>') != 1:
        fail('index.html must contain exactly one closing </head>; no files changed')

    css = critical_css.replace('\r\n', '\n').replace('\r', '\n').replace('\n', newline)
    href_attr = href
    block = (
        f'<style id="nabex-mobile-critical-css" media="(max-width: 900px)">{newline}'
        f'{css}{newline}'
        f'</style>{newline}'
        f'<link rel="stylesheet" href="{href_attr}" media="(min-width: 900.01px)" data-nabex-desktop-css>{newline}'
        f'<link rel="preload" href="{href_attr}" as="style" media="(max-width: 900px)" '
        f'onload="this.onload=null;this.rel=\'stylesheet\'" data-nabex-mobile-css>{newline}'
        f'<noscript><link rel="stylesheet" href="{href_attr}" media="(max-width: 900px)"></noscript>'
    )
    match = matches[0]
    return index_text[:match.start()] + block + index_text[match.end():]


def rollback(root: Path, backup_arg: str) -> None:
    index_path = root / 'index.html'
    backup = Path(backup_arg).expanduser().resolve()
    root_resolved = root.resolve()
    if backup.parent != root_resolved or not backup.name.startswith('index.html.bak.nabex-mobile-css-'):
        fail('rollback file must be a backup created by this script inside the site root')
    if not backup.is_file():
        fail(f'backup not found: {backup}')
    if not index_path.is_file():
        fail(f'index file not found: {index_path}')
    current = index_path.read_text(encoding='utf-8')
    if PATCH_MARKER not in current:
        fail('current index.html does not contain this patch; refusing to overwrite it')
    old_stat = index_path.stat()
    atomic_write(index_path, backup.read_bytes(), old_stat)
    print(f'ROLLBACK OK: restored {index_path} from {backup}')


def main() -> None:
    parser = argparse.ArgumentParser(description='NABEX mobile critical CSS safe patch')
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT, help='site root (default: /var/www/nabex-site)')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true', help='write index.html after all safety checks')
    mode.add_argument('--rollback', metavar='BACKUP', help='restore index.html from a script-created backup')
    args = parser.parse_args()

    root = args.root.expanduser().resolve()
    if args.rollback:
        rollback(root, args.rollback)
        return

    index_path = root / 'index.html'
    css_path = root / 'styles.css'
    if not root.is_dir():
        fail(f'site root not found: {root}')
    if not index_path.is_file() or not css_path.is_file():
        fail(f'required files not found: {index_path} and/or {css_path}')

    actual_css_hash = normalized_sha256(css_path)
    print(f'Production styles.css SHA-256: {actual_css_hash}')
    if actual_css_hash != EXPECTED_STYLES_SHA256:
        fail('styles.css does not match the audited Production version. Do not copy CSS from GitHub main; no files changed.')

    critical = gzip.decompress(base64.b64decode(''.join(CRITICAL_CSS_GZIP_B64.split())))
    actual_critical_hash = hashlib.sha256(critical).hexdigest()
    if actual_critical_hash != EXPECTED_CRITICAL_SHA256:
        fail('embedded critical CSS integrity check failed; no files changed')
    critical_css = critical.decode('utf-8')
    if '</style' in critical_css.lower():
        fail('critical CSS contains a closing style tag; no files changed')

    raw_index = index_path.read_bytes()
    try:
        index_text = raw_index.decode('utf-8')
    except UnicodeDecodeError as exc:
        fail(f'index.html is not valid UTF-8: {exc}')
    newline = '\r\n' if b'\r\n' in raw_index else '\n'

    if PATCH_MARKER in index_text:
        print('ALREADY APPLIED: mobile critical CSS marker found; no files changed')
        return
    matches = list(LINK_RE.finditer(index_text))
    if len(matches) != 1:
        fail(f'expected exactly one stylesheet link to styles.css, found {len(matches)}; no files changed')
    href = matches[0].group('href')
    patched = make_patch(index_text, href, newline, critical_css)

    # Structural post-check before any write.
    if patched.count(PATCH_MARKER) != 1 or patched.count('data-nabex-desktop-css') != 1 or patched.count('data-nabex-mobile-css') != 1:
        fail('generated patch failed its structural check; no files changed')
    if patched.count('</head>') != 1:
        fail('generated index failed its HTML head check; no files changed')

    print(f'Root: {root}')
    print(f'Critical CSS: {len(critical)} bytes (SHA-256 verified)')
    print(f'Stylesheet URL: {href}')
    print('Plan: inline audited CSS only at <=900px; keep desktop CSS render-blocking; preload full CSS asynchronously on mobile.')
    if not args.apply:
        print('DRY RUN ONLY: no files changed. Re-run with --apply to create a backup and patch index.html.')
        return

    timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = root / f'index.html.bak.nabex-mobile-css-{timestamp}'
    if backup.exists():
        fail(f'backup already exists: {backup}')
    shutil.copy2(index_path, backup)
    old_stat = index_path.stat()
    try:
        atomic_write(index_path, patched.encode('utf-8'), old_stat)
        saved = index_path.read_text(encoding='utf-8')
        if PATCH_MARKER not in saved or 'data-nabex-mobile-css' not in saved or 'data-nabex-desktop-css' not in saved:
            raise RuntimeError('post-write verification failed')
    except Exception as exc:
        try:
            atomic_write(index_path, backup.read_bytes(), old_stat)
        except Exception as rollback_exc:
            fail(f'patch failed ({exc}) and automatic rollback failed ({rollback_exc}); backup: {backup}', 3)
        fail(f'patch failed and original index.html was restored: {exc}', 3)

    print('PATCH APPLIED: index.html updated; styles.css, app.js, APIs, payments and database were not changed.')
    print(f'BACKUP: {backup}')
    print(f'ROLLBACK: sudo python3 nabex_mobile_critical_css_patch.py --root "{root}" --rollback "{backup}"')


if __name__ == '__main__':
    main()
