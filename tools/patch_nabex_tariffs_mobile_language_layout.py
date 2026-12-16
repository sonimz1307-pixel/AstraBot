#!/usr/bin/env python3
"""Safely align the language switch on the mobile NABEX tariffs page.

Default is a read-only dry run. Use --apply to patch only tariffs.html.
A verified timestamped backup is created before writing.
"""
from pathlib import Path
from datetime import datetime, timezone
import argparse
import hashlib
import os
import re
import shutil
import stat
import sys

MARKER = "NABEX_MOBILE_TARIFFS_LANGUAGE_LAYOUT_V1"
CSS = """
/* NABEX_MOBILE_TARIFFS_LANGUAGE_LAYOUT_V1 */
@media (max-width: 860px) {
  .topbar .nav {
    display: grid !important;
    grid-template-columns: minmax(0, 1fr) auto !important;
    grid-template-areas:
      "return return"
      "profile language" !important;
    align-items: center !important;
    gap: 8px !important;
  }
  .topbar .nav > .pill {
    grid-area: return;
    width: 100%;
    min-width: 0;
    justify-self: stretch;
  }
  .topbar .nav > .btn {
    grid-area: profile;
    width: 100%;
    min-width: 0;
    justify-self: stretch;
  }
  .topbar .nav > .nabex-language-switch {
    grid-area: language;
    display: inline-flex;
    justify-self: end;
    align-self: center;
    margin: 0;
  }
  .topbar .nav > .nabex-language-switch select {
    min-width: 84px;
    min-height: 38px;
    line-height: 1.1;
  }
}
"""

def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def locate_nav(html: str) -> str:
    header = re.search(
        r"<header\b[^>]*class=[\"'][^\"']*\btopbar\b[^\"']*[\"'][^>]*>(.*?)</header\s*>",
        html, re.I | re.S
    )
    if not header:
        raise RuntimeError("STOP: topbar header not found; no files changed.")
    nav = re.search(
        r"<div\b[^>]*class=[\"'][^\"']*\bnav\b[^\"']*[\"'][^>]*>(.*?)</div\s*>",
        header.group(1), re.I | re.S
    )
    if not nav:
        raise RuntimeError("STOP: navigation container not found; no files changed.")
    fragment = nav.group(1)
    if not re.search(r"<a\b[^>]*class=[\"'][^\"']*\bpill\b", fragment, re.I):
        raise RuntimeError("STOP: return-to-showcase link (.pill) not found; no files changed.")
    if not re.search(r"<button\b[^>]*class=[\"'][^\"']*\bbtn\b", fragment, re.I):
        raise RuntimeError("STOP: profile button (.btn) not found; no files changed.")
    if not re.search(r"<label\b[^>]*class=[\"'][^\"']*\bnabex-language-switch\b", fragment, re.I):
        raise RuntimeError("STOP: language selector container not found; no files changed.")
    if not re.search(r"<select\b[^>]*data-nabex-language", fragment, re.I):
        raise RuntimeError("STOP: language select control not found; no files changed.")
    return fragment

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="/var/www/nabex-site")
    parser.add_argument("--apply", action="store_true", help="apply the verified mobile-only CSS patch")
    parser.add_argument("--backup-dir", default="/root/nabex-backups", help="directory for the verified backup")
    parser.add_argument("--rollback", help="restore tariffs.html from the exact backup path")
    args = parser.parse_args()

    root = Path(args.root)
    target = root / "tariffs.html"

    if args.rollback:
        backup = Path(args.rollback)
        if not backup.is_file():
            raise SystemExit(f"STOP: backup not found: {backup}")
        restored = backup.read_bytes()
        if MARKER.encode() in restored:
            raise SystemExit("STOP: selected backup already contains the patch marker.")
        target.write_bytes(restored)
        shutil.copystat(backup, target)
        print("ROLLBACK=RESTORED")
        print(f"RESTORED_FROM={backup}")
        print(f"SHA256={sha(target.read_bytes())}")
        return 0

    if not target.is_file():
        raise SystemExit(f"STOP: file not found: {target}")

    original = target.read_bytes()
    try:
        html = original.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SystemExit(f"STOP: tariffs.html is not UTF-8: {exc}")

    nav = locate_nav(html)
    if MARKER in html:
        print("NABEX_MOBILE_TARIFFS_LAYOUT=ALREADY_INSTALLED")
        print(f"LANGUAGE_CONTROL_IN_NAV={bool(re.search(r'data-nabex-language', nav, re.I))}")
        print("NO_FILES_CHANGED=1")
        return 0

    style_close = list(re.finditer(r"</style\s*>", html, re.I))
    if len(style_close) != 1:
        raise SystemExit(f"STOP: expected exactly one inline style block, found {len(style_close)}; no files changed.")

    updated = html[:style_close[0].start()] + CSS + "\n  " + html[style_close[0].start():]
    print("TARGET=/var/www/nabex-site/tariffs.html")
    print("MOBILE_LAYOUT=full-width return button; profile left; RU/EN right")
    print("DESKTOP_CSS=UNCHANGED")
    print("OTHER_FILES=UNCHANGED")

    if not args.apply:
        print("DRY_RUN_ONLY=1")
        print("No files changed. Re-run with --apply to create a backup and apply.")
        return 0

    backup_dir = Path(args.backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = backup_dir / f"tariffs.html.mobile-language-layout-{stamp}.bak"
    before_hash = sha(original)
    shutil.copy2(target, backup)
    if sha(backup.read_bytes()) != before_hash:
        raise SystemExit("STOP: backup verification failed; original file was not changed.")

    st = target.stat()
    tmp = target.with_name(".tariffs.html.mobile-language-layout.tmp")
    if tmp.exists():
        tmp.unlink()
    tmp.write_bytes(updated.encode("utf-8"))
    os.chmod(tmp, stat.S_IMODE(st.st_mode))
    os.replace(tmp, target)

    final = target.read_bytes()
    final_html = final.decode("utf-8")
    try:
        if MARKER not in final_html:
            raise RuntimeError("patch marker missing after write")
        final_nav = locate_nav(final_html)
        if not re.search(r"data-nabex-language", final_nav, re.I):
            raise RuntimeError("language selector missing after write")
        if "grid-template-areas:" not in final_html:
            raise RuntimeError("mobile grid rules missing after write")
    except Exception as exc:
        shutil.copy2(backup, target)
        raise SystemExit(f"VERIFY FAILED; original tariffs.html restored: {exc}")

    print("NABEX_MOBILE_TARIFFS_LAYOUT=PATCH_APPLIED")
    print(f"BACKUP={backup}")
    print(f"SHA256_BEFORE={before_hash}")
    print(f"SHA256_AFTER={sha(final)}")
    print("INDEX_HTML=UNCHANGED")
    print("STYLES_CSS=UNCHANGED")
    print("APP_JS=UNCHANGED")
    print("PAYMENTS_API_DATABASE=UNCHANGED")
    print("NGINX_RESTART=NOT_REQUIRED")
    return 0

if __name__ == "__main__":
    sys.exit(main())
