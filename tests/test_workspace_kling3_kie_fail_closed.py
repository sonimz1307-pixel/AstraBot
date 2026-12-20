from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
ROUTE = (ROOT / "app/routers/web_workspace_api.py").read_text(encoding="utf-8")


class WorkspaceKling3KieFailClosedTests(unittest.TestCase):
    def test_workspace_kling_new_is_rejected_before_side_effects(self):
        guard = ROUTE.index('if provider == "kling" and model == "kling-3.0-new":\n        # Workspace currently builds a Kling-specific reliable job')
        endpoint = ROUTE.index("async def workspace_video_run(")
        upload_setup = ROUTE.index('    start_file = form.get("start_frame")', endpoint)
        charge_path = ROUTE.index('    if provider not in {"wan3", "happywan"} and cost_tokens > 0 and charge_reason:', endpoint)
        self.assertGreater(guard, endpoint)
        self.assertLess(guard, upload_setup)
        self.assertLess(guard, charge_path)
        self.assertIn("Tokens were not charged.", ROUTE[guard:guard + 900])

    def test_workspace_does_not_route_kling_new_to_the_telegram_handler(self):
        worker = (ROOT / "worker_workspace_media.py").read_text(encoding="utf-8")
        self.assertNotIn('if kind == "workspace_kling3_kie_run":', worker)


if __name__ == "__main__":
    unittest.main()
