-- Staging only. Aggregate views expose no identifiers.
BEGIN;
CREATE VIEW nabex_analytics.daily_payment_reconciliation AS
WITH p AS (
 SELECT id, created_at, COALESCE(NULLIF(trim(meta::jsonb->>'payment_id'),''),NULLIF(trim(meta::jsonb->>'ref_tag'),''),NULLIF(trim(ref_id::text),''), 'ledger:'||id::text) AS payment_key,
 (SELECT val::numeric FROM unnest(ARRAY[meta::jsonb->>'amount_rub',meta::jsonb->>'rub',meta::jsonb->>'amount',meta::jsonb->'metadata'->>'amount_rub',meta::jsonb->'metadata'->>'rub',meta::jsonb->'metadata'->>'amount']) WITH ORDINALITY AS a(val,n) WHERE CASE WHEN val ~ '^[0-9]{1,18}(\.[0-9]{1,8})?$' THEN val::numeric > 0 ELSE false END ORDER BY n LIMIT 1) AS amount
 FROM public.bot_balance_ledger WHERE delta_tokens > 0 AND reason IN ('yookassa_topup','yookassa_subscription')
), ranked AS (
 SELECT *, row_number() OVER (PARTITION BY payment_key ORDER BY created_at,id) AS rn, min(amount) OVER (PARTITION BY payment_key) AS lo, max(amount) OVER (PARTITION BY payment_key) AS hi FROM p
)
SELECT (created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
 count(*) FILTER (WHERE rn=1) AS unique_payment_keys,
 count(*) FILTER (WHERE rn>1) AS duplicate_rows,
 count(*) FILTER (WHERE rn=1 AND lo<>hi) AS conflicting_amount_keys,
 count(*) FILTER (WHERE rn=1 AND (lo IS NULL OR lo<>hi)) AS unresolved_amount_keys,
 sum(lo) FILTER (WHERE rn=1 AND lo=hi) AS deduplicated_recorded_rub
FROM ranked GROUP BY 1;
CREATE VIEW nabex_analytics.daily_token_refunds AS
SELECT (created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
 count(*) AS refund_entries, sum(delta_tokens) AS refunded_tokens
FROM public.bot_balance_ledger WHERE delta_tokens>0 AND reason ~* '(refund|возврат)' AND reason !~* '(yookassa|payment|topup|stars)' GROUP BY 1;
CREATE VIEW nabex_analytics.daily_provider_estimates AS
WITH c AS (
 SELECT (created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
 CASE WHEN reason ~* 'seedance25' THEN 'Seedance 2.5' WHEN reason ~* 'seedance' THEN 'Seedance' ELSE 'Other' END AS model,
 CASE WHEN meta::jsonb->>'provider_cost_usd' ~ '^[0-9]{1,18}(\.[0-9]{1,12})?$' THEN (meta::jsonb->>'provider_cost_usd')::numeric END AS estimate
 FROM public.bot_balance_ledger WHERE delta_tokens<0 AND reason !~* '(refund|возврат|topup|payment|yookassa|stars|partner|payout|admin_|balance_merge|merge)'
)
SELECT day_msk,model,count(*) AS charge_entries,count(estimate) AS priced_entries,sum(estimate) AS estimated_provider_usd FROM c GROUP BY 1,2;
REVOKE ALL ON nabex_analytics.daily_payment_reconciliation,nabex_analytics.daily_token_refunds,nabex_analytics.daily_provider_estimates FROM PUBLIC;
COMMIT;
