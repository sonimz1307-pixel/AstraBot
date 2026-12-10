import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts.premium_header_manifest import TARGETS, manifest
from scripts import premium_header_release as release

class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.site, self.old, self.new, self.backup = [root/n for n in ("site","old","new","backup")]
        for d in (self.site,self.old,self.new):
            d.mkdir()
            (d/"app.js").write_text("unchanged")
        for d in (self.site,self.old):
            (d/"index.html").write_text("original")
            (d/"index.html").chmod(0o640)
        for n in TARGETS:
            (self.new/n).write_text("new "+n)
        self.approved = hashlib.sha256(json.dumps(manifest(self.old,self.new),
            sort_keys=True,separators=(",",":")).encode()).hexdigest()

    def publish(self):
        return release.publish(self.site,self.old,self.new,self.backup,self.approved)

    def test_roundtrip(self):
        self.publish()
        for n in TARGETS:
            self.assertEqual((self.site/n).read_bytes(),(self.new/n).read_bytes())
        self.assertEqual((self.site/"app.js").read_text(),"unchanged")
        release.rollback(self.site,self.backup)
        self.assertEqual((self.site/"index.html").read_text(),"original")
        self.assertEqual((self.site/"index.html").stat().st_mode & 0o777,0o640)
        for n in TARGETS[1:]:
            self.assertFalse((self.site/n).exists())

    def test_stale_site(self):
        (self.site/"index.html").write_text("concurrent")
        with self.assertRaises(ValueError):
            self.publish()
        self.assertFalse(self.backup.exists())

    def test_wrong_approval(self):
        self.approved = "0"*64
        with self.assertRaises(ValueError):
            self.publish()
        self.assertFalse(self.backup.exists())

    def test_failed_publication_restores(self):
        original = release.replace
        def fail_index(path,data,meta):
            if path.name == "index.html":
                raise OSError("simulated failure")
            return original(path,data,meta)
        with patch.object(release,"replace",side_effect=fail_index):
            with self.assertRaises(OSError):
                self.publish()
        self.assertEqual((self.site/"index.html").read_text(),"original")
        for n in TARGETS[1:]:
            self.assertFalse((self.site/n).exists())

    def test_rollback_rejects_concurrent_change(self):
        self.publish()
        (self.site/"index.html").write_text("concurrent")
        with self.assertRaises(ValueError):
            release.rollback(self.site,self.backup)
        self.assertEqual((self.site/"index.html").read_text(),"concurrent")

    def test_rollback_rejects_corrupt_backup(self):
        self.publish()
        (self.backup/"index.html").write_text("corrupt")
        with self.assertRaises(ValueError):
            release.rollback(self.site,self.backup)
        self.assertEqual((self.site/"index.html").read_bytes(),(self.new/"index.html").read_bytes())
