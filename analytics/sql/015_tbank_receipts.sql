-- Aggregate applied T-Bank orders with exactly one matching token credit.
-- Requires the billing source schema from sql/20261206_tbank_payments.sql.
BEGIN;

CREATE OR REPLACE VIEW nabex_analytics.daily_tbank_receipts AS
WITH verified_orders AS (
    SELECT (sale.applied_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
           sale.amount_kopecks,
           CASE
             WHEN exact_account.account_count = 1 THEN
               CASE WHEN exact_account.telegram_user_id > 0
                    THEN 'tg:' || exact_account.telegram_user_id::text
                    ELSE 'site:' || sale.user_id::text END
             WHEN exact_account.account_count = 0 AND linked.account_count = 1
               THEN 'tg:' || sale.user_id::text
             WHEN exact_account.account_count = 0 AND linked.account_count = 0
               THEN 'billing:' || sale.user_id::text
           END AS customer_key
      FROM public.nabex_tbank_orders sale
      JOIN LATERAL (
          SELECT l.telegram_user_id, l.delta_tokens, l.reason, l.meta::jsonb AS metadata,
                 count(*) OVER () AS credit_count
            FROM public.bot_balance_ledger l
           WHERE l.ref_id::text = sale.id::text
      ) credit ON credit.credit_count = 1
      CROSS JOIN LATERAL (
          SELECT count(*) AS account_count, min(wa.telegram_user_id) AS telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.id = sale.user_id
      ) exact_account
      LEFT JOIN LATERAL (
          SELECT count(*) AS account_count FROM public.workspace_accounts wa
           WHERE wa.telegram_user_id = sale.user_id
      ) linked ON exact_account.account_count = 0
     WHERE sale.state = 'applied' AND sale.applied_at IS NOT NULL
       AND credit.telegram_user_id = sale.user_id AND credit.delta_tokens = sale.tokens
       AND credit.reason = CASE WHEN sale.plan_code IS NULL THEN 'tbank_topup' ELSE 'tbank_subscription' END
       AND credit.metadata->>'provider' = 'tbank'
       AND credit.metadata->>'order_id' = sale.id::text
       AND credit.metadata->>'payment_id' = sale.bank_payment_id
       AND credit.metadata->'amount_rub' = to_jsonb(sale.amount_kopecks::numeric / 100)
)
SELECT day_msk, count(*) AS payment_count,
       round(sum(amount_kopecks)::numeric / 100, 2) AS gross_receipts_rub,
       count(DISTINCT customer_key) AS distinct_customers
  FROM verified_orders
 GROUP BY day_msk;

REVOKE ALL ON nabex_analytics.daily_tbank_receipts FROM PUBLIC;

DO $tbank_receipts_grants$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nabex_analytics_mcp') THEN
        GRANT SELECT ON nabex_analytics.daily_tbank_receipts TO nabex_analytics_mcp;
    END IF;
END;
$tbank_receipts_grants$;

ALTER TABLE nabex_analytics.query_access_budget
    DROP CONSTRAINT IF EXISTS query_access_budget_metric_check;
ALTER TABLE nabex_analytics.query_access_budget
    ADD CONSTRAINT query_access_budget_metric_check CHECK (metric IN (
        'clients', 'payments', 'free_usage', 'payment_reconciliation',
        'token_refunds', 'provider_estimates', 'paid_generations',
        'provider_evidence', 'provider_usage', 'cash_refunds', 'revenue', 'tbank_receipts'
    ));

CREATE OR REPLACE FUNCTION nabex_analytics.consume_query_budget(
    p_subject_fingerprint bytea,
    p_metric text,
    p_start_date date DEFAULT NULL,
    p_end_date date DEFAULT NULL
) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, nabex_analytics
AS $budget$
DECLARE
    v_now timestamptz := clock_timestamp();
    v_recent_count integer;
BEGIN
    IF p_subject_fingerprint IS NULL OR octet_length(p_subject_fingerprint) <> 32
       OR p_metric IS NULL OR p_metric NOT IN (
           'clients', 'payments', 'free_usage', 'payment_reconciliation',
           'token_refunds', 'provider_estimates', 'paid_generations',
           'provider_evidence', 'provider_usage', 'cash_refunds', 'revenue', 'tbank_receipts'
       )
       OR (p_metric = 'clients' AND (p_start_date IS NOT NULL OR p_end_date IS NOT NULL))
       OR (p_metric <> 'clients' AND (
           p_start_date IS NULL OR p_end_date IS NULL
           OR p_end_date <= p_start_date
           OR p_end_date - p_start_date > 366
       )) THEN
        RAISE EXCEPTION 'invalid analytics query budget request';
    END IF;

    PERFORM pg_advisory_xact_lock(
        hashtextextended(encode(p_subject_fingerprint, 'hex'), 0)
    );

    DELETE FROM nabex_analytics.query_access_budget
     WHERE requested_at < v_now - interval '30 days';

    SELECT count(*) INTO v_recent_count
      FROM nabex_analytics.query_access_budget
     WHERE subject_fingerprint = p_subject_fingerprint
       AND requested_at >= v_now - interval '24 hours';
    IF v_recent_count >= 20 THEN
        RETURN false;
    END IF;

    IF EXISTS (
        SELECT 1
          FROM nabex_analytics.query_access_budget q
         WHERE q.subject_fingerprint = p_subject_fingerprint
           AND q.requested_at >= v_now - interval '24 hours'
           AND (
               (p_metric = 'clients' AND q.metric = 'clients')
               OR (p_metric <> 'clients'
                   AND q.start_date IS NOT NULL
                   AND q.end_date IS NOT NULL
                   AND daterange(q.start_date, q.end_date, '[)')
                       && daterange(p_start_date, p_end_date, '[)'))
           )
    ) THEN
        RETURN false;
    END IF;

    INSERT INTO nabex_analytics.query_access_budget
        (subject_fingerprint, metric, start_date, end_date, requested_at)
    VALUES
        (p_subject_fingerprint, p_metric, p_start_date, p_end_date, v_now);
    RETURN true;
END;
$budget$;

REVOKE ALL ON FUNCTION nabex_analytics.consume_query_budget(bytea, text, date, date)
    FROM PUBLIC;

COMMIT;
