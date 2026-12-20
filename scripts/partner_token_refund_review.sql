-- Internal manual review only. Run after candidate schema installation.
-- One row per recorded reward with refund evidence. Never infer a debt
-- from credited tokens: credits may include fractional carry from other events.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;

SELECT e.provider, e.event_id, e.partner_id, e.paid_tokens,
       r.credited AS credited_tokens,
       CASE WHEN p.currency <> 'RUB' OR p.gross_amount_kop <> e.amount_kop
                 OR p.refunded_amount_kop > e.amount_kop THEN 'conflict'
            WHEN p.refunded_amount_kop = e.amount_kop THEN 'full'
            WHEN p.refunded_amount_kop > 0 THEN 'partial'
            ELSE 'amount_unknown' END AS refund_kind,
       NULLIF(p.refunded_amount_kop, 0) AS max_observed_refund_kop,
       CASE WHEN r.credited = 0 AND r.ledger_id IS NULL THEN 'carry_only'
            WHEN r.credited > 0 AND l.telegram_user_id = e.account_id
                 AND l.ref_id = e.event_id AND l.delta_tokens = r.credited
                 AND l.reason = 'partner_token_reward' THEN 'matched'
            ELSE 'ledger_review' END AS ledger_state,
       p.verified_at AS last_checked_at
FROM partner_rewards_private.token_purchase_events e
JOIN partner_rewards_private.receipts r ON r.commission_id = e.event_id
JOIN partner_rewards_private.provider_refund_evidence p
  ON p.provider = e.provider AND p.payment_id = e.payment_id
LEFT JOIN public.bot_balance_ledger l ON l.id = r.ledger_id
WHERE p.refund_detected OR p.refunded_amount_kop > 0
ORDER BY p.verified_at, e.event_id;

-- Independent coverage check. Missing records can be in flight, not debt.
-- Keep these rows separate from actual refund observations.
SELECT e.provider, e.event_id, e.partner_id,
       r.commission_id IS NULL AS missing_receipt,
       p.payment_id IS NULL AS missing_evidence,
       coalesce(p.refund_detected OR p.refunded_amount_kop > 0, false)
           AS has_refund_observation,
       e.created_at
FROM partner_rewards_private.token_purchase_events e
LEFT JOIN partner_rewards_private.receipts r ON r.commission_id = e.event_id
LEFT JOIN partner_rewards_private.provider_refund_evidence p
  ON p.provider = e.provider AND p.payment_id = e.payment_id
WHERE r.commission_id IS NULL OR p.payment_id IS NULL
ORDER BY e.created_at, e.event_id;

ROLLBACK;
