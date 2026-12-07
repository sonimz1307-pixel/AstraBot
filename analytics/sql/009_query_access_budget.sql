-- Persistent, per-subject guard for repeated/overlapping administrative analytics queries.
-- Preparation only. Review and apply manually to a dedicated staging database.
BEGIN;

CREATE TABLE IF NOT EXISTS nabex_analytics.query_access_budget (
    request_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject_fingerprint bytea NOT NULL CHECK (octet_length(subject_fingerprint) = 32),
    metric text NOT NULL CHECK (metric IN (
        'clients', 'payments', 'free_usage', 'payment_reconciliation',
        'token_refunds', 'provider_estimates', 'paid_generations',
        'provider_evidence', 'cash_refunds', 'revenue'
    )),
    start_date date,
    end_date date,
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((start_date IS NULL AND end_date IS NULL)
        OR (start_date IS NOT NULL AND end_date IS NOT NULL
            AND end_date > start_date AND end_date - start_date <= 366)),
    CHECK ((metric = 'clients' AND start_date IS NULL AND end_date IS NULL)
        OR (metric <> 'clients' AND start_date IS NOT NULL AND end_date IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS query_access_budget_subject_time_idx
    ON nabex_analytics.query_access_budget (subject_fingerprint, requested_at DESC);
CREATE INDEX IF NOT EXISTS query_access_budget_subject_metric_period_idx
    ON nabex_analytics.query_access_budget (subject_fingerprint, metric, start_date, end_date);

REVOKE ALL ON nabex_analytics.query_access_budget FROM PUBLIC;

CREATE OR REPLACE FUNCTION nabex_analytics.consume_query_budget(
    p_subject_fingerprint bytea,
    p_metric text,
    p_start_date date DEFAULT NULL,
    p_end_date date DEFAULT NULL
) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, nabex_analytics
AS $$
DECLARE
    v_now timestamptz := clock_timestamp();
    v_recent_count integer;
BEGIN
    IF p_subject_fingerprint IS NULL OR octet_length(p_subject_fingerprint) <> 32
       OR p_metric NOT IN (
           'clients', 'payments', 'free_usage', 'payment_reconciliation',
           'token_refunds', 'provider_estimates', 'paid_generations',
           'provider_evidence', 'cash_refunds', 'revenue'
       )
       OR (p_metric = 'clients' AND (p_start_date IS NOT NULL OR p_end_date IS NOT NULL))
       OR (p_metric <> 'clients' AND (
           p_start_date IS NULL OR p_end_date IS NULL
           OR p_end_date <= p_start_date
           OR p_end_date - p_start_date > 366
       )) THEN
        RAISE EXCEPTION 'invalid analytics query budget request';
    END IF;

    -- Serialize concurrent requests for the same pseudonymous subject.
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

    -- A snapshot can only be requested once per 24h. For date-based metrics,
    -- reject overlapping periods across all date-based metrics for this subject.
    -- This prevents a second report from exposing a related aggregate that can
    -- be subtracted from the first report.
    IF EXISTS (
        SELECT 1
          FROM nabex_analytics.query_access_budget q
         WHERE q.subject_fingerprint = p_subject_fingerprint
           AND q.start_date IS NOT NULL
           AND q.end_date IS NOT NULL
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
$$;

REVOKE ALL ON FUNCTION nabex_analytics.consume_query_budget(bytea, text, date, date)
    FROM PUBLIC;

-- The MCP role must exist before applying this migration. It receives SELECT
-- only on aggregate views, never on underlying financial or customer tables.
DO $mcp_grants$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nabex_analytics_mcp') THEN
        GRANT USAGE ON SCHEMA nabex_analytics TO nabex_analytics_mcp;
        GRANT SELECT ON
            nabex_analytics.client_totals,
            nabex_analytics.daily_payment_ledger,
            nabex_analytics.daily_free_usage,
            nabex_analytics.daily_revenue,
            nabex_analytics.daily_paid_generations,
            nabex_analytics.daily_payment_reconciliation,
            nabex_analytics.daily_token_refunds,
            nabex_analytics.daily_provider_estimates,
            nabex_analytics.daily_cash_refunds,
            nabex_analytics.daily_provider_evidence
        TO nabex_analytics_mcp;
        GRANT EXECUTE ON FUNCTION
            nabex_analytics.consume_query_budget(bytea, text, date, date)
        TO nabex_analytics_mcp;
    ELSE
        RAISE EXCEPTION 'Create dedicated nabex_analytics_mcp role before applying migration';
    END IF;
END;
$mcp_grants$;

-- HMAC-SHA256 the verified OAuth subject with a dedicated secret. Never store
-- the raw OAuth subject or token.
COMMIT;
