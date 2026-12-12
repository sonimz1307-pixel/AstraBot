-- Controlled ingestion entry point for append-only provider evidence.
-- The function owner must be a trusted migration/DBA role. Application
-- ingestion roles receive EXECUTE only, never direct table privileges.
BEGIN;

CREATE OR REPLACE FUNCTION nabex_analytics.persist_provider_generation_evidence(
    p_provider text, p_model text, p_provider_task_id text, p_internal_job_id text,
    p_charge_ref text, p_charge_reason text, p_source_recorded_at timestamptz,
    p_status text, p_observed_at timestamptz, p_source text
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, nabex_analytics
AS $$
DECLARE
    v_evidence_id bigint;
    v_match_count bigint;
    v_existing record;
BEGIN
    IF p_provider IS NULL OR p_provider <> lower(trim(p_provider)) OR p_provider = ''
       OR p_model IS NULL OR trim(p_model) = ''
       OR p_provider_task_id IS NULL OR trim(p_provider_task_id) = ''
       OR p_internal_job_id IS NULL OR trim(p_internal_job_id) = ''
       OR p_charge_ref IS NULL OR trim(p_charge_ref) = ''
       OR p_charge_reason IS NULL OR trim(p_charge_reason) = ''
       OR p_source_recorded_at IS NULL
       OR p_status IS NULL OR p_status <> lower(trim(p_status))
       OR p_status NOT IN ('submitted', 'queued', 'running', 'success', 'failed', 'cancelled', 'unknown')
       OR p_observed_at IS NULL OR p_source IS NULL OR trim(p_source) = '' THEN
        RAISE EXCEPTION 'Invalid provider generation evidence input';
    END IF;

    INSERT INTO nabex_analytics.provider_generation_evidence
        (provider, model, provider_task_id, internal_job_id,
         charge_ref, charge_reason, source_recorded_at)
    VALUES
        (p_provider, p_model, p_provider_task_id, p_internal_job_id,
         p_charge_ref, p_charge_reason, p_source_recorded_at)
    ON CONFLICT DO NOTHING
    RETURNING evidence_id INTO v_evidence_id;

    IF v_evidence_id IS NULL THEN
        SELECT count(*) INTO v_match_count
          FROM nabex_analytics.provider_generation_evidence
         WHERE (provider = p_provider AND provider_task_id = p_provider_task_id)
            OR charge_ref = p_charge_ref;
        IF v_match_count <> 1 THEN
            RAISE EXCEPTION 'Provider task or token charge identity conflicts with stored evidence';
        END IF;

        SELECT provider, model, provider_task_id, internal_job_id,
               charge_ref, charge_reason
          INTO v_existing
          FROM nabex_analytics.provider_generation_evidence
         WHERE (provider = p_provider AND provider_task_id = p_provider_task_id)
            OR charge_ref = p_charge_ref;

        IF (v_existing.provider, v_existing.model, v_existing.provider_task_id,
            v_existing.internal_job_id, v_existing.charge_ref, v_existing.charge_reason)
           IS DISTINCT FROM
           (p_provider, p_model, p_provider_task_id, p_internal_job_id,
            p_charge_ref, p_charge_reason) THEN
            RAISE EXCEPTION 'Provider task or token charge identity conflicts with stored evidence';
        END IF;
    END IF;

    INSERT INTO nabex_analytics.provider_generation_status_events
        (provider, provider_task_id, status, observed_at, source)
    VALUES (p_provider, p_provider_task_id, p_status, p_observed_at, p_source)
    ON CONFLICT DO NOTHING;
    RETURN v_evidence_id IS NOT NULL;
END;
$$;

REVOKE ALL ON FUNCTION nabex_analytics.persist_provider_generation_evidence(
    text, text, text, text, text, text, timestamptz, text, timestamptz, text
) FROM PUBLIC;
COMMIT;
