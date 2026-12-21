import asyncio
import ast
import pathlib
import unittest
from unittest.mock import AsyncMock

SOURCE = pathlib.Path(__file__).resolve().parents[1] / "worker_gen.py"

def load_worker_loop():
    tree = ast.parse(SOURCE.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "worker_loop")
    ns = {"asyncio": asyncio, "Dict": dict, "Any": object, "MAX_CONCURRENCY": 2,
          "GEN_QUEUE_NAME": "gen", "handle_job": AsyncMock()}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "<worker>", "exec"), ns)
    return ns["worker_loop"], ns

class BoundedPrefetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_reserves_capacity_before_dequeue(self):
        tree = ast.parse(SOURCE.read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "worker_loop")
        src = ast.unparse(fn)
        self.assertLess(src.index("await sem.acquire()"), src.index("await dequeue_job("))
        self.assertIn("finally:\n    sem.release()", src)
        self.assertIn("if not job:", src)
        self.assertIn("sem.release()", src)

    async def test_worker_releases_slot_on_dequeue_error(self):
        tree = ast.parse(SOURCE.read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "worker_loop")
        src = ast.unparse(fn)
        self.assertIn("except Exception:", src)
        self.assertRegex(src, r"except Exception:.*?sem\.release\(\).*?raise")

