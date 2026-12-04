-- Staging only; requires 001. Aggregate views expose no customer identifiers.
BEGIN;
CREATE VIEW nabex_analytics.daily_revenue AS
WITH rows AS (
 SELECT (created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
 reason, delta_tokens, meta::jsonb AS m
 FROM public.bot_balance_ledger
 WHERE delta_tokens > 0 AND reason IN ('yookassa_topup','yookassa_subscription')
), amounts AS (
 SELECT *, (SELECT val::numeric FROM unnest(ARRAY[
 m->>'amount_rub',m->>'rub',m->>'amount',
 m->'metadata'->>'amount_rub',m->'metadata'->>'rub',m->'metadata'->>'amount'
 ]) WITH ORDINALITY AS a(val,n)
 WHERE CASE WHEN val ~ '^[0-9]{1,18}(\.[0-9]{1,8})?$' THEN val::numeric > 0 ELSE false END
 ORDER BY n LIMIT 1) AS actual
 FROM rows
), priced AS (
 SELECT *, CASE COALESCE(NULLIF(m->>'tokens','0'),delta_tokens::text)
 WHEN '5' THEN 60 WHEN '20' THEN 200 WHEN '60' THEN 550
 WHEN '100' THEN 890 WHEN '200' THEN 1700 END AS fallback
 FROM amounts
)
SELECT day_msk, reason, count(*) AS ledger_entries,
 sum(actual) AS recorded_rub,
 sum(fallback) FILTER (WHERE actual IS NULL) AS estimated_rub,
 count(*) FILTER (WHERE actual IS NULL AND fallback IS NULL) AS unknown_amount_entries
FROM priced GROUP BY 1,2;

CREATE VIEW nabex_analytics.daily_paid_generations AS
WITH charges AS (
 SELECT (created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
 -delta_tokens AS tokens,
 lower(trim(reason) || ' ' || coalesce(nullif(meta::jsonb->>'ai',''),nullif(meta::jsonb->>'model',''),meta::jsonb->>'provider','')) AS label
 FROM public.bot_balance_ledger
 WHERE delta_tokens < 0 AND trim(reason) <> ''
 AND reason !~* '(refund|возврат|topup|payment|yookassa|stars|partner|payout|admin_|balance_merge|merge)'
), models AS (
 SELECT *, CASE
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
 FROM charges
)
SELECT day_msk, model, count(*) AS charge_events, sum(tokens) AS tokens_charged
FROM models GROUP BY 1,2;
REVOKE ALL ON nabex_analytics.daily_revenue, nabex_analytics.daily_paid_generations FROM PUBLIC;
-- Explicit grants to audited reader role required after staging validation.
COMMIT;
