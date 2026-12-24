import ast
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace


class DownloadExpiry(unittest.IsolatedAsyncioTestCase):
    async def test_idle_process_and_lifecycle(self):
        tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf8"))
        names = {"_expire_downloads", "_sweep_downloads", "_start_download_sweeper",
                 "_stop_download_sweeper"}
        nodes = [n for n in tree.body if getattr(n, "name", "") in names]
        for node in nodes:
            node.decorator_list = []
        swept = asyncio.Event()
        delays = []

        async def sleep(seconds):
            delays.append(seconds)
            if len(delays) > 1:
                swept.set()
                await asyncio.Event().wait()

        slots = {"expired": {"ts": 99, "bytes": b"old"}, "boundary": {"ts": 100},
                 "fresh": {"ts": 101}, "invalid": {"ts": "bad"}}
        state = {1: {"dl": slots, "draft": "keep"}, 2: {"dl": {"old": {"ts": 1}}}}
        scope = dict(STATE=state, STATE_TTL_SECONDS=1800, _now=lambda: 1900,
                     _download_sweeper=None, asyncio=SimpleNamespace(
                         sleep=sleep, create_task=asyncio.create_task, CancelledError=asyncio.CancelledError))
        exec(compile(ast.Module(nodes, []), "offline", "exec"), scope)
        await scope["_start_download_sweeper"]()
        task = scope["_download_sweeper"]
        try:
            await scope["_start_download_sweeper"]()
            self.assertIs(task, scope["_download_sweeper"])
            await asyncio.wait_for(swept.wait(), 2)
            self.assertEqual(delays, [60, 60])
            self.assertEqual(set(slots), {"boundary", "fresh"})
            self.assertEqual(state[1]["draft"], "keep")
            self.assertEqual(state[2]["dl"], {})
        finally:
            await scope["_stop_download_sweeper"]()
        self.assertTrue(task.cancelled())
        await scope["_stop_download_sweeper"]()
