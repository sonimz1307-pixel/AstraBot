"""Static contract tests for the NABEX admin analytics dashboard page."""
from pathlib import Path
import unittest


class AdminAnalyticsPageTests(unittest.TestCase):
    def test_dashboard_has_authenticated_read_only_api_calls(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("/api/admin/analytics/metrics", html)
        self.assertIn("credentials:'same-origin'", html)
        self.assertIn("Нет действующей административной сессии", html)
        self.assertNotIn("X-Admin-Token", html)
        self.assertNotIn("admin_token=", html)

    def test_dashboard_route_requires_existing_admin_session(self):
        main = Path("main.py").read_text(encoding="utf-8")
        self.assertIn("from app.services.admin_auth import require_admin_request", main)
        self.assertIn("async def admin_analytics_page(request: Request):", main)
        route = main.split('async def admin_analytics_page(request: Request):', 1)[1].split(
            '@app.get("/webapp/account"', 1
        )[0]
        self.assertIn("require_admin_request(request)", route)

    def test_theme_switch_and_responsive_layout_exist(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("data-theme=light", html)
        self.assertIn('data-theme="dark"', html)
        self.assertIn("nabex-admin-theme", html)
        self.assertIn("@media(max-width:560px)", html)

    def test_estimates_are_not_labelled_as_actual_provider_invoices(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("Оценка расходов провайдеров", html)
        self.assertIn("Не является подтверждённым счётом провайдера", html)
        self.assertIn("recorded_rub", html)
        self.assertIn("estimated_provider_usd", html)

    def test_provider_costs_are_displayed_in_usd(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("pick(cost,['estimated_provider_usd'],'USD')", html)
        self.assertIn("Оценка расходов провайдеров, USD", html)

    def test_model_usage_and_provider_costs_are_separate(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn('id="model-usage"', html)
        self.assertIn('id="model-costs"', html)
        self.assertIn("charge_events", html)
        self.assertIn("tokens_charged", html)
        self.assertIn("priced_entries", html)
        self.assertIn("estimated_provider_usd", html)
        self.assertIn("Оценка расходов провайдеров, USD", html)
        self.assertIn("Оценочные расходы провайдеров по моделям", html)
        self.assertIn("Оценка расходов провайдеров, USD</div>", html)
        self.assertNotIn("Расходы по провайдерам</div>", html)
        self.assertIn("Списания токенов и оценочные расходы показаны раздельно", html)

    def test_model_profitability_is_not_presented_without_complete_evidence(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn('id="model-profitability"', html)
        self.assertIn('data-status="evidence-required"', html)
        self.assertIn("Пока нет подтверждённых данных", html)
        self.assertIn("Связь платежа, начисления и генерации", html)
        self.assertIn("Подтверждённая запись провайдера с generation_ref", html)
        self.assertIn("Комиссии", html)
        self.assertIn("Требует атрибуции", html)

    def test_token_ledger_amounts_are_not_mislabeled_as_cash_revenue(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("Начисления токенов YooKassa", html)
        self.assertIn("Сумма из метаданных начислений; не подтверждает зачисление денег", html)
        self.assertIn("Суммы начислений по периодам", html)
        self.assertNotIn("Выручка по периодам", html)

    def test_financial_charts_use_source_period_labels(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("row.day_msk", html)
        self.assertIn("b.title=item.label", html)
        self.assertNotIn("l.textContent=String(i+1)", html)

    def test_page_uses_only_get_for_financial_api(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("method:'GET'", html)
        self.assertNotIn("method:'POST'", html)
        self.assertNotIn("method:'PUT'", html)
        self.assertNotIn("method:'PATCH'", html)
        self.assertNotIn("method:'DELETE'", html)

    def test_dashboard_exposes_reconciliation_and_token_refund_sources(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("'payment_reconciliation'", html)
        self.assertIn("'token_refunds'", html)
        self.assertIn("Сверка платежей", html)
        self.assertIn("Возвраты токенов", html)
        self.assertIn("metrics.length+' источников доступны", html)
        self.assertIn("Реестр токенов не является подтверждением денежных поступлений", html)

    def test_dashboard_labels_tbank_receipts_as_gross(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("'tbank_receipts'", html)
        self.assertIn('id="tbank-receipts"', html)
        self.assertIn("Подтверждённые оплаты до возвратов и комиссий", html)
        self.assertIn("gross_receipts_rub", html)

    def test_dashboard_surfaces_provider_usage_as_native_units_not_money(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn("'provider_usage'", html)
        self.assertIn('id="provider-credits"', html)
        self.assertIn('id="provider-usage"', html)
        self.assertIn("Кредиты KIE по завершённым заданиям", html)
        self.assertIn("не USD/RUB", html)
        self.assertIn("Нативные единицы из ответов провайдера", html)
        self.assertIn("total_usage", html)

    def test_dashboard_shows_complete_combined_recorded_receipts_without_calling_them_profit(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn('id="gross-receipts"', html)
        self.assertIn("sumRecordedGrossReceipts", html)
        self.assertIn("deduplicated_recorded_rub", html)
        self.assertIn("unresolved_amount_keys", html)
        self.assertIn("conflicting_amount_keys", html)
        self.assertIn("Нет полного итога", html)
        self.assertIn("До возвратов, комиссий и себестоимости; не прибыль", html)
        self.assertIn('id="kie-cost-rub"', html)
        self.assertIn('id="kie-model-costs"', html)
        self.assertIn("calculateKieCosts", html)
        self.assertIn("KIE_PURCHASE_RUB=115880", html)
        self.assertIn("KIE_PURCHASE_CREDITS=275000", html)
        helper = html.split("function sumRecordedGrossReceipts", 1)[1].split("function pick", 1)[0]
        self.assertNotIn("estimated_", helper)

    def test_dashboard_surfaces_duplicate_and_unresolved_payment_kpis(self):
        html = Path("admin_analytics.html").read_text(encoding="utf-8")
        self.assertIn('id="duplicate-payments"', html)
        self.assertIn('id="unresolved-payments"', html)
        self.assertIn('id="token-refunds"', html)
        self.assertIn("duplicate_rows", html)
        self.assertIn("unresolved_amount_keys", html)
        self.assertIn("refunded_tokens", html)
        self.assertIn("'provider_evidence'", html)
        self.assertIn('id="provider-evidence"', html)
        self.assertIn("metrics.length+' источников доступны", html)
        self.assertIn("Сохранённые доказательства заданий", html)


if __name__ == "__main__":
    unittest.main()
