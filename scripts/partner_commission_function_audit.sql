-- Read-only audit of the deployed partner commission RPCs.
-- This query never changes functions, commission rows, balances, payouts or tokens.
BEGIN READ ONLY;

WITH target_functions AS (
    SELECT p.oid, n.nspname AS schema_name, p.proname AS function_name,
           pg_get_function_identity_arguments(p.oid) AS arguments,
           pg_get_functiondef(p.oid) AS definition
    FROM pg_catalog.pg_proc p
    JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = 'public'
      AND p.proname IN (
          'partner_apply_topup_commission',
          'partner_apply_topup_commission_guarded'
      )
),
base AS (
    SELECT tf.*,
           m.percent_assignment
    FROM target_functions tf
    LEFT JOIN LATERAL regexp_matches(
        tf.definition,
        'v_percent[[:space:]]*:=[[:space:]]*([^;]+);',
        'gi'
    ) AS m(percent_assignment) ON true
),
base_summary AS (
    SELECT schema_name, function_name, arguments, definition,
           count(percent_assignment) AS percent_assignment_count,
           coalesce(
               array_agg(btrim(percent_assignment[1]))
                   FILTER (WHERE percent_assignment IS NOT NULL),
               ARRAY[]::text[]
           ) AS percent_assignments
    FROM base
    GROUP BY schema_name, function_name, arguments, definition
),
constraint_check AS (
    SELECT EXISTS (
        SELECT 1
        FROM pg_catalog.pg_constraint c
        WHERE c.conrelid = to_regclass('public.partner_commissions')
          AND c.conname = 'partner_commissions_source_payment_id_key'
          AND c.contype = 'u'
    ) AS source_payment_unique
)
SELECT
    s.schema_name,
    s.function_name,
    s.arguments,
    -- Return the exact deployed function body so the caller can verify every
    -- side effect before designing a commission-only replacement.
    s.definition AS function_definition,
    CASE
      WHEN s.function_name = 'partner_apply_topup_commission'
      THEN s.percent_assignment_count
      ELSE NULL
    END AS percent_assignment_count,
    CASE
      WHEN s.function_name = 'partner_apply_topup_commission'
      THEN s.percent_assignments
      ELSE ARRAY[]::text[]
    END AS percent_assignments,
    CASE
      WHEN s.function_name = 'partner_apply_topup_commission'
      THEN s.percent_assignment_count > 0
           AND NOT EXISTS (
               SELECT 1 FROM unnest(s.percent_assignments) AS x(value)
               WHERE btrim(x.value) NOT IN ('10', '10.0', '10.00')
           )
      ELSE NULL
    END AS all_explicit_percent_assignments_are_10,
    CASE
      WHEN s.function_name = 'partner_apply_topup_commission_guarded'
      THEN s.definition ILIKE '%unique_violation%'
       AND s.definition ILIKE '%partner_commissions_source_payment_id_key%'
       AND s.definition ILIKE '%SELECT id, partner_user_id, commission_amount_rub%'
      ELSE NULL
    END AS guarded_duplicate_replay_check,
    c.source_payment_unique
FROM base_summary s
CROSS JOIN constraint_check c
ORDER BY s.function_name;

ROLLBACK;
