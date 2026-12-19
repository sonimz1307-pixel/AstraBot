-- Aggregate-only read model for the append-only provider evidence journal.
-- This migration is staging-only. It does not expose task/job/charge identifiers.
BEGIN;

CREATE INDEX IF NOT EXISTS provider_generation_evidence_recorded_at_idx
    ON nabex_analytics.provider_generation_evidence (source_recorded_at);
CREATE INDEX IF NOT EXISTS provider_generation_status_latest_idx
    ON nabex_analytics.provider_generation_status_events
       (provider, provider_task_id, observed_at DESC, status_event_id DESC);

CREATE OR REPLACE VIEW nabex_analytics.daily_provider_evidence AS
WITH latest_status AS (
    SELECT DISTINCT ON (provider, provider_task_id)
           provider, provider_task_id, status
      FROM nabex_analytics.provider_generation_status_events
     ORDER BY provider, provider_task_id, observed_at DESC, status_event_id DESC
), evidence AS (
    SELECT e.source_recorded_at,
           e.provider,
           e.model,
           COALESCE(s.status, 'unknown') AS latest_status
      FROM nabex_analytics.provider_generation_evidence e
      LEFT JOIN latest_status s
        ON s.provider = e.provider
       AND s.provider_task_id = e.provider_task_id
)
SELECT (source_recorded_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
       provider,
       model,
       latest_status AS status,
       count(*) AS task_count
  FROM evidence
 GROUP BY 1, 2, 3, 4;

COMMENT ON VIEW nabex_analytics.daily_provider_evidence IS
    'Aggregate provider task evidence by Moscow day/provider/model/latest status; no task, job or charge identifiers.';

REVOKE ALL ON nabex_analytics.daily_provider_evidence FROM PUBLIC;
COMMIT;
