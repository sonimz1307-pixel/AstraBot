import ast
import pathlib
import unittest

SOURCE = pathlib.Path(__file__).resolve().parents[1] / "worker_gen.py"

class BoundedPrefetchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse(SOURCE.read_text())
        cls.fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "worker_loop")

    def test_capacity_reserved_before_redis_dequeue(self):
        body = self.fn.body
        acquire = next(i for i, n in enumerate(body) if isinstance(n, ast.Expr) and ast.unparse(n.value) == "await sem.acquire()")
        dequeue = next(i for i, n in enumerate(body) if isinstance(n, ast.Try) and any(isinstance(x, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "job" for t in x.targets) for x in n.body))
        self.assertLess(acquire, dequeue)

    def test_slot_released_for_empty_job_and_dequeue_exception(self):
        attempt = next(n for n in self.fn.body if isinstance(n, ast.Try))
        self.assertTrue(any(isinstance(n, ast.Expr) and ast.unparse(n.value) == "sem.release()" for n in attempt.handlers[0].body))
        self.assertTrue(any(isinstance(n, ast.Expr) and ast.unparse(n.value) == "sem.release()" for n in self.fn.body if isinstance(n, ast.If)))
        self.assertTrue(any(isinstance(n, ast.Raise) for n in attempt.handlers[0].body))

    def test_slot_released_after_job_completion(self):
        runner = next(n for n in self.fn.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_run_one")
        self.assertTrue(any(isinstance(n, ast.Expr) and ast.unparse(n.value) == "sem.release()" for n in runner.body[-1].body))

