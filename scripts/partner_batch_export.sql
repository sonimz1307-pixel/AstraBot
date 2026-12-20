-- Read-only, single statement. Export the JSON value without truncation.
-- Contains internal IDs, no card details, names, email, phone or free text.
WITH scope AS (
-- Single read-only preflight. Never use gross_tenths as a credit instruction.
-- Bonuses, refunds, historical eligibility and payout allocations require separate evidence.
WITH ids AS (
 SELECT user_id AS uid FROM partner_profiles
 UNION SELECT partner_user_id FROM partner_balances
 UNION SELECT partner_user_id FROM partner_commissions
 UNION SELECT partner_user_id FROM partner_payouts
 UNION SELECT partner_user_id FROM partner_referrals
), orders AS (
 SELECT 'tbank' AS provider, 'tb-' || CAST(id AS text) AS pid, user_id, tokens,
        amount_kopecks AS kop, CAST(state AS text) AS state, CASE WHEN COALESCE(plan_code,'') <> '' THEN 1 ELSE 0 END AS subscription
 FROM nabex_tbank_orders
 UNION ALL
 SELECT 'yookassa', CAST(payment_id AS text), user_id, tokens, amount_rub*100,
        CASE WHEN provider_status='succeeded' THEN CAST(state AS text) ELSE 'review' END,
        CASE WHEN payment_type='topup' AND COALESCE(plan_code,'')='' THEN 0 ELSE 1 END
 FROM yookassa_payment_intents
), payments AS (
 SELECT provider,pid,COUNT(*) AS n,MIN(user_id) AS buyer,MIN(tokens) AS qty,
        MIN(kop) AS kop,MIN(state) AS state,MAX(subscription) AS subscription
 FROM orders GROUP BY provider,pid
), refs AS (
 SELECT referred_user_id AS buyer,MIN(partner_user_id) AS uid,COUNT(*) AS n
 FROM partner_referrals GROUP BY referred_user_id
), commissions AS (
 SELECT c.*,COUNT(*) OVER (PARTITION BY lower(trim(payment_provider)),trim(source_payment_id)) AS copies
 FROM partner_commissions c
), checks AS (
 SELECT c.partner_user_id AS uid,c.commission_amount_rub AS rub,c.purchased_tokens AS qty,
 CASE WHEN c.copies=1 AND p.n=1 AND p.state='applied' AND p.subscription=0
 AND p.buyer=c.referred_user_id AND r.n=1 AND r.uid=c.partner_user_id
 AND p.buyer<>c.partner_user_id AND p.qty=c.purchased_tokens AND p.qty>0
 AND p.kop=c.payment_amount_rub*100 AND p.kop>0 AND c.commission_amount_rub>0
 THEN 0 ELSE 1 END AS review
 FROM commissions c LEFT JOIN payments p ON p.provider=lower(trim(c.payment_provider))
 AND p.pid=trim(c.source_payment_id)
 LEFT JOIN refs r ON r.buyer=c.referred_user_id
), totals AS (
 SELECT uid,COUNT(*) AS n,SUM(review) AS issues,SUM(rub) AS gross,
 SUM(CASE WHEN review=0 THEN qty ELSE 0 END) AS tenths FROM checks GROUP BY uid
), payouts AS (
 SELECT partner_user_id AS uid,
 SUM(CASE WHEN status='paid' THEN amount_rub ELSE 0 END) AS paid,
 SUM(CASE WHEN status IN ('pending','processing') THEN amount_rub ELSE 0 END) AS pending,
 SUM(CASE WHEN status IN ('paid','rejected') AND amount_rub>0 THEN 0 ELSE 1 END) AS issues
 FROM partner_payouts GROUP BY partner_user_id
), missing AS (
 SELECT r.uid,COUNT(*) AS candidates FROM payments p JOIN refs r ON r.buyer=p.buyer
 WHERE p.state='applied' AND NOT EXISTS (
 SELECT 1 FROM commissions c WHERE lower(trim(c.payment_provider))=p.provider
 AND trim(c.source_payment_id)=p.pid)
 GROUP BY r.uid
)
SELECT i.uid AS partner_id,COUNT(*) OVER () AS expected_rows,
 COALESCE(t.n,0) AS commission_count,COALESCE(t.issues,0) AS unmatched,
 COALESCE(m.candidates,0) AS orders_without_commission,
 COALESCE(t.tenths,0) AS gross_tenths,b.available_balance_rub,b.paid_total_rub,
 b.pending_payout_balance_rub,
 CASE WHEN pr.user_id IS NOT NULL AND COALESCE(t.issues,0)=0
 AND COALESCE(m.candidates,0)=0 AND COALESCE(w.issues,0)=0
 AND b.earned_total_rub=COALESCE(t.gross,0) AND b.available_balance_rub>=0
 AND b.paid_total_rub=COALESCE(w.paid,0) AND b.pending_payout_balance_rub=COALESCE(w.pending,0)
 AND b.earned_total_rub=b.available_balance_rub+b.paid_total_rub+b.pending_payout_balance_rub
 THEN CASE WHEN b.paid_total_rub>0 THEN 'check_allocations' ELSE 'check_refunds_and_bonuses' END
 ELSE 'review' END AS next_check
FROM ids i LEFT JOIN partner_profiles pr ON pr.user_id=i.uid
LEFT JOIN partner_balances b ON b.partner_user_id=i.uid
LEFT JOIN totals t ON t.uid=i.uid LEFT JOIN payouts w ON w.uid=i.uid
LEFT JOIN missing m ON m.uid=i.uid ORDER BY i.uid
), detail AS (
 SELECT c.id AS commission_id,c.partner_user_id AS partner_id,
        c.referred_user_id AS buyer_id,c.payment_provider AS provider,
        c.source_payment_id AS payment_id,c.purchased_tokens,
        c.commission_amount_rub AS commission_rub
 FROM partner_commissions c
)
SELECT jsonb_build_object(
 'snapshot_id',gen_random_uuid()::text,
 'commission_count',(SELECT count(*) FROM partner_commissions),
 'partners',coalesce((SELECT jsonb_agg(to_jsonb(s) ORDER BY s.partner_id) FROM scope s),'[]'::jsonb),
 'commissions',coalesce((SELECT jsonb_agg(to_jsonb(d) ORDER BY d.commission_id) FROM detail d),'[]'::jsonb)
) AS partner_export;
