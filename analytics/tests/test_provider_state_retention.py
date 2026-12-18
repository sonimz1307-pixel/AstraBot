"""Protect terminal Redis evidence from premature cleanup."""
import ast
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKER_PATH = ROOT / "worker_workspace_media.py"
WORKER_SOURCE = WORKER_PATH.read_text(encoding="utf-8")
WORKER_TREE = ast.parse(WORKER_SOURCE)


def _function(name):
    return next(
        node for node in ast.walk(WORKER_TREE)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


def _calls(node):
    return [
        item for item in ast.walk(node)
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Name)
    ]


class ProviderStateRetentionTests(unittest.TestCase):
    def test_terminal_worker_paths_keep_state_for_thirty_days(self):
        worker_slots = (
            "_wan3_worker_slot",
            "_seedance25_worker_slot",
            "_kling3_kie_worker_slot",
            "_workspace_music_worker_slot",
            "_kling3_turbo_worker_slot",
        )
        for name in worker_slots:
            with self.subTest(worker=name):
                calls = _calls(_function(name))
                state_writes = [
                    call for call in calls
                    if isinstance(call.func, ast.Name)
                    and call.func.id == "set_reliable_job_state"
                ]
                terminal_writes = [
                    call for call in state_writes
                    if any(
                        isinstance(node, ast.Constant)
                        and node.value == "terminal"
                        for node in ast.walk(call)
                    )
                ]
                self.assertTrue(terminal_writes, "terminal state write must exist")
                self.assertTrue(
                    any(
                        any(
                            keyword.arg == "ttl_sec"
                            and isinstance(keyword.value, ast.BinOp)
                            and ast.unparse(keyword.value) == "30 * 24 * 3600"
                            for keyword in call.keywords
                        )
                        for call in terminal_writes
                    ),
                    "terminal state must have a 30-day retention window",
                )
                self.assertFalse(
                    any(
                        call.func.id == "delete_reliable_job_state"
                        for call in calls
                    ),
                    "worker must not delete state needed by analytics reconciliation",
                )


if __name__ == "__main__":
    unittest.main()
