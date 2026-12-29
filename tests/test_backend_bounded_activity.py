import ast
import asyncio
import unittest
from pathlib import Path
from typing import Any, Dict


class FakeLoop:
    def __init__(self, loop):
        self.loop = loop
        self.submissions = []

    def run_in_executor(self, executor, fn, payload):
        future = self.loop.create_future()
        self.submissions.append((future, payload))
        return future


class ActivityTests(unittest.IsolatedAsyncioTestCase):
    async def test_admission_completion_and_failure(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / "main.py").read_text())
        names = {"_ACTIVITY_TRACK_LIMIT", "_ACTIVITY_TRACK_PENDING",
                 "_activity_track_finished", "_schedule_track_user_activity"}
        nodes = []
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in names:
                nodes.append(node)
            elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in node.targets):
                nodes.append(node)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id in names:
                nodes.append(node)
        loop = FakeLoop(asyncio.get_running_loop())
        class AsyncioProxy:
            Future = asyncio.Future
            @staticmethod
            def get_running_loop():
                return loop
        scope = dict(asyncio=AsyncioProxy, Any=Any, Dict=Dict, track_user_activity=lambda user: None)
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "main.py", "exec"), scope)
        schedule = scope["_schedule_track_user_activity"]
        for i in range(1000):
            schedule({"id": i})
        self.assertEqual(len(loop.submissions), 4)
        await asyncio.sleep(0.01)
        schedule({"id": 1001})
        self.assertEqual(len(loop.submissions), 4)
        loop.submissions[0][0].set_exception(RuntimeError("synthetic"))
        await asyncio.sleep(0)
        schedule({"id": 1002})
        self.assertEqual(len(loop.submissions), 5)
        for future, _ in loop.submissions:
            if not future.done():
                future.set_result(None)
        await asyncio.sleep(0)
        self.assertFalse(scope["_ACTIVITY_TRACK_PENDING"])


if __name__ == "__main__":
    unittest.main()
