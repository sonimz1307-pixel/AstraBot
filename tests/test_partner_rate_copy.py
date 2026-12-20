from pathlib import Path
import re
import unittest


class PartnerCopy(unittest.TestCase):
    def test_fixed_rate(self):
        for name in ("web_workspace_frontend/index.html", "web_workspace_frontend/app.js",
                     "web_workspace_frontend/nabex-language-v3.js", "webapp_account.html"):
            with self.subTest(name=name):
                src = Path(name).read_text(encoding="utf-8")
                self.assertIn("10%", src)
                for line in src.splitlines():
                    if re.search(r"рефер|партн[её]р|приглаш|referr|partner|commission", line, re.I):
                        self.assertNotRegex(line, r"(?i)(?:до|up to)\s*\d+\s*%|\b(?:15|20|30)\s*%")

    def test_ledger_preserves_recorded_rate(self):
        src = Path("web_workspace_frontend/app.js").read_text(encoding="utf-8")
        self.assertIn("item.commission_percent", src)
        self.assertIn("ставка на дату операции", src)

    def test_bot_has_no_old_partner_rate_copy(self):
        src = Path("main.py").read_text(encoding="utf-8")
        for line in src.splitlines():
            if re.search(r"партнер|партн[её]р|referr|partner|commission", line, re.I):
                self.assertNotRegex(line, r"(?i)(?:до|up to)\\s*\\d+\\s*%|\\b(?:15|20|30)\\s*%")
