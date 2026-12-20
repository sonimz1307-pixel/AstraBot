import re
import tempfile
import unittest
from pathlib import Path

from scripts.build_partner_token_migration import FILES, build


class MigrationBuilderTests(unittest.TestCase):
    def test_real_sources(self):
        root = Path(__file__).resolve().parents[1] / "scripts"
        sql = build(root)
        self.assertEqual(re.findall(r"(?im)^[ \t]*(BEGIN|COMMIT|ROLLBACK);[ \t]*$", sql), ["BEGIN", "COMMIT"])
        offsets = [sql.index("-- Source: " + name) for name in FILES]
        self.assertEqual(offsets, sorted(offsets))
        self.assertTrue(sql.endswith("COMMIT;\n"))

    def test_unexpected_boundary_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in FILES:
                (root / name).write_text("BEGIN;\nSELECT 1;\nCOMMIT;\n")
            (root / FILES[-1]).write_text("BEGIN;\nROLLBACK;\nCOMMIT;\n")
            with self.assertRaises(ValueError):
                build(root)


if __name__ == "__main__":
    unittest.main()
