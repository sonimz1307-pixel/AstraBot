-- Review on staging before applying. No production migration is automatic.
BEGIN;
CREATE SCHEMA IF NOT EXISTS nabex_analytics;
REVOKE ALL ON SCHEMA nabex_analytics FROM PUBLIC;
CREATE VIEW nabex_analytics.client_totals AS
WITH tg AS (SELECT DISTINCT telegram_user_id FROM public.bot_users WHERE telegram_user_id > 0),
site AS (SELECT id, telegram_user_id FROM public.workspace_accounts),
keys AS (
 SELECT 'tg:' || telegram_user_id::text AS k FROM tg
 UNION
 SELECT CASE WHEN telegram_user_id > 0 THEN 'tg:' || telegram_user_id::text ELSE 'site:' || id::text END FROM site
)
SELECT (SELECT count(*) FROM keys) AS unique_clients,
 (SELECT count(*) FROM tg) AS telegram_users,
 (SELECT count(*) FROM site) AS site_accounts,
 (SELECT count(DISTINCT telegram_user_id) FROM site WHERE telegram_user_id > 0) AS linked_telegram_ids;
CREATE VIEW nabex_analytics.daily_payment_ledger AS
SELECT (created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
 reason, count(*) AS ledger_entries, sum(delta_tokens) AS tokens_credited
FROM public.bot_balance_ledger
WHERE delta_tokens > 0 AND reason IN ('yookassa_topup','yookassa_subscription','tbank_topup','tbank_subscription')
GROUP BY 1,2;
CREATE VIEW nabex_analytics.daily_free_usage AS
SELECT (created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
 count(*) AS completed_free_events
FROM public.free_usage_events WHERE status = 'completed' GROUP BY 1;
REVOKE ALL ON ALL TABLES IN SCHEMA nabex_analytics FROM PUBLIC;
-- Create a dedicated LOGIN role securely outside this migration, with no inherited
-- roles or elevated privileges. Then grant only:
-- GRANT USAGE ON SCHEMA nabex_analytics TO nabex_analytics_reader;
-- GRANT SELECT ON nabex_analytics.client_totals, nabex_analytics.daily_payment_ledger,
-- nabex_analytics.daily_free_usage TO nabex_analytics_reader;
COMMIT;
