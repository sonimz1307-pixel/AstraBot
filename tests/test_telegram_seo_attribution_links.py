import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from nabex_seo_links import BOT, PAGE_SOURCES, preview, main
from telegram_seo_attribution import SEO_SOURCES


class TestSeoLinks(unittest.TestCase):
    def test_map_matches_backend(self):
        self.assertEqual(set(PAGE_SOURCES.values()), SEO_SOURCES)

    def test_plain_links_and_idempotence(self):
        for source in SEO_SOURCES:
            old = '<a class="btn" href="' + BOT + '">Open</a>'
            new, count, already, protected = preview(old, source)
            self.assertEqual((count, already, protected), (1, 0, 0))
            self.assertEqual(new, old.replace(BOT, BOT + "?start=seo_" + source))
            self.assertEqual(preview(new, source), (new, 0, 1, 0))

    def test_existing_queries_and_channels_are_preserved(self):
        text = "".join('<a href="' + url + '">X</a>' for url in (
            BOT + "?start=ref_ABC", BOT + "?start=other",
            BOT + "?start=seo_music", BOT + "#fragment",
            "https://t.me/NeiroAstra", "https://example.com/",
        ))
        self.assertEqual(preview(text, "home")[0], text)

    def test_script_comment_and_other_attributes_untouched(self):
        text = '<!-- <a href="' + BOT + '">X</a> -->'
        text += '<script>const s = \'<a href="' + BOT + '">X</a>\';</script>'
        text += "<a data-example=' href=\"" + BOT + "\"' href='https://example.com/'>X</a>"
        self.assertEqual(preview(text, "home")[0], text)

    def test_multiline_single_quotes(self):
        old = "Привет\n<A\n HREF='https://t.me/neiroastrabot/'>X</A>"
        self.assertEqual(preview(old, "home")[0],
                         "Привет\n<A\n HREF='" + BOT + "?start=seo_home'>X</A>")

    def test_duplicate_unquoted_or_encoded_href_untouched(self):
        for text in (
            '<a href="' + BOT + '" href="https://example.com/">X</a>',
            '<a href=' + BOT + '>X</a>',
            '<a href="https://t.me/NeiroAstra&#66;ot">X</a>',
        ):
            self.assertEqual(preview(text, "home")[0], text)

    def test_unknown_source_rejected(self):
        with self.assertRaises(ValueError):
            preview("", "ref_ABC")

    def test_cli_no_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "index.html"
            before = ('<a href="' + BOT + '">X</a>').encode()
            p.write_bytes(before)
            with patch("sys.argv", ["preview", "--root", tmp]), redirect_stdout(StringIO()) as out:
                main()
            self.assertEqual(p.read_bytes(), before)
            self.assertIn("home: changes=1", out.getvalue())
            self.assertIn("DRY RUN ONLY - NO FILES CHANGED", out.getvalue())
