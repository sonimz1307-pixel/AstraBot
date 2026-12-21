import ast
import pathlib
import unittest

SOURCE = pathlib.Path(__file__).resolve().parents[1] / "worker_gen.py"

class BoundedPrefetchTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse(SOURCE.read_text())
        cls.fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "worker_loop")
        cls.src = ast.unparse(cls.fn)

    def test_capacity_reserved_before_redis_dequeue(self):
        self.assertLess(self.src.index("await sem.acquire()"), self.src.index("await dequeue_job("))

    def test_slot_released_for_empty_job_and_dequeue_exception(self):
        tries = [n for n in ast.walk(self.fn) if isinstance(n, ast.Try)]
        self.assertTrue(any(any(ast.unparse(x) == "sem.release()" for x in ast.walk(h)) for t in tries for h in t.handlers))
        empty = [n for n in ast.walk(self.fn) if isinstance(n, ast.If) and ast.unparse(n.test) == "not job"]
        self.assertTrue(empty)
        self.assertTrue(any(any(ast.unparse(x) == "sem.release()" for x in ast.walk(n)) for n in empty))

    def test_slot_released_after_job_completion(self):
        runner = next(n for n in ast.walk(self.fn) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_run_one")
        self.assertTrue(any(isinstance(n, ast.Expr) and ast.unparse(n.value) == "sem.release()" for n in ast.walk(runner)))


    async def test_runtime_never_exceeds_reserved_concurrency(self):
        import asyncio
        tree = ast.parse(SOURCE.read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "worker_loop")
        active = 0
        peak = 0
        delivered = 0
        class StopLoop(Exception):
            pass
        async def dequeue_job(*, queue_name, timeout_sec):
            nonlocal delivered
            if delivered >= 8:
                raise StopLoop()
            delivered += 1
            return {"job_id": delivered}
        async def handle_job(job):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.005)
            active -= 1
        ns = {"asyncio": asyncio, "Dict": dict, "Any": object,
              "MAX_CONCURRENCY": 2, "GEN_QUEUE_NAME": "gen",
              "dequeue_job": dequeue_job, "handle_job": handle_job}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "<worker>", "exec"), ns)
        with self.assertRaises(StopLoop):
            await asyncio.wait_for(ns["worker_loop"](), timeout=1)
        await asyncio.sleep(0.02)
        self.assertEqual(delivered, 8)
        self.assertLessEqual(peak, 2)

    async def test_siteimage_independent_pools(self):
        import asyncio
        from collections import Counter

        tree = ast.parse((SOURCE.parent / "worker_workspace_image.py").read_text(encoding="utf8"))
        names = {"_consume_queue", "_run_acquired_job"}
        functions = [node for node in tree.body if getattr(node, "name", "") in names]
        limits = {"image": 3, "gpt": 5, "lite": 2, "seedream": 1, "midjourney": 1}
        active, fetched = Counter(), Counter()
        full, release = asyncio.Event(), asyncio.Event()

        async def dequeue_job(*, timeout_sec, queue_names):
            name = queue_names[0]
            fetched[name] += 1
            if fetched[name] > limits[name]:
                await asyncio.Event().wait()
            return {"pool": name}

        async def process(job):
            name = job["pool"]
            active[name] += 1
            if sum(active.values()) == sum(limits.values()):
                full.set()
            try:
                await release.wait()
            finally:
                active[name] -= 1

        ns = dict(asyncio=asyncio, Dict=dict, Any=object, dequeue_job=dequeue_job)
        exec(compile(ast.Module(functions, []), "<siteimage>", "exec"), ns)
        consumers = [asyncio.create_task(ns["_consume_queue"](
            queue_name=k, sem=asyncio.Semaphore(v), processor=process, queue_label=k))
            for k, v in limits.items()]
        try:
            await asyncio.wait_for(full.wait(), 2)
            self.assertEqual(active, limits)
            self.assertEqual(fetched, limits)
        finally:
            for task in consumers:
                task.cancel()
            release.set()
            await asyncio.gather(*consumers, return_exceptions=True)
        self.assertEqual(sum(active.values()), 0)
