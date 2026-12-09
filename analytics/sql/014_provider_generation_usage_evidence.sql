-- Append-only provider-reported usage units tied to a verified provider task.
-- Staging only. No Supabase migration or deployment is performed by this change.
BEGIN;

CREATE TABLE IF NOT EXISTS nabex_analytics.provider_generation_usage_evidence (
    usage_evidence_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider text NOT NULL CHECK (provider = lower(trim(provider)) AND provider <> ''),
    model text NOT NULL CHECK (trim(model) <> ''),
    provider_task_id text NOT NULL CHECK (trim(provider_task_id) <> ''),
    usage_quantity numeric(18,6) NOT NULL CHECK (
        usage_quantity >= 0 AND usage_quantity::text NOT IN ('NaN', 'Infinity', '-Infinity')
    ),
    usage_unit text NOT NULL CHECK (usage_unit = lower(trim(usage_unit)) AND usage_unit <> ''),
    resolution text CHECK (resolution IS NULL OR trim(resolution) <> ''),
    observed_at timestamptz NOT NULL,
    source text NOT NULL CHECK (trim(source) <> ''),
    ingested_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (provider, provider_task_id)
        REFERENCES nabex_analytics.provider_generation_evidence(provider, provider_task_id),
    UNIQUE (provider, provider_task_id, source)
);

CREATE INDEX IF NOT EXISTS provider_generation_usage_observed_idx
    ON nabex_analytics.provider_generation_usage_evidence (observed_at);

DROP TRIGGER IF EXISTS provider_generation_usage_immutable
    ON nabex_analytics.provider_generation_usage_evidence;
CREATE TRIGGER provider_generation_usage_immutable
BEFORE UPDATE OR DELETE ON nabex_analytics.provider_generation_usage_evidence
FOR EACH ROW EXECUTE FUNCTION nabex_analytics.reject_evidence_mutation();

CREATE OR REPLACE FUNCTION nabex_analytics.persist_provider_generation_usage_evidence(
    p_provider text,
    p_model text,
    p_provider_task_id text,
    p_usage_quantity numeric,
    p_usage_unit text,
    p_resolution text,
    p_observed_at timestamptz,
    p_source text
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, nabex_analytics
AS $$
DECLARE
    v_parent_model text;
    v_inserted boolean := false;
    v_existing record;
BEGIN
    IF p_provider IS NULL OR p_provider <> lower(trim(p_provider)) OR p_provider = ''
       OR p_model IS NULL OR trim(p_model) = ''
       OR p_provider_task_id IS NULL OR trim(p_provider_task_id) = ''
       OR p_usage_quantity IS NULL OR p_usage_quantity < 0
       OR p_usage_quantity::text IN ('NaN', 'Infinity', '-Infinity')
       OR p_usage_unit IS NULL OR p_usage_unit <> lower(trim(p_usage_unit)) OR p_usage_unit = ''
       OR (p_resolution IS NOT NULL AND trim(p_resolution) = '')
       OR p_observed_at IS NULL
       OR p_source IS NULL OR trim(p_source) = '' THEN
        RAISE EXCEPTION 'Invalid provider generation usage evidence input';
    END IF;

    SELECT model INTO v_parent_model
      FROM nabex_analytics.provider_generation_evidence
     WHERE provider = p_provider AND provider_task_id = p_provider_task_id;
    IF NOT FOUND OR v_parent_model IS DISTINCT FROM p_model THEN
        RAISE EXCEPTION 'Provider usage evidence has no matching verified task/model';
    END IF;

    INSERT INTO nabex_analytics.provider_generation_usage_evidence
        (provider, model, provider_task_id, usage_quantity, usage_unit,
         resolution, observed_at, source)
    VALUES
        (p_provider, p_model, p_provider_task_id, p_usage_quantity, p_usage_unit,
         p_resolution, p_observed_at, p_source)
    ON CONFLICT (provider, provider_task_id, source) DO NOTHING
    RETURNING true INTO v_inserted;

    IF NOT coalesce(v_inserted, false) THEN
        SELECT model, usage_quantity, usage_unit, resolution, observed_at
          INTO v_existing
          FROM nabex_analytics.provider_generation_usage_evidence
         WHERE provider = p_provider
           AND provider_task_id = p_provider_task_id
           AND source = p_source;
        IF (v_existing.model, v_existing.usage_quantity, v_existing.usage_unit,
            v_existing.resolution, v_existing.observed_at)
           IS DISTINCT FROM
           (p_model, p_usage_quantity, p_usage_unit, p_resolution, p_observed_at) THEN
            RAISE EXCEPTION 'Provider usage evidence conflicts with stored task usage';
        END IF;
    END IF;

    RETURN coalesce(v_inserted, false);
END;
$$;

CREATE OR REPLACE VIEW nabex_analytics.daily_provider_usage AS
WITH owner_candidates AS (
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
), usage_owners AS (
    SELECT u.usage_evidence_id,
           min(o.customer_key) AS customer_key,
           count(l.id) AS matching_ledger_rows,
           count(o.customer_key) AS owned_ledger_rows,
           count(DISTINCT o.customer_key) AS customer_keys
      FROM nabex_analytics.provider_generation_usage_evidence u
      JOIN nabex_analytics.provider_generation_evidence e
        USING (provider, provider_task_id)
      LEFT JOIN public.bot_balance_ledger l
        ON l.reason = e.charge_reason
       AND (l.ref_id::text = e.charge_ref OR l.meta->>'ref_tag' = e.charge_ref)
      LEFT JOIN owners o ON o.id = l.id AND l.delta_tokens < 0
     GROUP BY u.usage_evidence_id
), resolved_usage AS (
    SELECT u.observed_at, e.source_recorded_at, u.provider, u.model,
           u.usage_unit, u.resolution, u.usage_quantity,
           CASE WHEN o.matching_ledger_rows = 1
                      AND o.owned_ledger_rows = 1
                      AND o.customer_keys = 1
                THEN o.customer_key END AS customer_key
      FROM nabex_analytics.provider_generation_usage_evidence u
      JOIN nabex_analytics.provider_generation_evidence e
        USING (provider, provider_task_id)
      LEFT JOIN usage_owners o USING (usage_evidence_id)
)
SELECT (source_recorded_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
       provider,
       model,
       usage_unit,
       resolution,
       count(*) AS task_count,
       sum(usage_quantity) AS total_usage,
       count(DISTINCT customer_key) AS distinct_customers
  FROM resolved_usage
 GROUP BY 1, 2, 3, 4, 5;

COMMENT ON VIEW nabex_analytics.daily_provider_usage IS
    'Aggregate provider-reported usage units by Moscow day/provider/model/unit/resolution; no task identifiers or media payloads.';

-- Extend the persistent query budget and MCP view grant for this new
-- aggregate. Existing readers still cannot query the usage journal directly.
ALTER TABLE nabex_analytics.query_access_budget
    DROP CONSTRAINT IF EXISTS query_access_budget_metric_check;
ALTER TABLE nabex_analytics.query_access_budget
    ADD CONSTRAINT query_access_budget_metric_check CHECK (metric IN (
        'clients', 'payments', 'free_usage', 'payment_reconciliation',
        'token_refunds', 'provider_estimates', 'paid_generations',
        'provider_evidence', 'provider_usage', 'cash_refunds', 'revenue'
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
AS $
DECLARE
    v_now timestamptz := clock_timestamp();
    v_recent_count integer;
BEGIN
    IF p_subject_fingerprint IS NULL OR octet_length(p_subject_fingerprint) <> 32
       OR p_metric IS NULL OR p_metric NOT IN (
           'clients', 'payments', 'free_usage', 'payment_reconciliation',
           'token_refunds', 'provider_estimates', 'paid_generations',
           'provider_evidence', 'provider_usage', 'cash_refunds', 'revenue'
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
$;

REVOKE ALL ON FUNCTION nabex_analytics.consume_query_budget(bytea, text, date, date)
    FROM PUBLIC;

DO $provider_usage_grants$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nabex_analytics_mcp') THEN
        GRANT SELECT ON nabex_analytics.daily_provider_usage TO nabex_analytics_mcp;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'analytics_evidence_ingest') THEN
        GRANT USAGE ON SCHEMA nabex_analytics TO analytics_evidence_ingest;
        GRANT EXECUTE ON FUNCTION nabex_analytics.persist_provider_generation_usage_evidence(
            text, text, text, numeric, text, text, timestamptz, text
        ) TO analytics_evidence_ingest;
    END IF;
END;
$provider_usage_grants$;

REVOKE ALL ON nabex_analytics.provider_generation_usage_evidence,
              nabex_analytics.daily_provider_usage FROM PUBLIC;
REVOKE ALL ON FUNCTION nabex_analytics.persist_provider_generation_usage_evidence(
    text, text, text, numeric, text, text, timestamptz, text
) FROM PUBLIC;
COMMIT;
