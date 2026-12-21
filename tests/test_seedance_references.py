import ast
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock


class ReferenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tree = ast.parse((Path(__file__).parents[1] / "worker_gen.py").read_text(encoding="utf8"))
        fn = next(n for n in tree.body if getattr(n, "name", "") == "_load_references")
        self.fetch = AsyncMock()
        scope = {"tg_download_file_bytes": self.fetch}
        exec(compile(ast.Module([fn], []), "worker_gen.py", "exec"), scope)
        self.load = scope["_load_references"]

    async def test_order_and_limit(self):
        self.fetch.side_effect = [(b"a", ""), (b"b", "")]
        normalize = Mock(side_effect=bytes.upper)
        result = await self.load([" a ", "b", "a", "c"], 3, normalize)
        self.assertEqual(result, [b"A", b"B", b"A"])
        self.assertIs(result[0], result[2])
        self.assertEqual(normalize.call_count, 2)
        self.assertEqual(self.fetch.await_count, 2)

    async def test_empty_results_are_retried(self):
        self.fetch.side_effect = [(b"", ""), (b"ok", "")]
        self.assertEqual(await self.load("a", 3), [])
        self.assertEqual(await self.load([None, " ", "a", "a"], 7), [b"ok"])
