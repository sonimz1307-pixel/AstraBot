import hashlib
import tempfile
import unittest
from pathlib import Path
from nabex_frontend_manager.stage import Stage, MAX_BYTES

class StageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.file = self.root / "index.html"
        self.file.write_text("original")
        self.stage = Stage(self.root)
        self.digest = hashlib.sha256(b"original").hexdigest()

    def test_read(self):
        self.assertEqual(self.stage.read("index.html")["sha256"], self.digest)

    def test_replace(self):
        self.stage.replace("index.html", "updated", self.digest)
        self.assertEqual(self.file.read_text(), "updated")

    def test_stale(self):
        with self.assertRaises(ValueError):
            self.stage.replace("index.html", "updated", "0" * 64)
        self.assertEqual(self.file.read_text(), "original")

    def test_traversal(self):
        for name in ("../index.html", "/etc/passwd", "app.js", "admin.html"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.stage.read(name)

    def test_symlink(self):
        self.file.unlink()
        self.file.symlink_to("/etc/passwd")
        with self.assertRaises(OSError):
            self.stage.read("index.html")

    def test_hardlink(self):
        (self.root / "other").hardlink_to(self.file)
        with self.assertRaises(ValueError):
            self.stage.read("index.html")

    def test_size(self):
        with self.assertRaises(ValueError):
            self.stage.replace("index.html", "x" * (MAX_BYTES + 1), self.digest)

    def test_production(self):
        for root in ("/", "/var/www/nabex-site", "/root/nabex-premium-preview"):
            with self.subTest(root=root), self.assertRaises(ValueError):
                Stage(Path(root))

    def test_shared_directory(self):
        self.root.chmod(0o777)
        with self.assertRaises(PermissionError):
            self.stage.read("index.html")

if __name__ == "__main__":
    unittest.main()
