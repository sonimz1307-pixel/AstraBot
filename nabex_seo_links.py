"""Preview page-specific Telegram SEO links; no production writes."""
import argparse
from html.parser import HTMLParser
from pathlib import Path
import re

from telegram_seo_attribution import SEO_SOURCES

PAGE_SOURCES = {
    "index.html": "home",
    "models/index.html": "models",
    "ai-video-generator/index.html": "video",
    "animate-photo/index.html": "animate",
    "ai-marketplace/index.html": "marketplace",
    "product-photo/index.html": "product_photo",
    "ai-advertising-video/index.html": "ads",
    "ai-music/index.html": "music",
    "ai-voice/index.html": "voice",
    "ai-business/index.html": "business",
    "blog/luchshie-neiroseti-dlya-generacii-video-v-rossii/index.html": "video_calc",
}
BOT = "https://t.me/NeiroAstraBot"
PLAIN = re.compile(r"https://t\.me/NeiroAstraBot/?", re.I)
# Tokenize attributes in order, never search inside another attribute's value.
ATTR = re.compile(r"""\s+([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?""")
CALC_CTA = '<a class="vc-start" href="/#workspace">'


class Links(HTMLParser):
    def __init__(self, text, source):
        super().__init__(convert_charrefs=True)
        self.text = text
        self.source = source
        self.offsets = [0]
        self.offsets.extend(m.end() for m in re.finditer("\n", text))
        self.edits = []
        self.already = 0
        self.protected = 0
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        hrefs = [v for k, v in attrs if k == "href"]
        if len(hrefs) != 1 or not hrefs[0]:
            return
        href = hrefs[0]
        if href.lower() == (BOT + "?start=seo_" + self.source).lower():
            self.already += 1
            return
        if not PLAIN.fullmatch(href):
            if href.lower().startswith(BOT.lower()):
                self.protected += 1
            return
        raw = self.get_starttag_text()
        pos = re.match(r"<a\b", raw, re.I).end()
        for match in ATTR.finditer(raw, pos):
            if match.group(1).lower() != "href":
                continue
            # Deliberately skip unusual unquoted or entity-encoded links.
            group = 2 if match.group(2) is not None else 3
            if match.group(group) != href:
                return
            line, col = self.getpos()
            start = self.offsets[line - 1] + col
            a, b = match.span(group)
            self.edits.append((start + a, start + b,
                               BOT + "?start=seo_" + self.source))
            return


def preview(text, source):
    if source not in SEO_SOURCES:
        raise ValueError("Unknown SEO source")
    parsed = Links(text, source)
    result = text
    for a, b, value in reversed(parsed.edits):
        result = result[:a] + value + result[b:]
    return result, len(parsed.edits), parsed.already, parsed.protected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    for rel, source in PAGE_SOURCES.items():
        path = root / rel
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
            print("MISSING FILE:", rel)
            continue
        text = path.read_bytes().decode("utf-8")
        new, count, already, protected = preview(text, source)
        # Re-running the transformation must be a no-op.
        assert preview(new, source)[0] == new
        print(f"{source}: changes={count}, already={already}, protected={protected}")
        if count == already == 0:
            print("REVIEW CTA:", rel)
    print("DRY RUN ONLY - NO FILES CHANGED")


if __name__ == "__main__":
    main()
