-- One-time operator reconciliation. Run with psql -1 -v ON_ERROR_STOP=1.
-- Local settings must come from the reviewer. No payout or mode changes.
SET LOCAL lock_timeout='2s';
SET LOCAL statement_timeout='15s';
LOCK TABLE partner_rewards_private.legacy_reserve,
 partner_rewards_private.cash_exclusion_reviews_by_partner IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE public.partner_profiles,public.partner_balances,public.partner_payouts,
 public.workspace_accounts,public.bot_user_balance,partner_rewards_private.reviewed_accounts,
 partner_rewards_private.cutover,partner_rewards_private.token_purchase_events,
 partner_rewards_private.approved IN SHARE MODE;
DO $audit$
DECLARE
 reviewer bigint := current_setting('partner.reviewer')::bigint;
 expected_available numeric := current_setting('partner.available_rub')::numeric;
 expected_pending numeric := current_setting('partner.pending_rub')::numeric;
BEGIN
 IF reviewer IS NULL OR reviewer<=0 THEN RAISE EXCEPTION 'Missing reviewer'; END IF;
 IF EXISTS (SELECT FROM partner_rewards_private.cutover)
 OR EXISTS (SELECT FROM partner_rewards_private.legacy_reserve)
 OR EXISTS (SELECT FROM partner_rewards_private.cash_exclusion_reviews_by_partner)
 OR EXISTS (SELECT FROM partner_rewards_private.token_purchase_events)
 OR EXISTS (SELECT FROM partner_rewards_private.approved)
 THEN RAISE EXCEPTION 'Already captured or rewards active'; END IF;
 IF (SELECT count(*) FROM partner_rewards_private.reviewed_accounts)<>271
 OR (SELECT count(*) FROM public.partner_profiles)<>271
 OR (SELECT count(*) FROM public.partner_balances)<>271
 OR EXISTS (
   SELECT FROM partner_rewards_private.reviewed_accounts m
   LEFT JOIN public.workspace_accounts w ON w.id=m.partner_id
   WHERE m.account_id<>m.partner_id OR m.expected_count<>0 OR m.expected_tenths<>0
    OR m.telegram_id IS DISTINCT FROM CASE WHEN w.id IS NULL THEN m.partner_id ELSE w.telegram_user_id END
    OR EXISTS (SELECT FROM public.workspace_accounts x WHERE x.id<>m.partner_id
      AND (x.telegram_user_id=m.partner_id OR x.id=m.telegram_id OR x.telegram_user_id=m.telegram_id))
    OR (SELECT count(*) FROM public.partner_profiles p WHERE p.user_id=m.partner_id AND lower(coalesce(p.status,'active'))='active')<>1
    OR (SELECT count(*) FROM public.bot_user_balance b WHERE b.telegram_user_id=m.account_id)<>1
    OR (SELECT count(*) FROM public.partner_balances b WHERE b.partner_user_id=m.partner_id)<>1
 ) THEN RAISE EXCEPTION 'Identity mapping changed'; END IF;
 IF (SELECT sum(available_balance_rub) FROM public.partner_balances) IS DISTINCT FROM expected_available
 OR (SELECT sum(pending_payout_balance_rub) FROM public.partner_balances) IS DISTINCT FROM expected_pending
 OR (SELECT count(*) FROM public.partner_balances WHERE available_balance_rub>0)<>11
 OR (SELECT count(*) FROM public.partner_balances WHERE available_balance_rub+pending_payout_balance_rub>0)<>12
 OR (SELECT count(*) FROM public.partner_payouts WHERE lower(btrim(status::text)) IN ('pending','processing'))<>1
 OR EXISTS (SELECT FROM public.partner_payouts p WHERE lower(btrim(p.status::text)) IN ('pending','processing')
       AND (p.amount_rub IS DISTINCT FROM expected_pending OR p.amount_rub<=0
        OR NOT EXISTS (SELECT FROM public.partner_balances b WHERE b.partner_user_id=p.partner_user_id)))
 OR EXISTS (SELECT FROM public.partner_balances b WHERE
   (b.earned_total_rub>=0 AND b.paid_total_rub>=0 AND b.available_balance_rub>=0
    AND b.pending_payout_balance_rub>=0 AND b.earned_total_rub=b.paid_total_rub+b.available_balance_rub+b.pending_payout_balance_rub
    AND b.pending_payout_balance_rub=coalesce((SELECT sum(p.amount_rub) FROM public.partner_payouts p
      WHERE p.partner_user_id=b.partner_user_id AND lower(btrim(p.status::text)) IN ('pending','processing')),0)) IS NOT TRUE)
 THEN RAISE EXCEPTION 'RUB reconciliation failed'; END IF;
 INSERT INTO partner_rewards_private.legacy_reserve(partner_id,earned,paid,available,pending)
 SELECT partner_user_id,earned_total_rub,paid_total_rub,available_balance_rub,pending_payout_balance_rub
 FROM public.partner_balances WHERE available_balance_rub+pending_payout_balance_rub>0;
 INSERT INTO partner_rewards_private.cash_exclusion_reviews_by_partner
 (partner_id,reviewed_by,review_reference,reviewed_at)
 SELECT partner_id,reviewer,'legacy-rub-separate/'||txid_current()::text,now()
 FROM partner_rewards_private.reviewed_accounts;
END $audit$;
SELECT count(*) AS reserves,sum(available) AS available_rub,sum(pending) AS pending_rub,
 (SELECT count(*) FROM partner_rewards_private.cash_exclusion_reviews_by_partner) AS reviews,
 (SELECT count(*) FROM partner_rewards_private.cutover) AS cutovers
FROM partner_rewards_private.legacy_reserve;
