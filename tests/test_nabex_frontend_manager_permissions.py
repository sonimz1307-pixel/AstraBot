import tempfile
import unittest
from pathlib import Path
from nabex_frontend_manager.stage import Stage
from nabex_frontend_manager.tool_boundary import FrontendTools, Principal

class ToolBoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        (root / "index.html").write_text("original")
        self.tools = FrontendTools(Stage(root))
        self.reader = Principal("reader", frozenset({"frontend:read"}))
        self.writer = Principal("writer", frozenset({"frontend:write"}))

    def test_reader(self):
        self.assertIn("index.html", self.tools.list_files(self.reader))
        self.assertEqual(self.tools.read_file(self.reader, "index.html")["content"], "original")

    def test_reader_cannot_write(self):
        sha = self.tools.read_file(self.reader, "index.html")["sha256"]
        with self.assertRaises(PermissionError):
            self.tools.stage_file(self.reader, "index.html", "changed", sha)
        self.assertEqual(self.tools.read_file(self.reader, "index.html")["content"], "original")

    def test_writer(self):
        sha = self.tools.read_file(self.reader, "index.html")["sha256"]
        self.tools.stage_file(self.writer, "index.html", "changed", sha)
        self.assertEqual(self.tools.read_file(self.reader, "index.html")["content"], "changed")

    def test_writer_cannot_read(self):
        with self.assertRaises(PermissionError):
            self.tools.read_file(self.writer, "index.html")

    def test_missing_principal(self):
        for principal in (None, {}, Principal("", frozenset({"frontend:read"})), Principal("user", frozenset())):
            with self.subTest(principal=principal), self.assertRaises(PermissionError):
                self.tools.list_files(principal)

    def test_forbidden_file(self):
        with self.assertRaises(ValueError):
            self.tools.read_file(self.reader, "admin.html")

if __name__ == "__main__":
    unittest.main()
