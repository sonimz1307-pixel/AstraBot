"""Contract checks for model labels in the provider estimate SQL view."""
from pathlib import Path
import unittest


class ProviderEstimateModelMappingTests(unittest.TestCase):
    def test_provider_cost_view_uses_model_metadata_and_shared_categories(self):
        sql = Path("analytics/sql/003_reconciliation.sql").read_text(encoding="utf-8")
        view = sql.split("CREATE VIEW nabex_analytics.daily_provider_estimates AS", 1)[1]
        view = view.split("REVOKE ALL", 1)[0]
        self.assertIn("meta::jsonb->>'ai'", view)
        self.assertIn("meta::jsonb->>'model'", view)
        self.assertIn("meta::jsonb->>'provider'", view)
        for label in (
            "Seedance", "PixVerse", "Grok Video", "Kling", "Sora", "Veo",
            "Midjourney", "Nano Banana", "GPT Image", "Seedream", "Flux",
            "Topaz Video", "Topaz Image", "Suno", "Udio", "Voice / TTS",
        ):
            with self.subTest(label=label):
                self.assertIn(label, view)

    def test_provider_costs_remain_estimates_not_invoice_claims(self):
        sql = Path("analytics/sql/003_reconciliation.sql").read_text(encoding="utf-8")
        view = sql.split("CREATE VIEW nabex_analytics.daily_provider_estimates AS", 1)[1]
        view = view.split("REVOKE ALL", 1)[0]
        self.assertIn("provider_cost_usd", view)
        self.assertIn(r"(\\.[0-9]{1,12})?", view)
        self.assertIn("estimated_provider_usd", view)
        self.assertIn("count(estimate) AS priced_entries", view)


if __name__ == "__main__":
    unittest.main()
