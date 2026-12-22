-- Staging-only customer cohort columns for aggregate analytics.
-- Resolve billing IDs through workspace_accounts so linked Telegram/workspace
-- identities count as one customer. Ambiguous mappings return no customer key.
-- No raw identity is exposed by the resulting aggregate views.

BEGIN;

-- Daily positive token credits.
CREATE OR REPLACE VIEW nabex_analytics.daily_payment_ledger AS
WITH owner_candidates AS (
    -- Exact workspace account ID wins, matching billing_db.py. Only when no
    -- exact account exists may a unique Telegram link resolve the owner.
    -- Multiple linked workspace accounts are deliberately ambiguous.
    SELECT l.id,
           CASE
             WHEN exact_account.id IS NOT NULL THEN
               CASE WHEN exact_account.telegram_user_id > 0
                    THEN 'tg:' || exact_account.telegram_user_id::text
                    ELSE 'site:' || exact_account.id::text END
             WHEN linked.account_count = 1 AND linked.telegram_user_id > 0
               THEN 'tg:' || linked.telegram_user_id::text
             WHEN linked.account_count = 1
               THEN 'site:' || linked.account_id::text
             WHEN linked.account_count = 0
               THEN 'billing:' || l.telegram_user_id::text
             ELSE NULL
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN LATERAL (
          SELECT wa.id, wa.telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.id = l.telegram_user_id
      ) exact_account ON true
      LEFT JOIN LATERAL (
          SELECT count(*) AS account_count, min(wa.id) AS account_id,
                 min(wa.telegram_user_id) AS telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.telegram_user_id = l.telegram_user_id
      ) linked ON exact_account.id IS NULL
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
       AND count(customer_key) = count(*)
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
-- workspace_account_id. Missing account references and conflicting identities
-- are excluded from the distinct-customer count; user_id alone is not canonical.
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
                WHEN wa.id IS NOT NULL THEN 'site:' || wa.id::text END
      FROM public.free_usage_events f
      LEFT JOIN public.workspace_accounts wa ON wa.id = f.workspace_account_id
     WHERE f.status = 'completed' AND f.workspace_account_id > 0
), event_owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM identity_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
       AND count(customer_key) = count(*)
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
    -- Exact workspace account ID wins, matching billing_db.py. Only when no
    -- exact account exists may a unique Telegram link resolve the owner.
    -- Multiple linked workspace accounts are deliberately ambiguous.
    SELECT l.id,
           CASE
             WHEN exact_account.id IS NOT NULL THEN
               CASE WHEN exact_account.telegram_user_id > 0
                    THEN 'tg:' || exact_account.telegram_user_id::text
                    ELSE 'site:' || exact_account.id::text END
             WHEN linked.account_count = 1 AND linked.telegram_user_id > 0
               THEN 'tg:' || linked.telegram_user_id::text
             WHEN linked.account_count = 1
               THEN 'site:' || linked.account_id::text
             WHEN linked.account_count = 0
               THEN 'billing:' || l.telegram_user_id::text
             ELSE NULL
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN LATERAL (
          SELECT wa.id, wa.telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.id = l.telegram_user_id
      ) exact_account ON true
      LEFT JOIN LATERAL (
          SELECT count(*) AS account_count, min(wa.id) AS account_id,
                 min(wa.telegram_user_id) AS telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.telegram_user_id = l.telegram_user_id
      ) linked ON exact_account.id IS NULL
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
       AND count(customer_key) = count(*)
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
    -- Exact workspace account ID wins, matching billing_db.py. Only when no
    -- exact account exists may a unique Telegram link resolve the owner.
    -- Multiple linked workspace accounts are deliberately ambiguous.
    SELECT l.id,
           CASE
             WHEN exact_account.id IS NOT NULL THEN
               CASE WHEN exact_account.telegram_user_id > 0
                    THEN 'tg:' || exact_account.telegram_user_id::text
                    ELSE 'site:' || exact_account.id::text END
             WHEN linked.account_count = 1 AND linked.telegram_user_id > 0
               THEN 'tg:' || linked.telegram_user_id::text
             WHEN linked.account_count = 1
               THEN 'site:' || linked.account_id::text
             WHEN linked.account_count = 0
               THEN 'billing:' || l.telegram_user_id::text
             ELSE NULL
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN LATERAL (
          SELECT wa.id, wa.telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.id = l.telegram_user_id
      ) exact_account ON true
      LEFT JOIN LATERAL (
          SELECT count(*) AS account_count, min(wa.id) AS account_id,
                 min(wa.telegram_user_id) AS telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.telegram_user_id = l.telegram_user_id
      ) linked ON exact_account.id IS NULL
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
       AND count(customer_key) = count(*)
), charges AS (
    SELECT l.id, (l.created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
           lower(trim(l.reason) || ' ' || coalesce(nullif(l.meta::jsonb->>'ai',''),
             nullif(l.meta::jsonb->>'model',''),l.meta::jsonb->>'provider','')) AS label,
           CASE WHEN l.meta::jsonb->>'provider_cost_usd' ~ '^[0-9]{1,18}(\.[0-9]{1,12})?$'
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
       count(DISTINCT customer_key) AS distinct_customers,
       count(DISTINCT customer_key) FILTER (WHERE estimate IS NOT NULL)
           AS priced_distinct_customers
  FROM models
 GROUP BY 1, 2;

-- Token refunds are distinct from cash refunds.
CREATE OR REPLACE VIEW nabex_analytics.daily_token_refunds AS
WITH owner_candidates AS (
    -- Exact workspace account ID wins, matching billing_db.py. Only when no
    -- exact account exists may a unique Telegram link resolve the owner.
    -- Multiple linked workspace accounts are deliberately ambiguous.
    SELECT l.id,
           CASE
             WHEN exact_account.id IS NOT NULL THEN
               CASE WHEN exact_account.telegram_user_id > 0
                    THEN 'tg:' || exact_account.telegram_user_id::text
                    ELSE 'site:' || exact_account.id::text END
             WHEN linked.account_count = 1 AND linked.telegram_user_id > 0
               THEN 'tg:' || linked.telegram_user_id::text
             WHEN linked.account_count = 1
               THEN 'site:' || linked.account_id::text
             WHEN linked.account_count = 0
               THEN 'billing:' || l.telegram_user_id::text
             ELSE NULL
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN LATERAL (
          SELECT wa.id, wa.telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.id = l.telegram_user_id
      ) exact_account ON true
      LEFT JOIN LATERAL (
          SELECT count(*) AS account_count, min(wa.id) AS account_id,
                 min(wa.telegram_user_id) AS telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.telegram_user_id = l.telegram_user_id
      ) linked ON exact_account.id IS NULL
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
       AND count(customer_key) = count(*)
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

-- A monetary refund contributes a customer only when the original confirmed
-- payment agrees with its shop and original amount.
CREATE OR REPLACE VIEW nabex_analytics.daily_cash_refunds AS
WITH payment_owner_candidates AS (
    SELECT p.payment_id, p.amount_rub,
           p.metadata->>'yookassa_account' AS shop_account,
           p.metadata->>'yookassa_shop_id' AS shop_id,
           CASE
             WHEN exact_account.id IS NOT NULL THEN
               CASE WHEN exact_account.telegram_user_id > 0
                    THEN 'tg:' || exact_account.telegram_user_id::text
                    ELSE 'site:' || exact_account.id::text END
             WHEN linked.account_count = 1 AND linked.telegram_user_id > 0
               THEN 'tg:' || linked.telegram_user_id::text
             WHEN linked.account_count = 1
               THEN 'site:' || linked.account_id::text
             WHEN linked.account_count = 0
               THEN 'billing:' || p.user_id::text
             ELSE NULL
           END AS customer_key
      FROM public.yookassa_payment_intents p
      LEFT JOIN LATERAL (
          SELECT wa.id, wa.telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.id = p.user_id
      ) exact_account ON true
      LEFT JOIN LATERAL (
          SELECT count(*) AS account_count, min(wa.id) AS account_id,
                 min(wa.telegram_user_id) AS telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.telegram_user_id = p.user_id
      ) linked ON exact_account.id IS NULL
     WHERE p.user_id > 0 AND p.state = 'applied' AND p.provider_status = 'succeeded'
), payment_owners AS (
    SELECT payment_id, amount_rub, shop_account, shop_id, min(customer_key) AS customer_key
      FROM payment_owner_candidates
     GROUP BY payment_id, amount_rub, shop_account, shop_id
    HAVING count(DISTINCT customer_key) = 1
       AND count(customer_key) = count(*)
)
SELECT (coalesce(r.provider_created_at, r.first_seen_at) AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
       r.shop_account, count(*) AS succeeded_refund_count,
       sum(r.amount) AS cash_refunds_rub,
       count(DISTINCT o.customer_key) AS distinct_customers
  FROM public.yookassa_refunds r
  LEFT JOIN payment_owners o
    ON o.payment_id = r.payment_id
   AND o.shop_account = r.shop_account
   AND o.shop_id = r.shop_id
   AND o.amount_rub = r.payment_amount
 WHERE r.status = 'succeeded' AND r.currency = 'RUB'
 GROUP BY 1, 2;

-- Provider evidence is linked to a ledger debit by immutable charge reference
-- and reason. Unmatched/ambiguous evidence remains in aggregate task volume but
-- contributes no distinct-customer count, so the remote MCP cohort gate fails closed.
CREATE OR REPLACE VIEW nabex_analytics.daily_provider_evidence AS
WITH latest_status AS (
    SELECT DISTINCT ON (provider, provider_task_id)
           provider, provider_task_id, status
      FROM nabex_analytics.provider_generation_status_events
     ORDER BY provider, provider_task_id, observed_at DESC, status_event_id DESC
), owner_candidates AS (
    SELECT l.id,
           CASE
             WHEN exact_account.id IS NOT NULL THEN
               CASE WHEN exact_account.telegram_user_id > 0
                    THEN 'tg:' || exact_account.telegram_user_id::text
                    ELSE 'site:' || exact_account.id::text END
             WHEN linked.account_count = 1 AND linked.telegram_user_id > 0
               THEN 'tg:' || linked.telegram_user_id::text
             WHEN linked.account_count = 1
               THEN 'site:' || linked.account_id::text
             WHEN linked.account_count = 0
               THEN 'billing:' || l.telegram_user_id::text
             ELSE NULL
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN LATERAL (
          SELECT wa.id, wa.telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.id = l.telegram_user_id
      ) exact_account ON true
      LEFT JOIN LATERAL (
          SELECT count(*) AS account_count, min(wa.id) AS account_id,
                 min(wa.telegram_user_id) AS telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.telegram_user_id = l.telegram_user_id
      ) linked ON exact_account.id IS NULL
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
       AND count(customer_key) = count(*)
), evidence_owners AS (
    SELECT e.evidence_id, min(o.customer_key) AS customer_key,
           count(l.id) AS matching_ledger_rows,
           count(o.customer_key) AS owned_ledger_rows,
           count(DISTINCT o.customer_key) AS customer_keys
      FROM nabex_analytics.provider_generation_evidence e
      LEFT JOIN public.bot_balance_ledger l
        ON l.reason = e.charge_reason
       AND (l.ref_id::text = e.charge_ref OR l.meta->>'ref_tag' = e.charge_ref)
      LEFT JOIN owners o ON o.id = l.id AND l.delta_tokens < 0
     GROUP BY e.evidence_id
), evidence AS (
    SELECT e.evidence_id, e.source_recorded_at, e.provider, e.model,
           coalesce(s.status, 'unknown') AS latest_status,
           eo.customer_key, eo.matching_ledger_rows,
           eo.owned_ledger_rows, eo.customer_keys
      FROM nabex_analytics.provider_generation_evidence e
      LEFT JOIN latest_status s
        ON s.provider = e.provider AND s.provider_task_id = e.provider_task_id
      LEFT JOIN evidence_owners eo ON eo.evidence_id = e.evidence_id
), resolved_evidence AS (
    SELECT source_recorded_at, provider, model, latest_status,
           CASE WHEN matching_ledger_rows = 1
                     AND owned_ledger_rows = 1
                     AND customer_keys = 1
                THEN customer_key END AS customer_key
      FROM evidence
)
SELECT (source_recorded_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
       provider, model, latest_status AS status,
       count(*) AS task_count,
       count(DISTINCT customer_key) AS distinct_customers
  FROM resolved_evidence
 GROUP BY 1, 2, 3, 4;


-- Revenue: a payment key contributes a customer only when every source row
-- resolves to one unambiguous canonical billing customer.
CREATE OR REPLACE VIEW nabex_analytics.daily_revenue AS
WITH owner_candidates AS (
    -- Exact workspace account ID wins, matching billing_db.py. Only when no
    -- exact account exists may a unique Telegram link resolve the owner.
    -- Multiple linked workspace accounts are deliberately ambiguous.
    SELECT l.id,
           CASE
             WHEN exact_account.id IS NOT NULL THEN
               CASE WHEN exact_account.telegram_user_id > 0
                    THEN 'tg:' || exact_account.telegram_user_id::text
                    ELSE 'site:' || exact_account.id::text END
             WHEN linked.account_count = 1 AND linked.telegram_user_id > 0
               THEN 'tg:' || linked.telegram_user_id::text
             WHEN linked.account_count = 1
               THEN 'site:' || linked.account_id::text
             WHEN linked.account_count = 0
               THEN 'billing:' || l.telegram_user_id::text
             ELSE NULL
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN LATERAL (
          SELECT wa.id, wa.telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.id = l.telegram_user_id
      ) exact_account ON true
      LEFT JOIN LATERAL (
          SELECT count(*) AS account_count, min(wa.id) AS account_id,
                 min(wa.telegram_user_id) AS telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.telegram_user_id = l.telegram_user_id
      ) linked ON exact_account.id IS NULL
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
       AND count(customer_key) = count(*)
), rows AS (
    SELECT l.id, (l.created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
           l.reason, l.delta_tokens, l.meta::jsonb AS m, o.customer_key,
           CASE
             WHEN NULLIF(trim(l.meta::jsonb->>'payment_id'), '') IS NOT NULL
               THEN 'payment_id:' || trim(l.meta::jsonb->>'payment_id')
             WHEN NULLIF(trim(l.meta::jsonb->>'ref_tag'), '') IS NOT NULL
               THEN 'ref_tag:' || trim(l.meta::jsonb->>'ref_tag')
             WHEN NULLIF(trim(l.ref_id::text), '') IS NOT NULL
               THEN 'ref_id:' || trim(l.ref_id::text)
             ELSE 'ledger:' || l.id::text
           END AS payment_key
      FROM public.bot_balance_ledger l
      LEFT JOIN owners o ON o.id = l.id
     WHERE l.delta_tokens > 0
       AND l.reason IN ('yookassa_topup','yookassa_subscription')
), amounts AS (
    SELECT *, (SELECT val::numeric
                 FROM unnest(ARRAY[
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
), deduplicated AS (
    SELECT payment_key, min(day_msk) AS day_msk, min(reason) AS reason,
           count(*) AS source_ledger_entries,
           count(DISTINCT actual) AS distinct_recorded_amounts,
           count(actual) AS recorded_amount_rows, min(actual) AS recorded_amount,
           count(DISTINCT fallback) AS distinct_estimates,
           count(fallback) AS estimated_amount_rows, min(fallback) AS estimated_amount,
           count(DISTINCT customer_key) AS distinct_customer_keys,
           count(customer_key) AS customer_key_rows,
           min(customer_key) AS customer_key
      FROM priced
     GROUP BY payment_key
), classified AS (
    SELECT day_msk, reason, recorded_amount, estimated_amount,
           recorded_amount_rows = source_ledger_entries
               AND distinct_recorded_amounts = 1 AS is_recorded,
           recorded_amount_rows = 0 AND estimated_amount_rows = source_ledger_entries
               AND distinct_estimates = 1 AS is_estimated,
           CASE WHEN distinct_customer_keys = 1 AND customer_key_rows = source_ledger_entries
                THEN customer_key END AS customer_key
      FROM deduplicated
)
SELECT day_msk, reason, count(*) AS ledger_entries,
       count(*) FILTER (WHERE is_recorded) AS recorded_amount_entries,
       count(*) FILTER (WHERE is_estimated) AS estimated_amount_entries,
       sum(recorded_amount) FILTER (WHERE is_recorded) AS recorded_rub,
       sum(estimated_amount) FILTER (WHERE is_estimated) AS estimated_rub,
       count(*) FILTER (WHERE NOT is_recorded AND NOT is_estimated) AS unknown_amount_entries,
       count(DISTINCT customer_key) AS distinct_customers,
       count(DISTINCT customer_key) FILTER (WHERE is_recorded) AS recorded_distinct_customers,
       count(DISTINCT customer_key) FILTER (WHERE is_estimated) AS estimated_distinct_customers
  FROM classified
 GROUP BY 1, 2;

-- Payment reconciliation: every row for a payment key must resolve to the
-- same customer before that key contributes to the distinct-customer cohort.
CREATE OR REPLACE VIEW nabex_analytics.daily_payment_reconciliation AS
WITH owner_candidates AS (
    -- Exact workspace account ID wins, matching billing_db.py. Only when no
    -- exact account exists may a unique Telegram link resolve the owner.
    -- Multiple linked workspace accounts are deliberately ambiguous.
    SELECT l.id,
           CASE
             WHEN exact_account.id IS NOT NULL THEN
               CASE WHEN exact_account.telegram_user_id > 0
                    THEN 'tg:' || exact_account.telegram_user_id::text
                    ELSE 'site:' || exact_account.id::text END
             WHEN linked.account_count = 1 AND linked.telegram_user_id > 0
               THEN 'tg:' || linked.telegram_user_id::text
             WHEN linked.account_count = 1
               THEN 'site:' || linked.account_id::text
             WHEN linked.account_count = 0
               THEN 'billing:' || l.telegram_user_id::text
             ELSE NULL
           END AS customer_key
      FROM public.bot_balance_ledger l
      LEFT JOIN LATERAL (
          SELECT wa.id, wa.telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.id = l.telegram_user_id
      ) exact_account ON true
      LEFT JOIN LATERAL (
          SELECT count(*) AS account_count, min(wa.id) AS account_id,
                 min(wa.telegram_user_id) AS telegram_user_id
            FROM public.workspace_accounts wa
           WHERE wa.telegram_user_id = l.telegram_user_id
      ) linked ON exact_account.id IS NULL
     WHERE l.telegram_user_id > 0
), owners AS (
    SELECT id, min(customer_key) AS customer_key
      FROM owner_candidates
     GROUP BY id
    HAVING count(DISTINCT customer_key) = 1
       AND count(customer_key) = count(*)
), p AS (
    SELECT l.id, l.created_at, o.customer_key,
           CASE
             WHEN NULLIF(trim(l.meta::jsonb->>'payment_id'), '') IS NOT NULL
               THEN 'payment_id:' || trim(l.meta::jsonb->>'payment_id')
             WHEN NULLIF(trim(l.meta::jsonb->>'ref_tag'), '') IS NOT NULL
               THEN 'ref_tag:' || trim(l.meta::jsonb->>'ref_tag')
             WHEN NULLIF(trim(l.ref_id::text), '') IS NOT NULL
               THEN 'ref_id:' || trim(l.ref_id::text)
             ELSE 'ledger:' || l.id::text
           END AS payment_key,
           (SELECT val::numeric
              FROM unnest(ARRAY[
                l.meta::jsonb->>'amount_rub',l.meta::jsonb->>'rub',l.meta::jsonb->>'amount',
                l.meta::jsonb->'metadata'->>'amount_rub',
                l.meta::jsonb->'metadata'->>'rub',
                l.meta::jsonb->'metadata'->>'amount'
              ]) WITH ORDINALITY AS a(val,n)
             WHERE CASE WHEN val ~ '^[0-9]{1,18}(\.[0-9]{1,8})?$' THEN val::numeric > 0 ELSE false END
             ORDER BY n LIMIT 1) AS amount
      FROM public.bot_balance_ledger l
      LEFT JOIN owners o ON o.id = l.id
     WHERE l.delta_tokens > 0
       AND l.reason IN ('yookassa_topup','yookassa_subscription')
), ranked AS (
    SELECT *, row_number() OVER (PARTITION BY payment_key ORDER BY created_at,id) AS rn,
           count(*) OVER (PARTITION BY payment_key) AS key_rows,
           count(amount) OVER (PARTITION BY payment_key) AS amount_rows,
           min(amount) OVER (PARTITION BY payment_key) AS lo,
           max(amount) OVER (PARTITION BY payment_key) AS hi
      FROM p
), customer_counts AS (
    SELECT payment_key, count(DISTINCT customer_key) AS customer_keys,
           count(customer_key) AS customer_key_rows
      FROM p GROUP BY payment_key
)
SELECT (r.created_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
       count(*) FILTER (WHERE r.rn=1) AS unique_payment_keys,
       count(*) FILTER (WHERE r.rn>1) AS duplicate_rows,
       count(*) FILTER (WHERE r.rn=1 AND r.lo<>r.hi) AS conflicting_amount_keys,
       count(*) FILTER (WHERE r.rn=1 AND r.amount_rows = r.key_rows
                          AND r.lo = r.hi AND r.lo IS NOT NULL) AS priced_payment_keys,
       count(*) FILTER (WHERE r.rn=1 AND (r.amount_rows < r.key_rows
                          OR r.lo IS NULL OR r.lo<>r.hi)) AS unresolved_amount_keys,
       sum(r.lo) FILTER (WHERE r.rn=1 AND r.amount_rows = r.key_rows
                           AND r.lo=r.hi) AS deduplicated_recorded_rub,
       count(DISTINCT r.customer_key) FILTER
         (WHERE r.rn=1 AND cc.customer_keys=1
                        AND cc.customer_key_rows=r.key_rows) AS distinct_customers,
       count(DISTINCT r.customer_key) FILTER
         (WHERE r.rn=1 AND cc.customer_keys=1 AND cc.customer_key_rows=r.key_rows
                       AND r.amount_rows=r.key_rows AND r.lo=r.hi) AS priced_distinct_customers
  FROM ranked r
  JOIN customer_counts cc USING (payment_key)
 GROUP BY 1;

COMMIT;
