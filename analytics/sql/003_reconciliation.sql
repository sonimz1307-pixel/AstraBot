-- Staging only. Aggregate views expose no identifiers.
BEGIN;
CREATE VIEW nabex_analytics.daily_payment_reconciliation AS
WITH p AS (
 SELECT id, created_at, CASE
   WHEN NULLIF(trim(meta::jsonb->>'payment_id'), '') IS NOT NULL
     THEN 'payment_id:' || trim(meta::jsonb->>'payment_id')
   WHEN NULLIF(trim(meta::jsonb->>'ref_tag'), '') IS NOT NULL
     THEN 'ref_tag:' || trim(meta::jsonb->>'ref_tag')
   WHEN NULLIF(trim(ref_id::text), '') IS NOT NULL
     THEN 'ref_id:' || trim(ref_id::text)
   ELSE 'ledger:' || id::text
 END AS payment_key,
 (SELECT val::numeric FROM unnest(ARRAY[meta::jsonb->>'amount_rub',meta::jsonb->>'rub',meta::jsonb->>'amount',meta::jsonb->'metadata'->>'amount_rub',meta::jsonb->'metadata'->>'rub',meta::jsonb->'metadata'->>'amount']) WITH ORDINALITY AS a(val,n) WHERE CASE WHEN val ~ '^[0-9]{1,18}(\.[0-9]{1,8})?$' THEN val::numeric > 0 ELSE false END ORDER BY n LIMIT 1) AS amount
 FROM public.bot_balance_ledger WHERE delta_tokens > 0 AND reason IN ('yookassa_topup','yookassa_subscription','tbank_topup','tbank_subscription')
), ranked AS (
 SELECT *,
        row_number() OVER (PARTITION BY payment_key ORDER BY created_at,id) AS rn,
        count(*) OVER (PARTITION BY payment_key) AS key_rows,
        count(amount) OVER (PARTITION BY payment_key) AS amount_rows,
        min(amount) OVER (PARTITION BY payment_key) AS lo,
        max(amount) OVER (PARTITION BY payment_key) AS hi
 FROM p
)
SELECT (created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
 count(*) FILTER (WHERE rn=1) AS unique_payment_keys,
 count(*) FILTER (WHERE rn>1) AS duplicate_rows,
 count(*) FILTER (WHERE rn=1 AND lo<>hi) AS conflicting_amount_keys,
 count(*) FILTER (WHERE rn=1 AND amount_rows = key_rows AND lo = hi AND lo IS NOT NULL) AS priced_payment_keys,
 count(*) FILTER (WHERE rn=1 AND (amount_rows < key_rows OR lo IS NULL OR lo<>hi)) AS unresolved_amount_keys,
 sum(lo) FILTER (WHERE rn=1 AND amount_rows = key_rows AND lo=hi) AS deduplicated_recorded_rub
FROM ranked GROUP BY 1;
CREATE VIEW nabex_analytics.daily_token_refunds AS
SELECT (created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
 count(*) AS refund_entries, sum(delta_tokens) AS refunded_tokens
FROM public.bot_balance_ledger WHERE delta_tokens>0 AND reason ~* '(refund|возврат)' AND reason !~* '(yookassa|payment|topup|stars)' GROUP BY 1;
CREATE VIEW nabex_analytics.daily_provider_estimates AS
WITH c AS (
 SELECT (created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
 lower(trim(reason) || ' ' || coalesce(nullif(meta::jsonb->>'ai',''),nullif(meta::jsonb->>'model',''),meta::jsonb->>'provider','')) AS label,
 CASE WHEN meta::jsonb->>'provider_cost_usd' ~ '^[0-9]{1,18}(\.[0-9]{1,12})?$' THEN (meta::jsonb->>'provider_cost_usd')::numeric END AS estimate
 FROM public.bot_balance_ledger WHERE delta_tokens<0 AND reason !~* '(refund|возврат|topup|payment|yookassa|stars|partner|payout|admin_|balance_merge|merge)'
), models AS (
 SELECT day_msk,estimate,CASE
 WHEN label ~ 'seedance25|seedance 2[._ ]?5' THEN 'Seedance 2.5'
 WHEN label ~ 'seedance' THEN 'Seedance'
 WHEN label ~ 'pixverse' THEN 'PixVerse'
 WHEN label ~ 'grok' THEN 'Grok Video'
 WHEN label ~ 'kling' THEN 'Kling'
 WHEN label ~ 'sora' THEN 'Sora'
 WHEN label ~ 'veo' THEN 'Veo'
 WHEN label ~ 'midjourney|legnext' THEN 'Midjourney'
 WHEN label ~ 'nano_banana_pro_new' THEN 'Nano Banana Pro NEW'
 WHEN label ~ 'nano_banana_pro' THEN 'Nano Banana Pro'
 WHEN label ~ 'nano_banana_2' THEN 'Nano Banana 2'
 WHEN label ~ 'nano_banana' THEN 'Nano Banana'
 WHEN label ~ 'gpt_image|gpt-image' THEN 'GPT Image'
 WHEN label ~ 'seedream' THEN 'Seedream'
 WHEN label ~ 'flux' THEN 'Flux'
 WHEN label ~ 'topaz_video' THEN 'Topaz Video'
 WHEN label ~ 'topaz_image' THEN 'Topaz Image'
 WHEN label ~ 'suno' THEN 'Suno'
 WHEN label ~ 'udio' THEN 'Udio'
 WHEN label ~ 'eleven|tts|voice' THEN 'Voice / TTS'
 WHEN label ~ 'site_builder|website' THEN 'Создание сайтов'
 ELSE 'Unknown' END AS model
 FROM c
)
SELECT day_msk,model,count(*) AS charge_entries,count(estimate) AS priced_entries,sum(estimate) AS estimated_provider_usd FROM models GROUP BY 1,2;
REVOKE ALL ON nabex_analytics.daily_payment_reconciliation,nabex_analytics.daily_token_refunds,nabex_analytics.daily_provider_estimates FROM PUBLIC;
COMMIT;
