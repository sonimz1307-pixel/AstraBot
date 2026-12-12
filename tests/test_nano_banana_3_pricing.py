import ast
import pathlib
import unittest

from nano_banana_3_pricing import (
    NanoBanana3PricingUnavailable, NanoBanana3QuoteMismatch,
    configured_tariffs, quote_tokens, verify_quote, tariff_response,
)


class PricingTests(unittest.TestCase):
    def setUp(self):
        # Synthetic prices only; not production prices.
        self.env = {f"NABEX_NB3_TOKENS_{size}": str(cost) for size, cost in
                    {"1K": 2, "2K": 3, "4K": 5, "8K": 9}.items()}

    def test_explicit_config(self):
        self.assertEqual(configured_tariffs(self.env), {"1K": 2, "2K": 3, "4K": 5, "8K": 9})
        self.assertEqual(quote_tokens("8k", self.env), 9)

    def test_missing_prices_fail_closed(self):
        self.assertEqual(tariff_response({}), {"available": False, "generation_enabled": False, "tokens": {}})
        with self.assertRaises(NanoBanana3PricingUnavailable):
            quote_tokens("1K", {})

    def test_invalid_prices(self):
        for raw in ("0", "-2", "1.5", "nan", "", "9999999"):
            with self.subTest(raw=raw), self.assertRaises(NanoBanana3PricingUnavailable):
                configured_tariffs({**self.env, "NABEX_NB3_TOKENS_1K": raw})

    def test_decreasing_price_rejected(self):
        with self.assertRaises(NanoBanana3PricingUnavailable):
            configured_tariffs({**self.env, "NABEX_NB3_TOKENS_8K": "1"})

    def test_unknown_resolution(self):
        with self.assertRaises(ValueError):
            quote_tokens("16K", self.env)

    def test_changed_price_rejected(self):
        self.assertEqual(verify_quote("4K", "5", self.env), 5)
        for expected in ("4", "", "5.0"):
            with self.assertRaises(NanoBanana3QuoteMismatch):
                verify_quote("4K", expected, self.env)

    def test_generation_remains_disabled_by_default_and_can_be_advertised_only_explicitly(self):
        response = tariff_response(self.env)
        self.assertTrue(response["available"])
        self.assertFalse(response["generation_enabled"])
        enabled = tariff_response(self.env, generation_enabled=True)
        self.assertTrue(enabled["available"])
        self.assertTrue(enabled["generation_enabled"])

    def test_readonly_endpoint_and_no_paid_route(self):
        path = pathlib.Path(__file__).resolve().parents[1] / "app/routers/web_workspace_api.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        endpoint = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "workspace_nb3_tariffs")
        self.assertTrue(any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                            and d.func.attr == "get" and isinstance(d.args[0], ast.Constant)
                            and d.args[0].value == "/image/nano-banana-3/tariffs" for d in endpoint.decorator_list))
        run = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "workspace_image_run")
        supported = next(n.value for n in ast.walk(run) if isinstance(n, ast.Assign)
                         and any(isinstance(t, ast.Name) and t.id == "supported" for t in n.targets))
        self.assertNotIn("nano_banana_3", ast.literal_eval(supported))
