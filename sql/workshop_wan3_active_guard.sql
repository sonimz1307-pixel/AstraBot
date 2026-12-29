-- One active buyer run per pilot card across independent clients.
-- Existing duplicates must be reconciled before applying. Never delete jobs here.
-- Rollback: DROP INDEX public.workshop_wan3_active_buyer_card;
CREATE UNIQUE INDEX workshop_wan3_active_buyer_card
ON public.trend_runs (buyer_user_id, trend_id)
WHERE NOT is_test
  AND trend_id IN ('2f5f2c11-6f38-4ae1-ba77-28a040833b8e'::uuid,
                   '2a835a67-bdd3-4081-9e21-2a9e33d1c258'::uuid)
  AND status IN ('reserved', 'submitting', 'queued', 'running', 'needs_reconciliation');
