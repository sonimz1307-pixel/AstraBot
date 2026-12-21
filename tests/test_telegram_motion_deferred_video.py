import ast
import pathlib
import unittest

SOURCE = pathlib.Path(__file__).resolve().parents[1] / "main.py"

class MotionVideoStateTests(unittest.TestCase):
    def test_receipt_stores_reference_not_payload(self):
        tree = ast.parse(SOURCE.read_text())
        stores = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)
                  and any(ast.unparse(t) == "km['video_file_id']" for t in n.targets)]
        self.assertEqual(len(stores), 2)
        self.assertTrue(all(ast.unparse(n.value) == "file_id" for n in stores))
        self.assertFalse(any(isinstance(n, ast.Assign) and
            any(ast.unparse(t) == "km['video_bytes']" for t in n.targets)
            for n in ast.walk(tree)))

    def test_legacy_and_deferred_paths_present(self):
        source = SOURCE.read_text()
        self.assertIn('video_bytes = km.get("video_bytes")', source)
        self.assertIn('video_file_id = km.get("video_file_id")', source)
        self.assertIn('if not avatar_bytes or not (video_bytes or video_file_id):', source)
        self.assertIn('video_bytes = await tg_download_file_bytes(await tg_get_file_path(video_file_id))', source)
        self.assertIn('raise RuntimeError("Empty Telegram video")', source)
