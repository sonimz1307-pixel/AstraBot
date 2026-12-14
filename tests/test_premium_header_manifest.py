import tempfile
import unittest
from pathlib import Path
from scripts.premium_header_manifest import manifest, TARGETS

class ManifestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old = Path(tmp.name)/"old"
        self.new = Path(tmp.name)/"new"
        self.old.mkdir()
        self.new.mkdir()
        for root in (self.old,self.new):
            (root/"app.js").write_text("unchanged")
        (self.old/"index.html").write_text("old")
        for name in TARGETS:
            (self.new/name).write_text("new "+name)

    def test_exact_scope(self):
        result = manifest(self.old,self.new)
        self.assertEqual(set(result["files"]),set(TARGETS))
        self.assertTrue(result["non_release_files_verified"])
        self.assertIsNone(result["files"]["premium-header.js"]["before"])

    def test_changed_app_rejected(self):
        (self.new/"app.js").write_text("changed")
        with self.assertRaises(ValueError):
            manifest(self.old,self.new)

    def test_extra_file_rejected(self):
        (self.new/"extra.js").write_text("extra")
        with self.assertRaises(ValueError):
            manifest(self.old,self.new)

    def test_missing_asset_rejected(self):
        (self.new/"premium-header.js").unlink()
        with self.assertRaises(ValueError):
            manifest(self.old,self.new)

    def test_conflicting_asset_rejected(self):
        (self.old/"premium-header.js").write_text("different")
        with self.assertRaises(ValueError):
            manifest(self.old,self.new)

    def test_symlink_rejected(self):
        (self.new/"link").symlink_to(self.old/"app.js")
        with self.assertRaises(ValueError):
            manifest(self.old,self.new)
