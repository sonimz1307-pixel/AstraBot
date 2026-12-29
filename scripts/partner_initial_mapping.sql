-- One-time identity initialization for the audited cohort. Run with psql -1 -v ON_ERROR_STOP=1.
-- No cash approval, mode switch, balance or ledger mutation.
SET LOCAL lock_timeout='2s';
SET LOCAL statement_timeout='15s';
LOCK TABLE partner_rewards_private.reviewed_accounts IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE public.partner_profiles, public.workspace_accounts, public.bot_user_balance,
 public.partner_balances, public.partner_payouts, partner_rewards_private.token_purchase_events,
 partner_rewards_private.cash_exclusion_reviews_by_partner, partner_rewards_private.approved IN SHARE MODE;
DO $guard$
BEGIN
 IF EXISTS (SELECT FROM partner_rewards_private.reviewed_accounts)
 OR EXISTS (SELECT FROM partner_rewards_private.cash_exclusion_reviews_by_partner)
 OR EXISTS (SELECT FROM partner_rewards_private.token_purchase_events)
 OR EXISTS (SELECT FROM partner_rewards_private.approved)
 THEN RAISE EXCEPTION 'Existing reward records: stop'; END IF;
 IF (SELECT count(*) FROM public.partner_profiles) <> 271
 OR (SELECT count(*) FROM public.partner_balances) <> 271
 OR (SELECT sum(available_balance_rub) FROM public.partner_balances) IS DISTINCT FROM current_setting('partner.available_rub')::numeric
 OR (SELECT sum(pending_payout_balance_rub) FROM public.partner_balances) IS DISTINCT FROM current_setting('partner.pending_rub')::numeric
 THEN RAISE EXCEPTION 'Partner cohort or RUB balances changed: stop'; END IF;
END $guard$;
CREATE TEMP TABLE initial_partner_map ON COMMIT DROP AS
SELECT p.user_id AS partner_id, w.id IS NOT NULL AS site,
 CASE WHEN w.id IS NULL THEN p.user_id ELSE w.telegram_user_id END AS tg
FROM public.partner_profiles p
LEFT JOIN public.workspace_accounts w ON w.id=p.user_id
WHERE lower(coalesce(p.status,'active'))='active' AND p.user_id>0
 AND (SELECT count(*) FROM public.bot_user_balance b WHERE b.telegram_user_id=p.user_id)=1
 AND (SELECT count(*) FROM public.partner_balances b WHERE b.partner_user_id=p.user_id)=1
 AND NOT EXISTS (SELECT FROM public.workspace_accounts x
                 WHERE x.telegram_user_id=p.user_id AND x.id<>p.user_id);
DO $check$
BEGIN
 IF (SELECT count(DISTINCT partner_id) FROM initial_partner_map)<>271
 OR (SELECT count(*) FROM initial_partner_map WHERE site)<>113
 OR (SELECT count(*) FROM initial_partner_map WHERE site AND tg IS NOT NULL)<>55
 OR (SELECT count(*) FROM initial_partner_map WHERE NOT site)<>158
 OR EXISTS (SELECT FROM initial_partner_map m JOIN public.workspace_accounts x
             ON x.id=m.tg OR x.telegram_user_id=m.tg WHERE x.id<>m.partner_id)
 THEN RAISE EXCEPTION 'Ambiguous or changed partner mapping: stop'; END IF;
END $check$;
INSERT INTO partner_rewards_private.reviewed_accounts
 (partner_id,account_id,telegram_id,expected_count,expected_tenths,reviewed_at)
SELECT partner_id,partner_id,tg,0,0,now() FROM initial_partner_map;
SELECT count(*) AS mapped, count(*) FILTER (WHERE NOT site) AS telegram_only,
 count(*) FILTER (WHERE b.available_balance_rub<>0 OR b.pending_payout_balance_rub<>0
 OR b.earned_total_rub IS DISTINCT FROM b.paid_total_rub
 OR EXISTS (SELECT FROM public.partner_payouts x WHERE x.partner_user_id=m.partner_id
 AND lower(btrim(x.status::text)) IN ('pending','processing'))) AS legacy_review,
 sum(b.available_balance_rub) AS available_rub,sum(b.pending_payout_balance_rub) AS pending_rub
FROM initial_partner_map m JOIN public.partner_balances b ON b.partner_user_id=m.partner_id;
