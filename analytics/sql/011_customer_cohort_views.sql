-- Staging-only customer cohort columns for aggregate analytics.
-- Resolve billing IDs through workspace_accounts so linked Telegram/workspace
-- identities count as one customer. Ambiguous mappings return no customer key.
-- No raw identity is exposed by the resulting aggregate views.

BEGIN;

-- Daily positive token credits.
CREATE OR REPLACE VIEW nabex_analytics.daily_payment_ledger AS
WITH owner_candidates AS (
    SELECT l.id,
           CASE
             WHEN wa.id = l.telegram_user_id THEN
               CASE WHEN wa.telegram_user_id > 0
                    THEN 'tg:' || wa.telegram_user_id::text
                    ELSE 'site:' || wa.id::text END
             WHEN wa.telegram_user_id = l.telegram_user_id
               THEN 'tg:' || wa.telegram_user_id::text
             ELSE 'billing:' || l.telegram_user_id::text
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN public.workspace_accounts wa
        ON wa.id = l.telegram_user_id OR wa.telegram_user_id = l.telegram_user_id
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
)
SELECT (l.created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
       l.reason,
       count(*) AS ledger_entries,
       sum(l.delta_tokens) AS tokens_credited,
       count(DISTINCT o.customer_key) AS distinct_customers
  FROM public.bot_balance_ledger l
  LEFT JOIN owners o ON o.id = l.id
 WHERE l.delta_tokens > 0
   AND l.reason IN ('yookassa_topup','yookassa_subscription')
 GROUP BY 1, 2;

-- Free-usage events can identify a customer through Telegram ID or an explicit
-- workspace_account_id. Conflicting identity fields are excluded from the
-- distinct-customer count; user_id alone is deliberately not assumed canonical.
CREATE OR REPLACE VIEW nabex_analytics.daily_free_usage AS
WITH identity_candidates AS (
    SELECT f.id,
           'tg:' || f.telegram_user_id::text AS customer_key
      FROM public.free_usage_events f
     WHERE f.status = 'completed' AND f.telegram_user_id > 0
    UNION ALL
    SELECT f.id,
           CASE WHEN wa.telegram_user_id > 0
                THEN 'tg:' || wa.telegram_user_id::text
                ELSE 'site:' || f.workspace_account_id::text END
      FROM public.free_usage_events f
      LEFT JOIN public.workspace_accounts wa ON wa.id = f.workspace_account_id
     WHERE f.status = 'completed' AND f.workspace_account_id > 0
), event_owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM identity_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
)
SELECT (f.created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
       count(*) AS completed_free_events,
       count(DISTINCT o.customer_key) AS distinct_customers
  FROM public.free_usage_events f
  LEFT JOIN event_owners o ON o.id = f.id
 WHERE f.status = 'completed'
 GROUP BY 1;

-- Paid generations.
CREATE OR REPLACE VIEW nabex_analytics.daily_paid_generations AS
WITH owner_candidates AS (
    SELECT l.id,
           CASE
             WHEN wa.id = l.telegram_user_id THEN
               CASE WHEN wa.telegram_user_id > 0
                    THEN 'tg:' || wa.telegram_user_id::text
                    ELSE 'site:' || wa.id::text END
             WHEN wa.telegram_user_id = l.telegram_user_id
               THEN 'tg:' || wa.telegram_user_id::text
             ELSE 'billing:' || l.telegram_user_id::text
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN public.workspace_accounts wa
        ON wa.id = l.telegram_user_id OR wa.telegram_user_id = l.telegram_user_id
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
), charges AS (
    SELECT l.id,
           (l.created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
           -l.delta_tokens AS tokens,
           lower(trim(l.reason) || ' ' || coalesce(nullif(l.meta::jsonb->>'ai',''),
             nullif(l.meta::jsonb->>'model',''),l.meta::jsonb->>'provider','')) AS label,
           o.customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN owners o ON o.id = l.id
     WHERE l.delta_tokens < 0 AND trim(l.reason) <> ''
       AND l.reason !~* '(refund|возврат|topup|payment|yookassa|stars|partner|payout|admin_|balance_merge|merge)'
), models AS (
    SELECT *, CASE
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
      FROM charges
)
SELECT day_msk, model, count(*) AS charge_events, sum(tokens) AS tokens_charged,
       count(DISTINCT customer_key) AS distinct_customers
  FROM models
 GROUP BY 1, 2;

-- Provider-cost estimates remain estimates; only customer cohort metadata is added.
CREATE OR REPLACE VIEW nabex_analytics.daily_provider_estimates AS
WITH owner_candidates AS (
    SELECT l.id,
           CASE
             WHEN wa.id = l.telegram_user_id THEN
               CASE WHEN wa.telegram_user_id > 0
                    THEN 'tg:' || wa.telegram_user_id::text
                    ELSE 'site:' || wa.id::text END
             WHEN wa.telegram_user_id = l.telegram_user_id
               THEN 'tg:' || wa.telegram_user_id::text
             ELSE 'billing:' || l.telegram_user_id::text
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN public.workspace_accounts wa
        ON wa.id = l.telegram_user_id OR wa.telegram_user_id = l.telegram_user_id
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
), charges AS (
    SELECT l.id, (l.created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
           lower(trim(l.reason) || ' ' || coalesce(nullif(l.meta::jsonb->>'ai',''),
             nullif(l.meta::jsonb->>'model',''),l.meta::jsonb->>'provider','')) AS label,
           CASE WHEN l.meta::jsonb->>'provider_cost_usd' ~ '^[0-9]{1,18}(\\.[0-9]{1,12})?$'
                THEN (l.meta::jsonb->>'provider_cost_usd')::numeric END AS estimate,
           o.customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN owners o ON o.id = l.id
     WHERE l.delta_tokens < 0
       AND l.reason !~* '(refund|возврат|topup|payment|yookassa|stars|partner|payout|admin_|balance_merge|merge)'
), models AS (
    SELECT day_msk, estimate, customer_key, CASE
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
      FROM charges
)
SELECT day_msk, model, count(*) AS charge_entries,
       count(estimate) AS priced_entries, sum(estimate) AS estimated_provider_usd,
       count(DISTINCT customer_key) AS distinct_customers
  FROM models
 GROUP BY 1, 2;

-- Token refunds are distinct from cash refunds.
CREATE OR REPLACE VIEW nabex_analytics.daily_token_refunds AS
WITH owner_candidates AS (
    SELECT l.id,
           CASE
             WHEN wa.id = l.telegram_user_id THEN
               CASE WHEN wa.telegram_user_id > 0
                    THEN 'tg:' || wa.telegram_user_id::text
                    ELSE 'site:' || wa.id::text END
             WHEN wa.telegram_user_id = l.telegram_user_id
               THEN 'tg:' || wa.telegram_user_id::text
             ELSE 'billing:' || l.telegram_user_id::text
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN public.workspace_accounts wa
        ON wa.id = l.telegram_user_id OR wa.telegram_user_id = l.telegram_user_id
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
)
SELECT (l.created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
       count(*) AS refund_entries, sum(l.delta_tokens) AS refunded_tokens,
       count(DISTINCT o.customer_key) AS distinct_customers
  FROM public.bot_balance_ledger l
  LEFT JOIN owners o ON o.id = l.id
 WHERE l.delta_tokens > 0
   AND l.reason ~* '(refund|возврат)'
   AND l.reason !~* '(yookassa|payment|topup|stars)'
 GROUP BY 1;

-- Monetary refunds are attributed through the original payment's billing owner.
CREATE OR REPLACE VIEW nabex_analytics.daily_cash_refunds AS
WITH payment_owner_candidates AS (
    SELECT p.payment_id,
           CASE
             WHEN wa.id = p.user_id THEN
               CASE WHEN wa.telegram_user_id > 0
                    THEN 'tg:' || wa.telegram_user_id::text
                    ELSE 'site:' || wa.id::text END
             WHEN wa.telegram_user_id = p.user_id
               THEN 'tg:' || wa.telegram_user_id::text
             ELSE 'billing:' || p.user_id::text
           END AS customer_key
      FROM public.yookassa_payment_intents p
      LEFT JOIN public.workspace_accounts wa
        ON wa.id = p.user_id OR wa.telegram_user_id = p.user_id
     WHERE p.user_id > 0
), payment_owners AS (
    SELECT payment_id, min(customer_key) AS customer_key
      FROM payment_owner_candidates
     GROUP BY payment_id
    HAVING count(DISTINCT customer_key) = 1
)
SELECT (coalesce(r.provider_created_at, r.first_seen_at) AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
       r.shop_account, count(*) AS succeeded_refund_count,
       sum(r.amount) AS cash_refunds_rub,
       count(DISTINCT o.customer_key) AS distinct_customers
  FROM public.yookassa_refunds r
  LEFT JOIN payment_owners o ON o.payment_id = r.payment_id
 WHERE r.status = 'succeeded' AND r.currency = 'RUB'
 GROUP BY 1, 2;

-- Provider evidence is linked to exactly one ledger debit by immutable charge
-- reference and reason. Unmatched/ambiguous evidence is excluded from grouped
-- task counts; identifiers remain hidden from the aggregate view.
CREATE OR REPLACE VIEW nabex_analytics.daily_provider_evidence AS
WITH latest_status AS (
    SELECT DISTINCT ON (provider, provider_task_id)
           provider, provider_task_id, status
      FROM nabex_analytics.provider_generation_status_events
     ORDER BY provider, provider_task_id, observed_at DESC, status_event_id DESC
), owner_candidates AS (
    SELECT l.id,
           CASE
             WHEN wa.id = l.telegram_user_id THEN
               CASE WHEN wa.telegram_user_id > 0
                    THEN 'tg:' || wa.telegram_user_id::text
                    ELSE 'site:' || wa.id::text END
             WHEN wa.telegram_user_id = l.telegram_user_id
               THEN 'tg:' || wa.telegram_user_id::text
             ELSE 'billing:' || l.telegram_user_id::text
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN public.workspace_accounts wa
        ON wa.id = l.telegram_user_id OR wa.telegram_user_id = l.telegram_user_id
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
), evidence_owners AS (
    SELECT e.evidence_id, min(o.customer_key) AS customer_key,
           count(l.id) AS matching_ledger_rows,
           count(o.customer_key) AS owned_ledger_rows,
           count(DISTINCT o.customer_key) AS customer_keys
      FROM nabex_analytics.provider_generation_evidence e
      LEFT JOIN public.bot_balance_ledger l
        ON l.reason = e.charge_reason
       AND (l.ref_id::text = e.charge_ref OR l.meta->>'ref_tag' = e.charge_ref)
      LEFT JOIN owners o ON o.id = l.id
     GROUP BY e.evidence_id
), evidence AS (
    SELECT e.source_recorded_at, e.provider, e.model,
           coalesce(s.status, 'unknown') AS latest_status,
           eo.customer_key
      FROM nabex_analytics.provider_generation_evidence e
      LEFT JOIN latest_status s
        ON s.provider = e.provider AND s.provider_task_id = e.provider_task_id
      JOIN evidence_owners eo ON eo.evidence_id = e.evidence_id
     WHERE eo.matching_ledger_rows = 1
       AND eo.owned_ledger_rows = 1
       AND eo.customer_keys = 1
)
SELECT (source_recorded_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
       provider, model, latest_status AS status,
       count(*) AS task_count,
       count(DISTINCT customer_key) AS distinct_customers
  FROM evidence
 GROUP BY 1, 2, 3, 4;

COMMIT;
