"""Exercise publication and recovery on disposable files, without network calls."""
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/publish_blog_release.py'

class BlogPublisherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='blog-publisher-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'site'
        self.blog = self.root / 'blog'
        self.blog.mkdir(parents=True)
        self.payment = self.root / 'nabex-payments.js'
        self.payment.write_bytes(b'existing payment')
        self.old = b'original published index'
        self.new = b'reviewed themed index'
        (self.blog / 'index.html').write_bytes(self.old)
        spec = importlib.util.spec_from_file_location('blog_publisher', SCRIPT)
        self.publisher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.publisher)
        self.publisher.ROOT = self.root
        self.publisher.BLOG = self.blog
        self.files = {'index.html': self.new, 'blog-theme.css': b'new shared CSS'}
        self.manifest = {'files': {
            'index.html': {'sha256':self.sha(self.new), 'captured_sha256':self.sha(self.old), 'bytes':len(self.new)},
            'blog-theme.css': {'sha256':self.sha(self.files['blog-theme.css']), 'bytes':len(self.files['blog-theme.css']), 'origin':'authored theme asset'},
        }}

    @staticmethod
    def sha(data):
        return hashlib.sha256(data).hexdigest()

    def archive(self):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode='w:gz') as archive:
            payloads = {'docs/blog-source-manifest.json':json.dumps(self.manifest).encode()}
            payloads.update({'web_workspace_frontend/blog/'+name:data for name,data in self.files.items()})
            for name, data in payloads.items():
                info = tarfile.TarInfo('AstraBot-fixture/' + name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        return output.getvalue()

    def invoke(self, apply=True):
        mkdir = tempfile.mkdtemp
        command = ['publish', '--commit', '1' * 40] + (['--apply'] if apply else [])
        with mock.patch.object(sys, 'argv', command), \
             mock.patch.object(self.publisher, 'urlopen', return_value=io.BytesIO(self.archive())) as request, \
             mock.patch.object(self.publisher.os, 'chown', create=True), \
             mock.patch.object(self.publisher.tempfile, 'mkdtemp', side_effect=lambda **kw:mkdir(prefix=kw.get('prefix',''),dir=self.tmp.name)), \
             contextlib.redirect_stdout(io.StringIO()):
            self.publisher.main()
        self.assertEqual(request.call_count, 1)
        self.assertEqual(self.payment.read_bytes(), b'existing payment')

    def test_dry_run_has_no_writes(self):
        self.invoke(apply=False)
        self.assertEqual((self.blog/'index.html').read_bytes(), self.old)
        self.assertFalse((self.blog/'blog-theme.css').exists())

    def test_publish_and_repeat_are_safe(self):
        self.invoke()
        self.assertEqual((self.blog/'index.html').read_bytes(), self.new)
        self.assertEqual((self.blog/'blog-theme.css').read_bytes(), self.files['blog-theme.css'])
        self.invoke()

    def test_conflicting_live_edit_blocks_all_writes(self):
        (self.blog/'index.html').write_bytes(b'concurrent live edit')
        with self.assertRaisesRegex(RuntimeError, 'baseline changed'):
            self.invoke()
        self.assertEqual((self.blog/'index.html').read_bytes(), b'concurrent live edit')
        self.assertFalse((self.blog/'blog-theme.css').exists())

    def test_failed_second_write_rolls_back_first(self):
        replace = self.publisher.replace_file
        calls = 0
        def fail_once(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('injected write failure')
            return replace(*args)
        with mock.patch.object(self.publisher, 'replace_file', side_effect=fail_once):
            with self.assertRaisesRegex(OSError, 'injected write failure'):
                self.invoke()
        self.assertEqual((self.blog/'index.html').read_bytes(), self.old)
        self.assertFalse((self.blog/'blog-theme.css').exists())
        self.assertEqual(self.payment.read_bytes(), b'existing payment')

if __name__ == '__main__':
    unittest.main()
