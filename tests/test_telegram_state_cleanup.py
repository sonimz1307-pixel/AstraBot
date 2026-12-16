"""Regression tests for periodic Telegram in-memory state cleanup."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]


def _load_cleanup():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    cleanup = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_cleanup_state"
    )
    clock = {"monotonic": 100.0, "now": 100000.0}
    namespace = {
        "time": SimpleNamespace(monotonic=lambda: clock["monotonic"]),
        "_now": lambda: clock["now"],
        "STATE": {},
        "STATE_TTL_SECONDS": 1800,
        "MIDJOURNEY_SESSION_TTL_SECONDS": 86400,
        "SEEDANCE_RECOVERY_TTL_SECONDS": 21600,
        "AI_CHAT_TTL_SECONDS": 7200,
        "PROCESSED_TTL_SECONDS": 1800,
        "PROCESSED_UPDATES": {},
        "PROCESSED_MESSAGES": {},
        "_STATE_CLEANUP_INTERVAL_SECONDS": 60.0,
        "_LAST_STATE_CLEANUP_MONOTONIC": None,
    }
    module = ast.Module(body=[cleanup], type_ignores=[])
    exec(compile(module, str(ROOT / "main.py"), "exec"), namespace)
    return namespace, clock


class TelegramStateCleanupTests(unittest.TestCase):
    def test_cleanup_runs_immediately_then_skips_until_interval(self):
        ns, clock = _load_cleanup()
        ns["STATE"][(1, 1)] = {"ts": 0}
        ns["PROCESSED_UPDATES"][1] = 0
        ns["PROCESSED_MESSAGES"][(1, 1)] = 0

        ns["_cleanup_state"]()
        self.assertEqual(ns["STATE"], {})
        self.assertEqual(ns["PROCESSED_UPDATES"], {})
        self.assertEqual(ns["PROCESSED_MESSAGES"], {})

        ns["STATE"][(2, 2)] = {"ts": 0}
        ns["PROCESSED_UPDATES"][2] = 0
        clock["monotonic"] = 159.9
        ns["_cleanup_state"]()
        self.assertIn((2, 2), ns["STATE"])
        self.assertIn(2, ns["PROCESSED_UPDATES"])

        clock["monotonic"] = 160.0
        ns["_cleanup_state"]()
        self.assertEqual(ns["STATE"], {})
        self.assertEqual(ns["PROCESSED_UPDATES"], {})

    def test_force_cleanup_bypasses_interval(self):
        ns, clock = _load_cleanup()
        ns["_cleanup_state"]()
        ns["STATE"][(3, 3)] = {"ts": 0}
        clock["monotonic"] = 101.0

        ns["_cleanup_state"](force=True)

        self.assertEqual(ns["STATE"], {})

    def test_expired_state_with_live_model_recovery_is_preserved(self):
        ns, clock = _load_cleanup()
        now = clock["now"]
        ns["STATE"][(4, 4)] = {
            "ts": 0,
            "midjourney_sessions": {"active": {"ts": now - 10}},
        }
        ns["STATE"][(5, 5)] = {
            "ts": 0,
            "seedance_last_submission": {"ts": now - 10},
        }

        ns["_cleanup_state"]()

        self.assertIn((4, 4), ns["STATE"])
        self.assertIn((5, 5), ns["STATE"])


if __name__ == "__main__":
    unittest.main()
