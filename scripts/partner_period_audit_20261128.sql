-- Read-only historical audit from 2026-11-28 (inclusive).
-- This report never stages, credits, reverses, or updates partner balances/tokens.
BEGIN READ ONLY;

-- A. Commission rates and totals in the requested period.
SELECT commission_percent,
       COUNT(*) AS operations,
       ROUND(SUM(payment_amount_rub)::numeric, 2) AS payments_rub,
       ROUND(SUM(commission_amount_rub)::numeric, 2) AS commissions_rub,
       COUNT(DISTINCT partner_user_id) AS partners
FROM public.partner_commissions
WHERE created_at >= TIMESTAMPTZ '2026-11-28 00:00:00+00'
GROUP BY commission_percent
ORDER BY commission_percent;

-- B. Period commissions by partner, rate and status.
SELECT partner_user_id, commission_percent, status, COUNT(*) AS operations,
       ROUND(SUM(payment_amount_rub)::numeric, 2) AS payments_rub,
       ROUND(SUM(commission_amount_rub)::numeric, 2) AS commissions_rub,
       MIN(created_at) AS first_operation, MAX(created_at) AS last_operation
FROM public.partner_commissions
WHERE created_at >= TIMESTAMPTZ '2026-11-28 00:00:00+00'
GROUP BY partner_user_id, commission_percent, status
ORDER BY partner_user_id, commission_percent, status;

-- C. Payout requests created in the period, by partner and status.
SELECT partner_user_id, status, COUNT(*) AS operations,
       ROUND(SUM(amount_rub)::numeric, 2) AS total_rub,
       MIN(created_at) AS first_request, MAX(created_at) AS last_request
FROM public.partner_payouts
WHERE created_at >= TIMESTAMPTZ '2026-11-28 00:00:00+00'
GROUP BY partner_user_id, status
ORDER BY partner_user_id, status;

-- D. Lifetime balances and payout totals are intentionally NOT date-filtered:
-- they are needed to establish opening balances and reconcile current balances.
SELECT b.partner_user_id, b.earned_total_rub, b.available_balance_rub,
       b.pending_payout_balance_rub, b.paid_total_rub,
       COALESCE(p.paid_rows, 0) AS paid_payout_rows,
       COALESCE(p.paid_rub, 0) AS paid_payouts_rub,
       COALESCE(p.pending_rows, 0) AS pending_payout_rows,
       COALESCE(p.pending_rub, 0) AS pending_payouts_rub,
       COALESCE(p.rejected_rows, 0) AS rejected_payout_rows
FROM public.partner_balances b
LEFT JOIN (
    SELECT partner_user_id,
           COUNT(*) FILTER (WHERE status='paid') AS paid_rows,
           SUM(amount_rub) FILTER (WHERE status='paid') AS paid_rub,
           COUNT(*) FILTER (WHERE status IN ('pending','processing')) AS pending_rows,
           SUM(amount_rub) FILTER (WHERE status IN ('pending','processing')) AS pending_rub,
           COUNT(*) FILTER (WHERE status='rejected') AS rejected_rows
    FROM public.partner_payouts
    GROUP BY partner_user_id
) p USING (partner_user_id)
ORDER BY b.partner_user_id;

-- E. Existing partner-token credits, all-time, to prevent any repeat credit.
-- The ledger is deliberately not date-filtered: a prior credit must never be repeated.
SELECT telegram_user_id AS partner_user_id,
       COUNT(*) AS ledger_rows,
       COUNT(DISTINCT ref_id) AS distinct_commission_refs,
       SUM(delta_tokens) AS credited_tokens,
       COUNT(*) FILTER (WHERE ref_id IS NULL) AS rows_without_reference
FROM public.bot_balance_ledger
WHERE reason='partner_token_reward'
GROUP BY telegram_user_id
ORDER BY telegram_user_id;

-- F. Duplicate partner-token ledger references are a hard stop.
SELECT ref_id, COUNT(*) AS copies, SUM(delta_tokens) AS token_delta
FROM public.bot_balance_ledger
WHERE reason='partner_token_reward'
GROUP BY ref_id
HAVING COUNT(*) > 1 OR ref_id IS NULL
ORDER BY copies DESC;

ROLLBACK;
