-- Indicative KIE list-rate USD estimate for provider-reported KIE credits.
-- This is not a provider invoice, actual cash cost, bonus-adjusted cost, or RUB value.
-- Depends on migration 014 and the existing aggregate-only usage view.
BEGIN;

CREATE OR REPLACE VIEW nabex_analytics.daily_provider_usage_cost_estimate AS
SELECT usage.*,
       CASE
         WHEN usage.provider = 'kie' AND usage.usage_unit = 'kie_credit'
           THEN round(usage.total_usage * 0.005::numeric, 6)
         ELSE NULL
       END AS estimated_cost_usd_list_rate,
       CASE
         WHEN usage.provider = 'kie' AND usage.usage_unit = 'kie_credit'
           THEN 0.005::numeric
         ELSE NULL
       END AS list_rate_usd_per_credit,
       CASE
         WHEN usage.provider = 'kie' AND usage.usage_unit = 'kie_credit'
           THEN DATE '2026-12-12'
         ELSE NULL
       END AS list_rate_snapshot_date
  FROM nabex_analytics.daily_provider_usage usage;

COMMENT ON VIEW nabex_analytics.daily_provider_usage_cost_estimate IS
    'Aggregate provider usage with an indicative USD list-rate estimate for KIE credits at $0.005 per credit (rate snapshot 2026-12-12); excludes account top-up bonuses and is not booked cash cost.';

REVOKE ALL ON nabex_analytics.daily_provider_usage_cost_estimate FROM PUBLIC;

DO $provider_usage_estimate_grants$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nabex_analytics_mcp') THEN
        GRANT SELECT ON nabex_analytics.daily_provider_usage_cost_estimate TO nabex_analytics_mcp;
    END IF;
END;
$provider_usage_estimate_grants$;

COMMIT;
