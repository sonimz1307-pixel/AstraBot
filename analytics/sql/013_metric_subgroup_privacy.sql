-- Add supporting customer counts for visible financial subgroups.
-- The MCP sanitizer releases each sub-count only when its own cohort has k>=5.
BEGIN;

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
       count(DISTINCT customer_key) FILTER (WHERE NOT is_recorded AND NOT is_estimated)
           AS unknown_amount_distinct_customers,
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
       count(DISTINCT r.customer_key) FILTER
         (WHERE r.rn>1 AND cc.customer_keys=1 AND cc.customer_key_rows=r.key_rows)
           AS duplicate_distinct_customers,
       count(*) FILTER (WHERE r.rn=1 AND r.lo<>r.hi) AS conflicting_amount_keys,
       count(DISTINCT r.customer_key) FILTER
         (WHERE r.rn=1 AND r.lo<>r.hi
           AND cc.customer_keys=1 AND cc.customer_key_rows=r.key_rows)
           AS conflicting_amount_distinct_customers,
       count(*) FILTER (WHERE r.rn=1 AND r.amount_rows = r.key_rows
                          AND r.lo = r.hi AND r.lo IS NOT NULL) AS priced_payment_keys,
       count(*) FILTER (WHERE r.rn=1 AND (r.amount_rows < r.key_rows
                          OR r.lo IS NULL OR r.lo<>r.hi)) AS unresolved_amount_keys,
       count(DISTINCT r.customer_key) FILTER
         (WHERE r.rn=1 AND (r.amount_rows < r.key_rows OR r.lo IS NULL OR r.lo<>r.hi)
           AND cc.customer_keys=1 AND cc.customer_key_rows=r.key_rows)
           AS unresolved_amount_distinct_customers,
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
