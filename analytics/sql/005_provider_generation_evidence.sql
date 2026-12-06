-- Staging only. Apply only to a separately reviewed analytics database.
-- This schema stores identifiers and status observations, never prompts or media.
BEGIN;

CREATE TABLE IF NOT EXISTS nabex_analytics.provider_generation_evidence (
    evidence_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider text NOT NULL CHECK (provider = lower(trim(provider)) AND provider <> ''),
    model text NOT NULL CHECK (trim(model) <> ''),
    provider_task_id text NOT NULL CHECK (trim(provider_task_id) <> ''),
    internal_job_id text NOT NULL CHECK (trim(internal_job_id) <> ''),
    charge_ref text NOT NULL CHECK (trim(charge_ref) <> ''),
    charge_reason text NOT NULL CHECK (trim(charge_reason) <> ''),
    source_recorded_at timestamptz NOT NULL,
    ingested_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (provider, provider_task_id),
    UNIQUE (charge_ref)
);

CREATE TABLE IF NOT EXISTS nabex_analytics.provider_generation_status_events (
    status_event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider text NOT NULL,
    provider_task_id text NOT NULL,
    status text NOT NULL CHECK (status = lower(trim(status)) AND status IN
        ('submitted', 'queued', 'running', 'success', 'failed', 'cancelled', 'unknown')),
    observed_at timestamptz NOT NULL,
    source text NOT NULL CHECK (trim(source) <> ''),
    FOREIGN KEY (provider, provider_task_id)
        REFERENCES nabex_analytics.provider_generation_evidence(provider, provider_task_id),
    UNIQUE (provider, provider_task_id, status, observed_at)
);

CREATE OR REPLACE FUNCTION nabex_analytics.reject_evidence_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'provider generation evidence is append-only';
END;
$$;

DROP TRIGGER IF EXISTS provider_generation_evidence_immutable
    ON nabex_analytics.provider_generation_evidence;
CREATE TRIGGER provider_generation_evidence_immutable
BEFORE UPDATE OR DELETE ON nabex_analytics.provider_generation_evidence
FOR EACH ROW EXECUTE FUNCTION nabex_analytics.reject_evidence_mutation();

DROP TRIGGER IF EXISTS provider_generation_status_immutable
    ON nabex_analytics.provider_generation_status_events;
CREATE TRIGGER provider_generation_status_immutable
BEFORE UPDATE OR DELETE ON nabex_analytics.provider_generation_status_events
FOR EACH ROW EXECUTE FUNCTION nabex_analytics.reject_evidence_mutation();

REVOKE ALL ON nabex_analytics.provider_generation_evidence,
              nabex_analytics.provider_generation_status_events FROM PUBLIC;
REVOKE ALL ON FUNCTION nabex_analytics.reject_evidence_mutation() FROM PUBLIC;

-- No application writer or reader grants are issued here. A DBA must provision
-- a dedicated ingestion role with EXECUTE only on the narrowly scoped
-- SECURITY DEFINER function in migration 006. Do not grant direct table
-- SELECT, INSERT, UPDATE, DELETE, TRUNCATE, or ownership.
COMMIT;
