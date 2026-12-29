-- Extend buyer protection without replacing the index for the first two cards.
CREATE UNIQUE INDEX workshop_wan3_active_buyer_card_meeting
ON public.trend_runs (buyer_user_id, trend_id)
WHERE NOT is_test
  AND trend_id = 'de426c14-c2d8-40d3-a6b3-8eed0bd59d16'::uuid
  AND status IN ('reserved', 'submitting', 'queued', 'running', 'needs_reconciliation');
