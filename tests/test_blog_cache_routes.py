import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('blog_cache', Path(__file__).resolve().parents[1] / 'scripts/apply_blog_cache_routes.py')
cache = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cache)

class BlogCacheTests(unittest.TestCase):
    def test_patch_is_scoped_and_idempotent(self):
        home = '<a href="/blog/">Blog</a><script src="/nabex-payments.js"></script>'
        config = 'server { root /var/www/nabex-site; }\nserver { root /var/www/nabex-site; }'
        a, b = cache.plan(home, config)
        self.assertIn(b'/blog/?v=', a)
        self.assertIn(b'/nabex-payments.js', a)
        self.assertEqual(b.count(cache.MARKER.encode()), 2)
        self.assertEqual(cache.plan(a.decode(), b.decode()), (a,b))

    def test_unexpected_configuration_rejected(self):
        for config in ['root /var/www/nabex-site;', 'add_header X-Test yes;\nroot /var/www/nabex-site;\nroot /var/www/nabex-site;']:
            with self.assertRaises(AssertionError):
                cache.plan('<a href="/blog/">Blog</a>', config)

if __name__ == '__main__':
    unittest.main()
