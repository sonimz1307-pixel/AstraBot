import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location('timeweb_release', Path(__file__).resolve().parents[1] / 'scripts/timeweb_site_release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='timeweb-release-test-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source, self.target = self.base / 'release', self.base / 'website'
        (self.source / 'site').mkdir(parents=True)
        self.target.mkdir()
        self.old_release = release.RELEASE
        release.RELEASE = self.source
        self.addCleanup(setattr, release, 'RELEASE', self.old_release)
        self.entries = {}
        for name in ['index.html', 'styles.css']:
            (self.source / 'site' / name).write_bytes(b'candidate')
            (self.target / name).write_bytes(b'previous')
            self.entries[name] = {'sha256': release.sha(b'candidate'), 'bytes': 9, 'previous_sha256': release.sha(b'previous')}
        (self.target / 'nabex-payments.js').write_bytes(b'protected payment')
        self.manifest = {'files': self.entries, 'protected_files': {'nabex-payments.js': release.sha(b'protected payment')}}
        self.save_manifest()

    def save_manifest(self):
        (self.source / 'manifest.json').write_text(json.dumps(self.manifest))

    def run_release(self, apply=True):
        with contextlib.redirect_stdout(io.StringIO()):
            return release.publish(apply=apply, root=self.target, backup_root=self.base)

    def test_dry_run_is_read_only(self):
        result = self.run_release(False)
        self.assertEqual(len(result['changes']), 2)
        self.assertEqual((self.target / 'index.html').read_bytes(), b'previous')
        self.assertEqual(list(self.base.glob('nabex-static-release-*')), [])

    def test_publish_backup_repeat_and_payment_preservation(self):
        result = self.run_release()
        self.assertEqual((Path(result['backup']) / 'files/index.html').read_bytes(), b'previous')
        self.assertEqual((self.target / 'index.html').read_bytes(), b'candidate')
        self.assertEqual((self.target / 'nabex-payments.js').read_bytes(), b'protected payment')
        self.assertEqual(self.run_release()['changes'], [])

    def test_unrecorded_change_blocks_every_write(self):
        (self.target / 'styles.css').write_bytes(b'concurrent')
        with self.assertRaises(ValueError):
            self.run_release()
        self.assertEqual((self.target / 'index.html').read_bytes(), b'previous')

    def test_payment_mismatch_blocks_every_write(self):
        (self.target / 'nabex-payments.js').write_bytes(b'other payment revision')
        with self.assertRaises(ValueError):
            self.run_release()
        self.assertEqual((self.target / 'index.html').read_bytes(), b'previous')

    def test_payload_cannot_include_payment(self):
        self.manifest['files']['nabex-payments.js'] = self.entries['index.html']
        self.save_manifest()
        with self.assertRaises(ValueError):
            self.run_release()

    def test_failure_rolls_back_previous_writes(self):
        actual = release.atomic_write
        calls = 0
        def injected(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError('injected write failure')
            return actual(*args)
        with mock.patch.object(release, 'atomic_write', side_effect=injected):
            with self.assertRaises(OSError):
                self.run_release()
        self.assertEqual((self.target / 'index.html').read_bytes(), b'previous')
        self.assertEqual((self.target / 'styles.css').read_bytes(), b'previous')

    def test_path_traversal_is_rejected(self):
        self.manifest['files']['../outside'] = self.entries['index.html']
        self.save_manifest()
        with self.assertRaises(ValueError):
            self.run_release()


if __name__ == '__main__':
    unittest.main()
