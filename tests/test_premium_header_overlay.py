import unittest
from scripts.build_premium_header_preview import build_html

OLD = """<html><head><link href="styles.css"></head><body>
<header class="site-topbar"><select data-nabex-language><option>RU</option></select></header>
<button id="mobileTopBalance">Balance</button><span id="metaMode">Mode</span>
<main id="original">Original content</main><script src="nabex-payments.js"></script>
<script src="app.js"></script><script src="nabex-language-v3.js"></script></body></html>"""
NEW = """<header class="site-topbar site-topbar--premium">Premium</header>
<button class="mobile-theme-toggle">Theme</button>
<button class="workspace-theme-toggle">Theme</button>"""

class OverlayTests(unittest.TestCase):
    def test_preserves_existing_content(self):
        result = build_html(OLD, NEW)
        for value in ('<main id="original">Original content</main>',
                      '<script src="nabex-payments.js"></script>',
                      '<script src="app.js"></script>',
                      '<script src="nabex-language-v3.js"></script>',
                      '<select data-nabex-language><option>RU</option></select>'):
            self.assertEqual(result.count(value), 1)
        self.assertIn('site-topbar--premium', result)
        self.assertIn('mobile-theme-toggle', result)
        self.assertIn('workspace-theme-toggle', result)

    def test_missing_selector(self):
        with self.assertRaises(ValueError):
            build_html(OLD.replace('data-nabex-language', 'data-other'), NEW)

    def test_duplicate_header(self):
        with self.assertRaises(ValueError):
            build_html(OLD.replace('</body>', '<header class="site-topbar">Duplicate</header></body>'), NEW)

    def test_existing_assets(self):
        with self.assertRaises(ValueError):
            build_html(OLD.replace('</head>', '<link href="premium-theme.css"></head>'), NEW)

    def test_missing_anchor(self):
        with self.assertRaises(ValueError):
            build_html(OLD.replace('id="metaMode"', 'id="other"'), NEW)

    def test_no_duplicate_install(self):
        with self.assertRaises(ValueError):
            build_html(build_html(OLD, NEW), NEW)

if __name__ == "__main__":
    unittest.main()
