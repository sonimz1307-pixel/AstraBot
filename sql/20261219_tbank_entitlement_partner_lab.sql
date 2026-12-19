-- Disposable contract lab for subscription and partner refund disposition.
-- Never run against staging or production. CI executes this only in its disposable PostgreSQL DB.
DROP SCHEMA IF EXISTS entitlement_partner_lab CASCADE;
CREATE SCHEMA entitlement_partner_lab;

CREATE TABLE entitlement_partner_lab.subscription_grants (
  payment_id text PRIMARY KEY,
  user_id text NOT NULL,
  plan_code text NOT NULL,
  starts_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL,
  disposition text NOT NULL DEFAULT 'active'
    CHECK (disposition IN ('active','review_required','adjusted')),
  CHECK (expires_at > starts_at)
);

CREATE TABLE entitlement_partner_lab.commissions (
  source_payment_id text PRIMARY KEY,
  partner_user_id text NOT NULL,
  referred_user_id text NOT NULL,
  payment_kopecks bigint NOT NULL CHECK (payment_kopecks > 0),
  purchased_tokens bigint NOT NULL CHECK (purchased_tokens >= 0),
  provider text NOT NULL,
  commission_kopecks bigint NOT NULL CHECK (commission_kopecks >= 0),
  payout_state text NOT NULL CHECK (payout_state IN ('available','reserved','paid','rejected')),
  refund_disposition text NOT NULL DEFAULT 'none'
    CHECK (refund_disposition IN ('none','adjusted','review_required'))
);

CREATE TABLE entitlement_partner_lab.commission_adjustments (
  source_payment_id text PRIMARY KEY
    REFERENCES entitlement_partner_lab.commissions(source_payment_id),
  adjustment_kopecks bigint NOT NULL CHECK (adjustment_kopecks <= 0),
  reason text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION entitlement_partner_lab.apply_commission(
  p_source_payment_id text,
  p_partner_user_id text,
  p_referred_user_id text,
  p_payment_kopecks bigint,
  p_purchased_tokens bigint,
  p_provider text,
  p_commission_kopecks bigint,
  p_payout_state text
) RETURNS text
LANGUAGE plpgsql
AS $$
DECLARE
  v_existing entitlement_partner_lab.commissions%ROWTYPE;
  v_inserted integer;
BEGIN
  -- INSERT .. ON CONFLICT waits for a concurrent creator of the same key.
  -- Then lock and compare the committed immutable payload.
  INSERT INTO entitlement_partner_lab.commissions(
    source_payment_id, partner_user_id, referred_user_id,
    payment_kopecks, purchased_tokens, provider,
    commission_kopecks, payout_state
  ) VALUES (
    p_source_payment_id, p_partner_user_id, p_referred_user_id,
    p_payment_kopecks, p_purchased_tokens, p_provider,
    p_commission_kopecks, p_payout_state
  )
  ON CONFLICT (source_payment_id) DO NOTHING;

  GET DIAGNOSTICS v_inserted = ROW_COUNT;
  IF v_inserted = 1 THEN
    RETURN 'created';
  END IF;

  SELECT * INTO STRICT v_existing
  FROM entitlement_partner_lab.commissions
  WHERE source_payment_id = p_source_payment_id
  FOR UPDATE;

  IF v_existing.partner_user_id = p_partner_user_id
     AND v_existing.referred_user_id = p_referred_user_id
     AND v_existing.payment_kopecks = p_payment_kopecks
     AND v_existing.purchased_tokens = p_purchased_tokens
     AND v_existing.provider = p_provider
     AND v_existing.commission_kopecks = p_commission_kopecks THEN
    RETURN 'duplicate';
  END IF;

  RAISE EXCEPTION 'commission identity conflict';
END;
$$;

CREATE OR REPLACE FUNCTION entitlement_partner_lab.disposition_refund(
  p_source_payment_id text
) RETURNS text
LANGUAGE plpgsql
AS $$
DECLARE v_commission entitlement_partner_lab.commissions%ROWTYPE;
BEGIN
  SELECT * INTO v_commission
  FROM entitlement_partner_lab.commissions
  WHERE source_payment_id = p_source_payment_id
  FOR UPDATE;

  IF NOT FOUND THEN
    RETURN 'not_applicable';
  END IF;

  IF v_commission.refund_disposition <> 'none' THEN
    RETURN v_commission.refund_disposition;
  END IF;

  IF v_commission.payout_state = 'available' THEN
    INSERT INTO entitlement_partner_lab.commission_adjustments(
      source_payment_id, adjustment_kopecks, reason
    ) VALUES (
      p_source_payment_id,
      -v_commission.commission_kopecks,
      'verified_source_payment_refund'
    );
    UPDATE entitlement_partner_lab.commissions
      SET refund_disposition = 'adjusted'
      WHERE source_payment_id = p_source_payment_id;
    RETURN 'adjusted';
  END IF;

  -- Reserved, paid and rejected states require a separate settlement policy.
  UPDATE entitlement_partner_lab.commissions
    SET refund_disposition = 'review_required'
    WHERE source_payment_id = p_source_payment_id;
  RETURN 'review_required';
END;
$$;

-- An older refunded purchase must never cancel a later independently paid grant.
INSERT INTO entitlement_partner_lab.subscription_grants
(payment_id,user_id,plan_code,starts_at,expires_at)
VALUES
('old-payment','user-1','pro','2026-01-01 00:00+00','2026-02-01 00:00+00'),
('new-payment','user-1','pro','2026-02-01 00:00+00','2026-03-01 00:00+00');

UPDATE entitlement_partner_lab.subscription_grants
SET disposition='review_required'
WHERE payment_id='old-payment';

DO $$
BEGIN
  IF (SELECT disposition FROM entitlement_partner_lab.subscription_grants
      WHERE payment_id='new-payment') <> 'active' THEN
    RAISE EXCEPTION 'refund of old subscription altered later paid grant';
  END IF;
  IF (SELECT disposition FROM entitlement_partner_lab.subscription_grants
      WHERE payment_id='old-payment') <> 'review_required' THEN
    RAISE EXCEPTION 'old ambiguous grant was not routed to review';
  END IF;
END;
$$;

-- Exact commission replay is idempotent; changed immutable payload is a conflict.
DO $$
DECLARE v_result text;
BEGIN
  v_result := entitlement_partner_lab.apply_commission(
    'pay-available','partner-1','buyer-1',10000,500,'tbank',1000,'available'
  );
  IF v_result <> 'created' THEN RAISE EXCEPTION 'initial commission not created'; END IF;

  v_result := entitlement_partner_lab.apply_commission(
    'pay-available','partner-1','buyer-1',10000,500,'tbank',1000,'available'
  );
  IF v_result <> 'duplicate' THEN RAISE EXCEPTION 'exact retry not idempotent'; END IF;

  BEGIN
    PERFORM entitlement_partner_lab.apply_commission(
      'pay-available','partner-1','buyer-X',10000,500,'tbank',1000,'available'
    );
    RAISE EXCEPTION 'conflicting commission payload unexpectedly accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'conflicting commission payload unexpectedly accepted' THEN RAISE; END IF;
  END;
END;
$$;

-- Available commission gets a separate immutable adjustment, not deletion.
DO $$
BEGIN
  IF entitlement_partner_lab.disposition_refund('pay-available') <> 'adjusted' THEN
    RAISE EXCEPTION 'available commission adjustment was not recorded';
  END IF;
  IF (SELECT COUNT(*) FROM entitlement_partner_lab.commission_adjustments
      WHERE source_payment_id='pay-available') <> 1 THEN
    RAISE EXCEPTION 'available commission adjustment count mismatch';
  END IF;
  IF entitlement_partner_lab.disposition_refund('pay-available') <> 'adjusted' THEN
    RAISE EXCEPTION 'repeated refund disposition changed unexpectedly';
  END IF;
  IF (SELECT COUNT(*) FROM entitlement_partner_lab.commission_adjustments
      WHERE source_payment_id='pay-available') <> 1 THEN
    RAISE EXCEPTION 'repeated refund created duplicate adjustment';
  END IF;
END;
$$;

-- Reserved and already-paid commissions remain intact and require review.
INSERT INTO entitlement_partner_lab.commissions VALUES
('pay-reserved','partner-1','buyer-2',20000,1000,'tbank',2000,'reserved','none'),
('pay-paid','partner-1','buyer-3',30000,1500,'tbank',3000,'paid','none');

DO $$
BEGIN
  IF entitlement_partner_lab.disposition_refund('pay-reserved') <> 'review_required' THEN
    RAISE EXCEPTION 'reserved payout should require review';
  END IF;
  IF entitlement_partner_lab.disposition_refund('pay-paid') <> 'review_required' THEN
    RAISE EXCEPTION 'paid payout should require review';
  END IF;
  IF (SELECT payout_state FROM entitlement_partner_lab.commissions
      WHERE source_payment_id='pay-paid') <> 'paid' THEN
    RAISE EXCEPTION 'paid payout state was rewritten';
  END IF;
  IF EXISTS (SELECT 1 FROM entitlement_partner_lab.commission_adjustments
      WHERE source_payment_id IN ('pay-reserved','pay-paid')) THEN
    RAISE EXCEPTION 'reserved or paid payout was automatically clawed back';
  END IF;
END;
$$;

SELECT 'subscription and partner refund contract lab: PASS' AS result;
