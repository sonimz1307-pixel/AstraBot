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


class MotionDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def run_download(self, legacy=None, fail=False, empty=False):
        tree = ast.parse(SOURCE.read_text())
        blocks = [n for n in ast.walk(tree) if isinstance(n, ast.If)
                  and ast.unparse(n.test) == "not video_bytes"
                  and "tg_download_file_bytes" in ast.unparse(n)]
        self.assertEqual(len(blocks), 1)
        calls = []
        async def path(fid):
            calls.append(("path", fid))
            return "test-path"
        async def download(p):
            calls.append(("download", p))
            if fail:
                raise RuntimeError("offline")
            return b"" if empty else b"video"
        async def send(*args, **kwargs):
            calls.append(("error",))
        from unittest.mock import Mock
        env = dict(tg_get_file_path=path, tg_download_file_bytes=download,
                   tg_send_message=send, chat_id=1, user_id=1,
                   _main_menu_for=Mock(return_value={}))
        fn = ast.AsyncFunctionDef(name="exercise", args=ast.arguments(
            posonlyargs=[], args=[ast.arg(arg="video_bytes"), ast.arg(arg="video_file_id")],
            kwonlyargs=[], kw_defaults=[], defaults=[]),
            body=[blocks[0], ast.Return(value=ast.Name(id="video_bytes", ctx=ast.Load()))],
            decorator_list=[])
        exec(compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])), "<motion>", "exec"), env)
        return await env["exercise"](legacy, "test-id"), calls

    async def test_deferred_download(self):
        result, calls = await self.run_download()
        self.assertEqual(result, b"video")
        self.assertEqual(calls, [("path", "test-id"), ("download", "test-path")])

    async def test_legacy_bytes(self):
        self.assertEqual(await self.run_download(legacy=b"old"), (b"old", []))

    async def test_download_failure_stops_flow(self):
        for options in ({"fail": True}, {"empty": True}):
            result, calls = await self.run_download(**options)
            self.assertEqual(result, {"ok": True})
            self.assertEqual(calls[-1], ("error",))
