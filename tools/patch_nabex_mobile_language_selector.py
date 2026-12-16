#!/usr/bin/env python3
# Safe, idempotent Production patch: add RU/EN to the existing mobile drawer.
# Changes only /var/www/nabex-site/index.html; creates and verifies a backup first.
from pathlib import Path
from datetime import datetime, timezone
import hashlib, os, re, shutil, stat

root = Path("/var/www/nabex-site")
index = root / "index.html"
js_path = root / "nabex-language-v3.js"
css_path = root / "nabex-language.css"

for path in (index, js_path, css_path):
    if not path.is_file():
        raise SystemExit(f"STOP: missing required file: {path}")

original_bytes = index.read_bytes()
html = original_bytes.decode("utf-8")
js = js_path.read_text(encoding="utf-8")
css = css_path.read_text(encoding="utf-8")

if "nabex-language-v3.js" not in html or "nabex-language.css" not in html:
    raise SystemExit("STOP: language JS/CSS are not linked from index.html.")
if "data-nabex-language" not in js or "for (const select of selectors)" not in js:
    raise SystemExit("STOP: language script does not support all language selectors.")
if ".nabex-language-switch" not in css:
    raise SystemExit("STOP: language selector CSS is missing.")

selector_re = re.compile(r'<select\b[^>]*\bdata-nabex-language\b', re.I)
if not selector_re.search(html):
    raise SystemExit("STOP: desktop language selector was not found.")

drawer_start = re.search(r'<aside\b[^>]*id="mobileNavDrawer"[^>]*>', html, re.I)
if not drawer_start:
    drawer_start = re.search(r'<aside\b[^>]*class="[^"]*mobile-nav-drawer[^"]*"[^>]*>', html, re.I)
if not drawer_start:
    raise SystemExit("STOP: mobile drawer was not found; no files changed.")

drawer_close = re.search(r"</aside\s*>", html[drawer_start.end():], re.I)
if not drawer_close:
    raise SystemExit("STOP: mobile drawer closing tag was not found; no files changed.")

drawer_end = drawer_start.end() + drawer_close.end()
drawer = html[drawer_start.start():drawer_end]
if selector_re.search(drawer):
    print("NABEX_MOBILE_LANGUAGE: ALREADY_INSTALLED")
    print("No files changed.")
    raise SystemExit(0)

nav_matches = list(re.finditer(
    r'<nav\b[^>]*id="mobileStudioMenu"[^>]*>\s*</nav>',
    drawer, re.I
))
if len(nav_matches) != 1:
    raise SystemExit(f"STOP: expected one mobileStudioMenu anchor, found {len(nav_matches)}. No files changed.")

mobile_switch = '''
          <label class="nabex-language-switch" aria-label="Язык интерфейса">
            <select data-nabex-language aria-label="Язык интерфейса">
              <option value="ru">RU</option>
              <option value="en">EN</option>
            </select>
          </label>
'''
updated_drawer = drawer[:nav_matches[0].start()] + mobile_switch + drawer[nav_matches[0].start():]
updated_html = html[:drawer_start.start()] + updated_drawer + html[drawer_end:]

backup_dir = Path("/root/nabex-backups")
backup_dir.mkdir(parents=True, exist_ok=True)
stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
backup = backup_dir / f"index.html.mobile-language-{stamp}.bak"
before_hash = hashlib.sha256(original_bytes).hexdigest()
shutil.copy2(index, backup)
if hashlib.sha256(backup.read_bytes()).hexdigest() != before_hash:
    raise SystemExit("STOP: backup verification failed; original file was not changed.")

st = index.stat()
tmp = index.with_name(".index.html.mobile-language.tmp")
if tmp.exists():
    tmp.unlink()
tmp.write_bytes(updated_html.encode("utf-8"))
os.chmod(tmp, stat.S_IMODE(st.st_mode))
os.chown(tmp, st.st_uid, st.st_gid)
os.replace(tmp, index)

written_bytes = index.read_bytes()
written = written_bytes.decode("utf-8")
written_start = re.search(r'<aside\b[^>]*id="mobileNavDrawer"[^>]*>', written, re.I)
if not written_start:
    written_start = re.search(r'<aside\b[^>]*class="[^"]*mobile-nav-drawer[^"]*"[^>]*>', written, re.I)
written_close = re.search(r"</aside\s*>", written[written_start.end():], re.I) if written_start else None
written_drawer = written[written_start.start():written_start.end()+written_close.end()] if written_start and written_close else ""
if len(list(selector_re.finditer(written_drawer))) != 1:
    shutil.copy2(backup, index)
    raise SystemExit("VERIFY FAILED: original index.html restored from backup.")

after_hash = hashlib.sha256(written_bytes).hexdigest()
print("NABEX_MOBILE_LANGUAGE: INSTALLED")
print(f"BACKUP={backup}")
print(f"SHA256_BEFORE={before_hash}")
print(f"SHA256_AFTER={after_hash}")
print(f"LANGUAGE_SELECTORS_TOTAL={len(list(selector_re.finditer(written)))}")
print("LANGUAGE_SELECTORS_IN_MOBILE_DRAWER=1")
print("NGINX_RESTART=NOT_REQUIRED")
