"""Build a separate preview from a local site snapshot and reviewed premium source.

Never writes to the input site. Refuses ambiguous markup and existing output.
"""
import argparse
import hashlib
import re
import shutil
from pathlib import Path

ASSETS = ("premium-header.css", "premium-header.js", "premium-theme.css")

def unique(pattern, value):
    matches = list(re.finditer(pattern, value, re.S))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one match: {pattern}")
    return matches[0]

def build_html(current, reviewed):
    header = r'<header\b[^>]*class="[^"]*\bsite-topbar\b[^"]*"[^>]*>.*?</header>'
    old = unique(header, current)
    new = unique(header, reviewed).group()
    # Preserve the existing V3 selector rather than introducing a second translator.
    selector = r'<select\b[^>]*data-nabex-language[^>]*>.*?</select>'
    legacy = list(re.finditer(selector, old.group(), re.S))
    if len(legacy) > 1:
        raise ValueError("Ambiguous legacy language selector")
    if legacy:
        new = new.replace("</header>", '<div hidden>' + legacy[0].group() + '</div></header>')
    elif not re.search(selector, current, re.S):
        raise ValueError("Existing V3 selector missing")
    result = current[:old.start()] + new + current[old.end():]
    if any(asset in current for asset in ASSETS):
        raise ValueError("Premium assets already referenced; inspect manually")
    for cls, anchor in (("mobile-theme-toggle", "mobileTopBalance"), ("workspace-theme-toggle", "metaMode")):
        button = unique(r'<button\b[^>]*class="[^"]*\b' + cls + r'\b[^"]*"[^>]*>.*?</button>', reviewed).group()
        pattern = (r'<button\b[^>]*id="' + anchor + r'"[^>]*>.*?</button>' if anchor == "mobileTopBalance"
                   else r'<span\b[^>]*id="' + anchor + r'"[^>]*>.*?</span>')
        match = unique(pattern, result)
        result = result[:match.end()] + "\n" + button + result[match.end():]
    head = unique(r'</head>', result)
    result = result[:head.start()] + '<link rel="stylesheet" href="./premium-theme.css?v=21">\n<link rel="stylesheet" href="./premium-header.css?v=21">\n' + result[head.start():]
    body = unique(r'</body>', result)
    result = result[:body.start()] + '<script src="./premium-header.js?v=21"></script>\n' + result[body.start():]
    return result

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("reviewed_frontend", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    source, reviewed, output = (p.resolve() for p in (args.snapshot, args.reviewed_frontend, args.output))
    if output.exists() or output.is_relative_to(source) or output.is_relative_to(reviewed) or output.is_relative_to("/var/www"):
        raise ValueError("Output must be a new independent non-production directory")
    for root in (source, reviewed):
        if not root.is_dir():
            raise ValueError("Missing input directory")
    for path in source.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("Snapshot contains symlink or special file")
    for name in ("index.html", *ASSETS):
        if (reviewed / name).is_symlink() or not (reviewed / name).is_file():
            raise ValueError("Invalid reviewed asset")
    before = (source / "index.html").read_bytes()
    result = build_html(before.decode("utf-8"), (reviewed / "index.html").read_text())
    for name in ASSETS:
        if (source / name).exists():
            raise ValueError("Existing premium asset")
    shutil.copytree(source, output)
    (output / "index.html").write_text(result, encoding="utf-8")
    for name in ASSETS:
        shutil.copyfile(reviewed / name, output / name)
    print("SOURCE_INDEX_SHA256", hashlib.sha256(before).hexdigest())
    print("PREVIEW_INDEX_SHA256", hashlib.sha256((output / "index.html").read_bytes()).hexdigest())
    print("Preview only; no publication performed.")

if __name__ == "__main__":
    main()
