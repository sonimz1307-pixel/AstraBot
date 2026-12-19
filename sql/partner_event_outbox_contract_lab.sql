-- DISPOSABLE CONTRACT LAB ONLY.
-- This schema is never installed in NABEX or Supabase. It models the invariants
-- required before a production outbox migration can be designed.
DROP SCHEMA IF EXISTS partner_outbox_lab CASCADE;
CREATE SCHEMA partner_outbox_lab;

CREATE TABLE partner_outbox_lab.payments (
  provider text NOT NULL,
  payment_id text NOT NULL,
  user_id bigint NOT NULL CHECK (user_id > 0),
  amount_kopecks bigint NOT NULL CHECK (amount_kopecks > 0),
  tokens bigint NOT NULL CHECK (tokens > 0),
  partner_eligible boolean NOT NULL DEFAULT false,
  referred_user_id bigint,
  applied_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  CHECK ((partner_eligible AND referred_user_id IS NOT NULL AND referred_user_id > 0) OR (NOT partner_eligible AND referred_user_id IS NULL)),
  PRIMARY KEY (provider, payment_id)
);

DO $referral_constraint$
BEGIN
  BEGIN
    INSERT INTO partner_outbox_lab.payments(
      provider,payment_id,user_id,amount_kopecks,tokens,partner_eligible,referred_user_id
    ) VALUES ('yookassa','yk-invalid-null-referral',123,1000,50,true,NULL);
    RAISE EXCEPTION 'partner-eligible payment accepted NULL referral id';
  EXCEPTION WHEN check_violation THEN
    NULL;
  END;
END;
$referral_constraint$;

CREATE TABLE partner_outbox_lab.balance_ledger (
  provider text NOT NULL,
  payment_id text NOT NULL,
  user_id bigint NOT NULL,
  token_delta bigint NOT NULL CHECK (token_delta > 0),
  PRIMARY KEY (provider, payment_id),
  FOREIGN KEY (provider, payment_id)
    REFERENCES partner_outbox_lab.payments(provider, payment_id)
);

CREATE TABLE partner_outbox_lab.partner_event_outbox (
  event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  provider text NOT NULL,
  source_payment_id text NOT NULL,
  referred_user_id bigint NOT NULL CHECK (referred_user_id > 0),
  payment_amount_kopecks bigint NOT NULL CHECK (payment_amount_kopecks > 0),
  purchased_tokens bigint NOT NULL CHECK (purchased_tokens > 0),
  payload_version integer NOT NULL DEFAULT 1 CHECK (payload_version > 0),
  state text NOT NULL DEFAULT 'pending'
    CHECK (state IN ('pending', 'processing', 'delivered', 'dead_letter')),
  attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  lease_owner text,
  lease_token uuid,
  lease_until timestamptz,
  delivered_at timestamptz,
  last_error_code text,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (provider, source_payment_id),
  CHECK (
    (state = 'processing' AND lease_owner IS NOT NULL AND lease_token IS NOT NULL AND lease_until IS NOT NULL)
    OR state <> 'processing'
  ),
  CHECK ((state = 'delivered') = (delivered_at IS NOT NULL))
);

CREATE INDEX partner_outbox_lab_due_idx
  ON partner_outbox_lab.partner_event_outbox (next_attempt_at, event_id)
  WHERE state IN ('pending', 'processing');

-- Reconciliation must also find legacy applied payments created before
-- the outbox existed. Atomic writes protect new transactions; they do not
-- retroactively create events for historical rows.
CREATE VIEW partner_outbox_lab.payment_event_reconciliation AS
SELECT
  p.provider,
  p.payment_id,
  CASE
    WHEN l.payment_id IS NULL THEN 'missing_ledger'
    WHEN l.user_id <> p.user_id OR l.token_delta <> p.tokens THEN 'ledger_payload_mismatch'
    WHEN p.partner_eligible AND o.event_id IS NULL THEN 'missing_outbox'
    WHEN NOT p.partner_eligible AND o.event_id IS NOT NULL THEN 'unexpected_outbox'
    WHEN p.partner_eligible AND (
      o.payment_amount_kopecks <> p.amount_kopecks
      OR o.purchased_tokens <> p.tokens
      OR o.referred_user_id <> p.referred_user_id
    ) THEN 'outbox_payload_mismatch'
    ELSE 'matched'
  END AS disposition
FROM partner_outbox_lab.payments p
LEFT JOIN partner_outbox_lab.balance_ledger l
  ON l.provider=p.provider AND l.payment_id=p.payment_id
LEFT JOIN partner_outbox_lab.partner_event_outbox o
  ON o.provider=p.provider AND o.source_payment_id=p.payment_id
UNION ALL
SELECT
  o.provider,
  o.source_payment_id AS payment_id,
  'orphan_outbox'::text AS disposition
FROM partner_outbox_lab.partner_event_outbox o
LEFT JOIN partner_outbox_lab.payments p
  ON p.provider=o.provider AND p.payment_id=o.source_payment_id
WHERE p.payment_id IS NULL;

CREATE TABLE partner_outbox_lab.payment_refunds (
  provider text NOT NULL,
  refund_id text NOT NULL,
  payment_id text NOT NULL,
  amount_kopecks bigint NOT NULL CHECK (amount_kopecks > 0),
  recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (provider, refund_id),
  FOREIGN KEY (provider, payment_id)
    REFERENCES partner_outbox_lab.payments(provider, payment_id)
);

CREATE INDEX payment_refunds_by_payment_idx
  ON partner_outbox_lab.payment_refunds(provider,payment_id);

-- Read-only follow-up: money refunds do not imply a safe token clawback or
-- commission reversal. The lab intentionally reports review requirements.
CREATE VIEW partner_outbox_lab.refund_followup_reconciliation AS
SELECT
  p.provider,
  p.payment_id,
  p.user_id,
  p.partner_eligible,
  p.amount_kopecks AS captured_amount_kopecks,
  sum(r.amount_kopecks) AS refunded_amount_kopecks,
  CASE
    WHEN sum(r.amount_kopecks) > p.amount_kopecks THEN 'over_refund_detected'
    WHEN sum(r.amount_kopecks) = p.amount_kopecks THEN 'fully_refunded'
    ELSE 'partially_refunded'
  END AS refund_disposition,
  'manual_token_review_required'::text AS token_disposition,
  CASE WHEN p.partner_eligible
       THEN 'partner_commission_review_required'
       ELSE 'not_applicable'
  END AS partner_commission_disposition
FROM partner_outbox_lab.payments p
JOIN partner_outbox_lab.payment_refunds r
  ON r.provider=p.provider AND r.payment_id=p.payment_id
GROUP BY p.provider,p.payment_id,p.user_id,p.partner_eligible,p.amount_kopecks;

CREATE TABLE partner_outbox_lab.partner_commissions (
  commission_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  provider text NOT NULL,
  source_payment_id text NOT NULL,
  referred_user_id bigint NOT NULL CHECK (referred_user_id > 0),
  payment_amount_kopecks bigint NOT NULL CHECK (payment_amount_kopecks > 0),
  purchased_tokens bigint NOT NULL CHECK (purchased_tokens > 0),
  commission_amount_kopecks bigint NOT NULL CHECK (commission_amount_kopecks > 0),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (provider, source_payment_id)
);

CREATE OR REPLACE FUNCTION partner_outbox_lab.apply_commission(
  p_provider text, p_source_payment_id text, p_referred_user_id bigint,
  p_payment_amount_kopecks bigint, p_purchased_tokens bigint,
  p_commission_amount_kopecks bigint
) RETURNS boolean LANGUAGE plpgsql AS $commission$
DECLARE v_existing partner_outbox_lab.partner_commissions%ROWTYPE;
BEGIN
  INSERT INTO partner_outbox_lab.partner_commissions(
    provider,source_payment_id,referred_user_id,payment_amount_kopecks,
    purchased_tokens,commission_amount_kopecks
  ) VALUES (
    p_provider,p_source_payment_id,p_referred_user_id,p_payment_amount_kopecks,
    p_purchased_tokens,p_commission_amount_kopecks
  )
  ON CONFLICT (provider, source_payment_id) DO NOTHING;
  IF FOUND THEN RETURN true; END IF;

  SELECT * INTO v_existing FROM partner_outbox_lab.partner_commissions
  WHERE provider=p_provider AND source_payment_id=p_source_payment_id;
  IF v_existing.provider IS DISTINCT FROM p_provider
     OR v_existing.referred_user_id IS DISTINCT FROM p_referred_user_id
     OR v_existing.payment_amount_kopecks IS DISTINCT FROM p_payment_amount_kopecks
     OR v_existing.purchased_tokens IS DISTINCT FROM p_purchased_tokens
     OR v_existing.commission_amount_kopecks IS DISTINCT FROM p_commission_amount_kopecks THEN
    RAISE EXCEPTION 'commission identity payload conflict';
  END IF;
  RETURN false;
END;
$commission$;

-- Simulates one payment-application transaction: payment, balance ledger and
-- partner outbox are committed together or rolled back together.
CREATE OR REPLACE FUNCTION partner_outbox_lab.apply_payment(
  p_provider text, p_payment_id text, p_user_id bigint,
  p_amount_kopecks bigint, p_tokens bigint, p_referred_user_id bigint,
  p_fail_after_outbox boolean DEFAULT false
) RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE v_existing partner_outbox_lab.payments%ROWTYPE;
BEGIN
  INSERT INTO partner_outbox_lab.payments(
    provider,payment_id,user_id,amount_kopecks,tokens,partner_eligible,referred_user_id
  )
  VALUES (
    p_provider,p_payment_id,p_user_id,p_amount_kopecks,p_tokens,
    COALESCE(p_referred_user_id,0) > 0,NULLIF(p_referred_user_id,0)
  )
  ON CONFLICT (provider,payment_id) DO NOTHING;

  IF NOT FOUND THEN
    SELECT * INTO v_existing FROM partner_outbox_lab.payments
      WHERE provider=p_provider AND payment_id=p_payment_id;
    IF v_existing.user_id <> p_user_id
       OR v_existing.amount_kopecks <> p_amount_kopecks
       OR v_existing.tokens <> p_tokens
       OR v_existing.referred_user_id IS DISTINCT FROM NULLIF(p_referred_user_id,0) THEN
      RAISE EXCEPTION 'payment identity payload conflict';
    END IF;
    -- A replay is not a second payment application or commission event.
    RETURN false;
  END IF;

  INSERT INTO partner_outbox_lab.balance_ledger(provider,payment_id,user_id,token_delta)
  VALUES (p_provider,p_payment_id,p_user_id,p_tokens);

  IF p_referred_user_id > 0 THEN
    INSERT INTO partner_outbox_lab.partner_event_outbox(
      provider,source_payment_id,referred_user_id,payment_amount_kopecks,purchased_tokens
    ) VALUES (p_provider,p_payment_id,p_referred_user_id,p_amount_kopecks,p_tokens);
    IF p_fail_after_outbox THEN
      RAISE EXCEPTION 'injected transaction failure';
    END IF;
  END IF;
  RETURN true;
END;
$$;

-- Records provider refunds idempotently and prevents cumulative refunds
-- from exceeding the original captured payment. This lab does not mutate
-- token balances or partner commissions; those require a separate reviewed
-- reversal contract.
CREATE OR REPLACE FUNCTION partner_outbox_lab.apply_refund(
  p_provider text, p_refund_id text, p_payment_id text, p_amount_kopecks bigint
) RETURNS boolean LANGUAGE plpgsql AS $refund$
DECLARE
  v_payment partner_outbox_lab.payments%ROWTYPE;
  v_existing partner_outbox_lab.payment_refunds%ROWTYPE;
  v_refunded bigint;
BEGIN
  SELECT * INTO v_payment
  FROM partner_outbox_lab.payments
  WHERE provider=p_provider AND payment_id=p_payment_id
  FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'refund source payment not found';
  END IF;
  IF p_amount_kopecks IS NULL OR p_amount_kopecks <= 0
     OR p_refund_id IS NULL OR length(btrim(p_refund_id))=0 THEN
    RAISE EXCEPTION 'invalid refund identity or amount';
  END IF;

  INSERT INTO partner_outbox_lab.payment_refunds(provider,refund_id,payment_id,amount_kopecks)
  VALUES (p_provider,p_refund_id,p_payment_id,p_amount_kopecks)
  ON CONFLICT (provider,refund_id) DO NOTHING;
  IF NOT FOUND THEN
    SELECT * INTO v_existing FROM partner_outbox_lab.payment_refunds
    WHERE provider=p_provider AND refund_id=p_refund_id;
    IF v_existing.payment_id <> p_payment_id
       OR v_existing.amount_kopecks <> p_amount_kopecks THEN
      RAISE EXCEPTION 'refund identity payload conflict';
    END IF;
    RETURN false;
  END IF;

  SELECT COALESCE(sum(amount_kopecks),0) INTO v_refunded
  FROM partner_outbox_lab.payment_refunds
  WHERE provider=p_provider AND payment_id=p_payment_id
    AND refund_id <> p_refund_id;
  IF v_refunded + p_amount_kopecks > v_payment.amount_kopecks THEN
    RAISE EXCEPTION 'cumulative refunds exceed captured payment';
  END IF;
  RETURN true;
END;
$refund$;

CREATE OR REPLACE FUNCTION partner_outbox_lab.claim_one(
  p_worker text, p_lease_seconds integer DEFAULT 60
) RETURNS TABLE(event_id bigint, provider text, source_payment_id text,
                referred_user_id bigint, payment_amount_kopecks bigint,
                purchased_tokens bigint, lease_token uuid)
LANGUAGE plpgsql AS $$
BEGIN
  RETURN QUERY
  WITH candidate AS (
    SELECT o.event_id
    FROM partner_outbox_lab.partner_event_outbox o
    WHERE (
      (o.state='pending' AND o.next_attempt_at <= clock_timestamp())
      OR (o.state='processing' AND o.lease_until <= clock_timestamp())
    )
    ORDER BY o.next_attempt_at, o.event_id
    FOR UPDATE SKIP LOCKED
    LIMIT 1
  ), claimed AS (
    UPDATE partner_outbox_lab.partner_event_outbox o
    SET state='processing', attempts=o.attempts+1,
        lease_owner=p_worker, lease_token=gen_random_uuid(),
        lease_until=clock_timestamp()+make_interval(secs=>GREATEST(5,LEAST(p_lease_seconds,900))),
        updated_at=clock_timestamp()
    FROM candidate c WHERE o.event_id=c.event_id
    RETURNING o.event_id,o.provider,o.source_payment_id,o.referred_user_id,
              o.payment_amount_kopecks,o.purchased_tokens,o.lease_token
  )
  SELECT * FROM claimed;
END;
$$;

CREATE OR REPLACE FUNCTION partner_outbox_lab.ack_delivered(
  p_event_id bigint, p_worker text, p_lease_token uuid
) RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE n integer;
BEGIN
  UPDATE partner_outbox_lab.partner_event_outbox
  SET state='delivered', delivered_at=clock_timestamp(),
      lease_owner=NULL, lease_token=NULL, lease_until=NULL,
      last_error_code=NULL, updated_at=clock_timestamp()
  WHERE event_id=p_event_id AND state='processing'
    AND lease_owner=p_worker AND lease_token=p_lease_token
    AND lease_until > clock_timestamp();
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n=1;
END;
$$;

CREATE OR REPLACE FUNCTION partner_outbox_lab.schedule_retry(
  p_event_id bigint, p_worker text, p_lease_token uuid, p_error_code text
) RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE n integer;
BEGIN
  UPDATE partner_outbox_lab.partner_event_outbox
  SET state=CASE WHEN attempts >= 8 THEN 'dead_letter' ELSE 'pending' END,
      next_attempt_at=clock_timestamp()+make_interval(secs=>LEAST(3600, power(2,LEAST(attempts,10))::integer)),
      lease_owner=NULL, lease_token=NULL, lease_until=NULL,
      last_error_code=left(COALESCE(p_error_code,'unknown'),80),
      updated_at=clock_timestamp()
  WHERE event_id=p_event_id AND state='processing'
    AND lease_owner=p_worker AND lease_token=p_lease_token
    AND lease_until > clock_timestamp();
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n=1;
END;
$$;

-- An expired lease is invalid even before another worker reclaims it.
DO $expired_lease_fence$
DECLARE c record;
BEGIN
  INSERT INTO partner_outbox_lab.partner_event_outbox(
    provider,source_payment_id,referred_user_id,payment_amount_kopecks,purchased_tokens
  ) VALUES ('yookassa','yk-expired-before-reclaim',650,6500,325);
  SELECT * INTO c FROM partner_outbox_lab.claim_one('expired-worker',5);
  IF c.source_payment_id <> 'yk-expired-before-reclaim' THEN
    RAISE EXCEPTION 'unexpected event claimed in expired-lease fence test';
  END IF;
  UPDATE partner_outbox_lab.partner_event_outbox
    SET lease_until=clock_timestamp()-interval '1 second'
    WHERE event_id=c.event_id;
  IF partner_outbox_lab.ack_delivered(c.event_id,'expired-worker',c.lease_token) THEN
    RAISE EXCEPTION 'expired worker acknowledged before reclaim';
  END IF;
  IF partner_outbox_lab.schedule_retry(c.event_id,'expired-worker',c.lease_token,'late_failure') THEN
    RAISE EXCEPTION 'expired worker scheduled retry before reclaim';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM partner_outbox_lab.partner_event_outbox
    WHERE event_id=c.event_id AND state='processing'
      AND lease_owner='expired-worker' AND lease_until < clock_timestamp()
  ) THEN
    RAISE EXCEPTION 'expired event state changed unexpectedly';
  END IF;
END;
$expired_lease_fence$;

-- Exactly-once source registration and atomic payment/outbox creation.
DO $$
BEGIN
  IF NOT partner_outbox_lab.apply_payment('yookassa','yk-1',101,10000,500,202) THEN
    RAISE EXCEPTION 'first payment was not applied';
  END IF;
  IF partner_outbox_lab.apply_payment('yookassa','yk-1',101,10000,500,202) THEN
    RAISE EXCEPTION 'duplicate payment was applied twice';
  END IF;
  IF (SELECT count(*) FROM partner_outbox_lab.payments WHERE provider='yookassa' AND payment_id='yk-1') <> 1
     OR (SELECT count(*) FROM partner_outbox_lab.balance_ledger WHERE provider='yookassa' AND payment_id='yk-1') <> 1
     OR (SELECT count(*) FROM partner_outbox_lab.partner_event_outbox WHERE provider='yookassa' AND source_payment_id='yk-1') <> 1 THEN
    RAISE EXCEPTION 'payment, ledger and outbox uniqueness invariant failed';
  END IF;

  BEGIN
    PERFORM partner_outbox_lab.apply_payment('yookassa','yk-1',101,10001,500,202);
    RAISE EXCEPTION 'conflicting payment identity was accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM='conflicting payment identity was accepted' THEN RAISE; END IF;
  END;
END;
$$;

-- A failure after the outbox insert rolls the entire function transaction back.
DO $rollback$
BEGIN
  BEGIN
    PERFORM partner_outbox_lab.apply_payment('tbank','tb-rollback',102,20000,900,203,true);
    RAISE EXCEPTION 'fault injection was not raised';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM='fault injection was not raised' THEN RAISE; END IF;
    IF SQLERRM <> 'injected transaction failure' THEN RAISE; END IF;
  END;
  IF EXISTS (SELECT 1 FROM partner_outbox_lab.payments WHERE provider='tbank' AND payment_id='tb-rollback')
     OR EXISTS (SELECT 1 FROM partner_outbox_lab.balance_ledger WHERE provider='tbank' AND payment_id='tb-rollback')
     OR EXISTS (SELECT 1 FROM partner_outbox_lab.partner_event_outbox WHERE provider='tbank' AND source_payment_id='tb-rollback') THEN
    RAISE EXCEPTION 'payment transaction did not roll back all three effects';
  END IF;
END;
$rollback$;

-- Historical applied payments from before outbox rollout are not repaired
-- by replaying the already-applied payment. Reconciliation must surface them.
INSERT INTO partner_outbox_lab.payments(
  provider,payment_id,user_id,amount_kopecks,tokens,partner_eligible,referred_user_id
) VALUES ('yookassa','yk-legacy-no-outbox',808,9000,450,true,202);
INSERT INTO partner_outbox_lab.balance_ledger(provider,payment_id,user_id,token_delta)
VALUES ('yookassa','yk-legacy-no-outbox',808,450);

DO $reconciliation$
DECLARE v_disposition text;
BEGIN
  SELECT disposition INTO v_disposition
  FROM partner_outbox_lab.payment_event_reconciliation
  WHERE provider='yookassa' AND payment_id='yk-legacy-no-outbox';
  IF v_disposition <> 'missing_outbox' THEN
    RAISE EXCEPTION 'legacy missing outbox was not detected: %',v_disposition;
  END IF;

  IF (SELECT count(*) FROM partner_outbox_lab.payment_event_reconciliation
      WHERE disposition='missing_outbox') <> 1 THEN
    RAISE EXCEPTION 'unexpected missing outbox reconciliation count';
  END IF;
END;
$reconciliation$;

-- Reconciliation also checks missing ledger effects and immutable outbox payloads.
INSERT INTO partner_outbox_lab.payments(
  provider,payment_id,user_id,amount_kopecks,tokens,partner_eligible,referred_user_id
) VALUES
  ('tbank','tb-missing-ledger',911,13000,650,false,NULL),
  ('yookassa','yk-payload-mismatch',912,14000,700,true,912),
  ('tbank','tb-ledger-payload-mismatch',913,15000,750,false,NULL);
INSERT INTO partner_outbox_lab.balance_ledger(provider,payment_id,user_id,token_delta)
VALUES
  ('yookassa','yk-payload-mismatch',912,700),
  ('tbank','tb-ledger-payload-mismatch',914,749);
INSERT INTO partner_outbox_lab.partner_event_outbox(
  provider,source_payment_id,referred_user_id,payment_amount_kopecks,purchased_tokens
) VALUES ('yookassa','yk-payload-mismatch',912,13900,700);

DO $payload_reconciliation$
DECLARE v_missing_ledger integer; v_mismatch integer;
BEGIN
  SELECT count(*) INTO v_missing_ledger
  FROM partner_outbox_lab.payment_event_reconciliation
  WHERE provider='tbank' AND payment_id='tb-missing-ledger'
    AND disposition='missing_ledger';
  IF v_missing_ledger <> 1 THEN
    RAISE EXCEPTION 'missing token ledger row was not detected';
  END IF;

  SELECT count(*) INTO v_mismatch
  FROM partner_outbox_lab.payment_event_reconciliation
  WHERE provider='yookassa' AND payment_id='yk-payload-mismatch'
    AND disposition='outbox_payload_mismatch';
  IF v_mismatch <> 1 THEN
    RAISE EXCEPTION 'immutable outbox payload mismatch was not detected';
  END IF;

  IF (SELECT count(*) FROM partner_outbox_lab.payment_event_reconciliation
      WHERE provider='tbank' AND payment_id='tb-ledger-payload-mismatch'
        AND disposition='ledger_payload_mismatch') <> 1 THEN
    RAISE EXCEPTION 'ledger user/token payload mismatch was not detected';
  END IF;
END;
$payload_reconciliation$;

-- Reconciliation must also detect outbox rows without a source payment,
-- and partner events attached to payments explicitly marked ineligible.
INSERT INTO partner_outbox_lab.partner_event_outbox(
  provider,source_payment_id,referred_user_id,payment_amount_kopecks,purchased_tokens
) VALUES
  ('yookassa','yk-orphan-outbox',909,11000,550),
  ('yookassa','yk-ineligible-outbox',910,12000,600);
INSERT INTO partner_outbox_lab.payments(
  provider,payment_id,user_id,amount_kopecks,tokens,partner_eligible,referred_user_id
) VALUES ('yookassa','yk-ineligible-outbox',910,12000,600,false,NULL);
INSERT INTO partner_outbox_lab.balance_ledger(provider,payment_id,user_id,token_delta)
VALUES ('yookassa','yk-ineligible-outbox',910,600);

DO $reverse_reconciliation$
DECLARE v_orphan integer; v_unexpected integer;
BEGIN
  SELECT count(*) INTO v_orphan
  FROM partner_outbox_lab.payment_event_reconciliation
  WHERE provider='yookassa' AND payment_id='yk-orphan-outbox'
    AND disposition='orphan_outbox';
  IF v_orphan <> 1 THEN
    RAISE EXCEPTION 'orphan outbox event was not detected: %',v_orphan;
  END IF;

  SELECT count(*) INTO v_unexpected
  FROM partner_outbox_lab.payment_event_reconciliation
  WHERE provider='yookassa' AND payment_id='yk-ineligible-outbox'
    AND disposition='unexpected_outbox';
  IF v_unexpected <> 1 THEN
    RAISE EXCEPTION 'outbox for ineligible payment was not detected';
  END IF;
END;
$reverse_reconciliation$;

-- Same payment identity with a different referred user is a hard conflict.
DO $referral_conflict$
BEGIN
  BEGIN
    PERFORM partner_outbox_lab.apply_payment('yookassa','yk-1',101,10000,500,999);
    RAISE EXCEPTION 'changed referral identity was accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM='changed referral identity was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'payment identity payload conflict' THEN RAISE; END IF;
  END;
END;
$referral_conflict$;

-- Refund identity is provider-scoped, idempotent and bounded by captured amount.
DO $refund_contract$
BEGIN
  IF NOT partner_outbox_lab.apply_refund('yookassa','yk-refund-1','yk-1',2500) THEN
    RAISE EXCEPTION 'first partial refund was not recorded';
  END IF;
  IF partner_outbox_lab.apply_refund('yookassa','yk-refund-1','yk-1',2500) THEN
    RAISE EXCEPTION 'duplicate refund was recorded twice';
  END IF;
  IF NOT partner_outbox_lab.apply_refund('yookassa','yk-refund-2','yk-1',3000) THEN
    RAISE EXCEPTION 'second partial refund was not recorded';
  END IF;
  IF (SELECT count(*) FROM partner_outbox_lab.payment_refunds
      WHERE provider='yookassa' AND payment_id='yk-1') <> 2
     OR (SELECT sum(amount_kopecks) FROM partner_outbox_lab.payment_refunds
         WHERE provider='yookassa' AND payment_id='yk-1') <> 5500 THEN
    RAISE EXCEPTION 'partial refund total is incorrect';
  END IF;

  BEGIN
    PERFORM partner_outbox_lab.apply_refund('yookassa','yk-refund-1','yk-1',2600);
    RAISE EXCEPTION 'changed refund payload was accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM='changed refund payload was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'refund identity payload conflict' THEN RAISE; END IF;
  END;

  BEGIN
    PERFORM partner_outbox_lab.apply_refund('yookassa','yk-refund-3','yk-1',5000);
    RAISE EXCEPTION 'over-refund was accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM='over-refund was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'cumulative refunds exceed captured payment' THEN RAISE; END IF;
  END;

  BEGIN
    PERFORM partner_outbox_lab.apply_refund('tbank','tb-orphan-refund','tb-missing','1000');
    RAISE EXCEPTION 'refund without source payment was accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM='refund without source payment was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'refund source payment not found' THEN RAISE; END IF;
  END;
END;
$refund_contract$;

-- Refund follow-up never guesses token or commission reversals.
DO $refund_followup$
DECLARE v record;
BEGIN
  SELECT * INTO v
  FROM partner_outbox_lab.refund_followup_reconciliation
  WHERE provider='yookassa' AND payment_id='yk-1';
  IF v.refunded_amount_kopecks <> 5500
     OR v.refund_disposition <> 'partially_refunded'
     OR v.token_disposition <> 'manual_token_review_required'
     OR v.partner_commission_disposition <> 'partner_commission_review_required' THEN
    RAISE EXCEPTION 'refund follow-up classification is incorrect: %',row_to_json(v);
  END IF;
  IF EXISTS (
    SELECT 1 FROM partner_outbox_lab.balance_ledger
    WHERE provider='yookassa' AND payment_id='yk-1' AND token_delta <> 500
  ) THEN
    RAISE EXCEPTION 'refund follow-up unexpectedly modified original token credit';
  END IF;
END;
$refund_followup$;

-- Commission ledger is the final idempotency boundary, even if delivery repeats.
DO $commission$
BEGIN
  IF NOT partner_outbox_lab.apply_commission('yookassa','yk-1',202,10000,500,1500) THEN
    RAISE EXCEPTION 'first commission was not applied';
  END IF;
  IF partner_outbox_lab.apply_commission('yookassa','yk-1',202,10000,500,1500) THEN
    RAISE EXCEPTION 'duplicate commission was applied twice';
  END IF;
  IF (SELECT count(*) FROM partner_outbox_lab.partner_commissions
      WHERE provider='yookassa' AND source_payment_id='yk-1') <> 1 THEN
    RAISE EXCEPTION 'commission idempotency invariant failed';
  END IF;
  BEGIN
    PERFORM partner_outbox_lab.apply_commission('yookassa','yk-1',202,10000,500,1501);
    RAISE EXCEPTION 'conflicting commission payload was accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM='conflicting commission payload was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'commission identity payload conflict' THEN RAISE; END IF;
  END;
  BEGIN
    PERFORM partner_outbox_lab.apply_commission('yookassa','yk-1',999,10000,500,1500);
    RAISE EXCEPTION 'conflicting referred user was accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM='conflicting referred user was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'commission identity payload conflict' THEN RAISE; END IF;
  END;
  BEGIN
    PERFORM partner_outbox_lab.apply_commission('yookassa','yk-1',202,11000,500,1500);
    RAISE EXCEPTION 'conflicting payment amount was accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM='conflicting payment amount was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'commission identity payload conflict' THEN RAISE; END IF;
  END;
  BEGIN
    PERFORM partner_outbox_lab.apply_commission('yookassa','yk-1',202,10000,501,1500);
    RAISE EXCEPTION 'conflicting token quantity was accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM='conflicting token quantity was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'commission identity payload conflict' THEN RAISE; END IF;
  END;
END;
$commission$;

-- The same opaque provider charge string is valid in separate namespaces.
DO $provider_scope$
BEGIN
  IF NOT partner_outbox_lab.apply_commission('tbank','yk-1',303,12000,600,1800) THEN
    RAISE EXCEPTION 'same raw payment ID under another provider was not independently accepted';
  END IF;
  IF (SELECT count(*) FROM partner_outbox_lab.partner_commissions
      WHERE source_payment_id='yk-1') <> 2 THEN
    RAISE EXCEPTION 'provider-scoped commission identity was not preserved';
  END IF;
  IF partner_outbox_lab.apply_commission('tbank','yk-1',303,12000,600,1800) THEN
    RAISE EXCEPTION 'provider-scoped duplicate commission was applied twice';
  END IF;
END;
$provider_scope$;


-- Signed token ledger reconciliation lab. Synthetic data only; no live balances.
CREATE TABLE partner_outbox_lab.account_balance_snapshots (
  user_id bigint PRIMARY KEY CHECK (user_id > 0),
  opening_balance bigint NOT NULL,
  closing_balance bigint NOT NULL
);

CREATE TABLE partner_outbox_lab.expected_balance_operations (
  operation_key text PRIMARY KEY,
  user_id bigint NOT NULL CHECK (user_id > 0),
  category text NOT NULL CHECK (category IN (
    'topup','generation_debit','generation_refund',
    'welcome_bonus','balance_merge','manual_adjustment'
  )),
  expected_delta bigint NOT NULL CHECK (expected_delta <> 0)
);

-- Deliberately no unique operation_key constraint in this disposable evidence
-- table: the reconciliation must be able to detect historical duplicate rows.
CREATE TABLE partner_outbox_lab.signed_balance_ledger (
  ledger_row_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  operation_key text NOT NULL,
  user_id bigint NOT NULL CHECK (user_id > 0),
  category text NOT NULL,
  delta_tokens bigint NOT NULL CHECK (delta_tokens <> 0),
  source_ref text,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX signed_balance_ledger_operation_idx
  ON partner_outbox_lab.signed_balance_ledger(operation_key);
CREATE INDEX signed_balance_ledger_user_idx
  ON partner_outbox_lab.signed_balance_ledger(user_id);

CREATE VIEW partner_outbox_lab.signed_operation_reconciliation AS
WITH ledger_rollup AS (
  SELECT operation_key, count(*) AS row_count,
         min(user_id) AS user_id,
         min(category) AS category,
         min(delta_tokens) AS delta_tokens,
         min(source_ref) AS source_ref
  FROM partner_outbox_lab.signed_balance_ledger
  GROUP BY operation_key
)
SELECT
  e.operation_key,
  e.user_id,
  e.category,
  e.expected_delta,
  coalesce(l.row_count,0) AS ledger_rows,
  CASE
    WHEN l.operation_key IS NULL THEN 'missing_ledger_operation'
    WHEN l.row_count > 1 THEN 'duplicate_ledger_operation'
    WHEN l.user_id <> e.user_id OR l.category <> e.category
      OR l.delta_tokens <> e.expected_delta THEN 'ledger_operation_mismatch'
    ELSE 'matched'
  END AS disposition
FROM partner_outbox_lab.expected_balance_operations e
LEFT JOIN ledger_rollup l USING (operation_key)
UNION ALL
SELECT
  l.operation_key,
  l.user_id,
  l.category,
  NULL::bigint AS expected_delta,
  l.row_count AS ledger_rows,
  'orphan_ledger_operation'::text AS disposition
FROM ledger_rollup l
LEFT JOIN partner_outbox_lab.expected_balance_operations e USING (operation_key)
WHERE e.operation_key IS NULL;

CREATE VIEW partner_outbox_lab.account_balance_reconciliation AS
SELECT
  s.user_id,
  s.opening_balance,
  coalesce(sum(l.delta_tokens),0)::bigint AS signed_delta_total,
  s.closing_balance,
  (s.opening_balance + coalesce(sum(l.delta_tokens),0))::bigint AS calculated_closing_balance,
  CASE
    WHEN s.opening_balance + coalesce(sum(l.delta_tokens),0) = s.closing_balance
      THEN 'balanced'
    ELSE 'balance_snapshot_mismatch'
  END AS disposition
FROM partner_outbox_lab.account_balance_snapshots s
LEFT JOIN partner_outbox_lab.signed_balance_ledger l ON l.user_id=s.user_id
GROUP BY s.user_id,s.opening_balance,s.closing_balance;

INSERT INTO partner_outbox_lab.account_balance_snapshots(user_id,opening_balance,closing_balance)
VALUES (701,10,17),(702,0,10);

INSERT INTO partner_outbox_lab.expected_balance_operations(operation_key,user_id,category,expected_delta)
VALUES
  ('op-701-topup',701,'topup',5),
  ('op-701-generation',701,'generation_debit',-2),
  ('op-701-refund',701,'generation_refund',4),
  ('op-702-topup',702,'topup',10),
  ('op-duplicate',704,'manual_adjustment',1);

INSERT INTO partner_outbox_lab.signed_balance_ledger(operation_key,user_id,category,delta_tokens,source_ref)
VALUES
  ('op-701-topup',701,'topup',5,'payment-701'),
  ('op-701-generation',701,'generation_debit',-2,'generation-701'),
  ('op-701-refund',701,'generation_refund',4,'generation-701'),
  ('op-702-topup',702,'topup',8,'payment-702'),
  ('op-duplicate',704,'manual_adjustment',1,'adjustment-1'),
  ('op-duplicate',704,'manual_adjustment',1,'adjustment-1'),
  ('op-orphan',703,'manual_adjustment',-3,'unknown-source');

DO $signed_ledger_reconciliation$
BEGIN
  IF (SELECT disposition FROM partner_outbox_lab.account_balance_reconciliation WHERE user_id=701) <> 'balanced' THEN
    RAISE EXCEPTION 'signed ledger did not reconcile valid opening/debit/refund/closing sequence';
  END IF;
  IF (SELECT disposition FROM partner_outbox_lab.account_balance_reconciliation WHERE user_id=702) <> 'balance_snapshot_mismatch' THEN
    RAISE EXCEPTION 'closing balance mismatch was not detected';
  END IF;
  IF (SELECT disposition FROM partner_outbox_lab.signed_operation_reconciliation WHERE operation_key='op-duplicate') <> 'duplicate_ledger_operation' THEN
    RAISE EXCEPTION 'duplicate signed ledger operation was not detected';
  END IF;
  IF (SELECT disposition FROM partner_outbox_lab.signed_operation_reconciliation WHERE operation_key='op-orphan') <> 'orphan_ledger_operation' THEN
    RAISE EXCEPTION 'orphan signed ledger operation was not detected';
  END IF;
  IF (SELECT disposition FROM partner_outbox_lab.signed_operation_reconciliation WHERE operation_key='op-702-topup') <> 'ledger_operation_mismatch' THEN
    RAISE EXCEPTION 'signed ledger amount mismatch was not detected';
  END IF;
END;
$signed_ledger_reconciliation$;


-- Partner commission reconciliation lab. Expected commissions are derived
-- from independently confirmed referral/payment facts, not from outbox state.
CREATE TABLE partner_outbox_lab.expected_partner_commissions (
  provider text NOT NULL,
  payment_id text NOT NULL,
  referred_user_id bigint NOT NULL CHECK (referred_user_id > 0),
  payment_amount_kopecks bigint NOT NULL CHECK (payment_amount_kopecks > 0),
  purchased_tokens bigint NOT NULL CHECK (purchased_tokens > 0),
  commission_amount_kopecks bigint NOT NULL CHECK (commission_amount_kopecks > 0),
  PRIMARY KEY (provider,payment_id)
);

CREATE VIEW partner_outbox_lab.partner_commission_reconciliation AS
SELECT
  e.provider,
  e.payment_id,
  CASE
    WHEN c.commission_id IS NULL THEN 'missing_commission'
    WHEN c.referred_user_id <> e.referred_user_id
      OR c.payment_amount_kopecks <> e.payment_amount_kopecks
      OR c.purchased_tokens <> e.purchased_tokens
      OR c.commission_amount_kopecks <> e.commission_amount_kopecks
      THEN 'commission_payload_mismatch'
    ELSE 'matched'
  END AS disposition
FROM partner_outbox_lab.expected_partner_commissions e
LEFT JOIN partner_outbox_lab.partner_commissions c
  ON c.provider=e.provider AND c.source_payment_id=e.payment_id
UNION ALL
SELECT
  c.provider,
  c.source_payment_id AS payment_id,
  'orphan_commission'::text AS disposition
FROM partner_outbox_lab.partner_commissions c
LEFT JOIN partner_outbox_lab.expected_partner_commissions e
  ON e.provider=c.provider AND e.payment_id=c.source_payment_id
WHERE e.payment_id IS NULL;

INSERT INTO partner_outbox_lab.expected_partner_commissions(
  provider,payment_id,referred_user_id,payment_amount_kopecks,
  purchased_tokens,commission_amount_kopecks
) VALUES
  ('yookassa','commission-match',801,10000,500,1500),
  ('tbank','commission-missing',802,12000,600,1800),
  ('yookassa','commission-mismatch',803,14000,700,2100);

INSERT INTO partner_outbox_lab.partner_commissions(
  provider,source_payment_id,referred_user_id,payment_amount_kopecks,
  purchased_tokens,commission_amount_kopecks
) VALUES
  ('yookassa','commission-match',801,10000,500,1500),
  ('yookassa','commission-mismatch',803,14000,700,2000),
  ('tbank','commission-orphan',804,9000,450,1350);

DO $commission_reconciliation$
BEGIN
  IF (SELECT disposition FROM partner_outbox_lab.partner_commission_reconciliation
      WHERE provider='yookassa' AND payment_id='commission-match') <> 'matched' THEN
    RAISE EXCEPTION 'valid partner commission was not matched';
  END IF;
  IF (SELECT disposition FROM partner_outbox_lab.partner_commission_reconciliation
      WHERE provider='tbank' AND payment_id='commission-missing') <> 'missing_commission' THEN
    RAISE EXCEPTION 'missing partner commission was not detected';
  END IF;
  IF (SELECT disposition FROM partner_outbox_lab.partner_commission_reconciliation
      WHERE provider='yookassa' AND payment_id='commission-mismatch') <> 'commission_payload_mismatch' THEN
    RAISE EXCEPTION 'partner commission amount mismatch was not detected';
  END IF;
  IF (SELECT disposition FROM partner_outbox_lab.partner_commission_reconciliation
      WHERE provider='tbank' AND payment_id='commission-orphan') <> 'orphan_commission' THEN
    RAISE EXCEPTION 'orphan partner commission was not detected';
  END IF;
END;
$commission_reconciliation$;


-- Generation cost attribution lab. Synthetic provider evidence only.
-- Keep customer token price, provider cost and FX conversion as separate facts.
CREATE TABLE partner_outbox_lab.generation_expectations (
  request_id text PRIMARY KEY,
  user_id bigint NOT NULL CHECK (user_id > 0),
  model_key text NOT NULL,
  charged_tokens bigint NOT NULL CHECK (charged_tokens > 0),
  settlement_state text NOT NULL CHECK (settlement_state IN ('succeeded','failed_refunded','pending','unknown'))
);

CREATE TABLE partner_outbox_lab.generation_charge_ledger (
  request_id text NOT NULL,
  user_id bigint NOT NULL CHECK (user_id > 0),
  token_delta bigint NOT NULL CHECK (token_delta <> 0),
  reason text NOT NULL,
  PRIMARY KEY (request_id,reason)
);

-- One request may have multiple provider attempts. Do not treat retries as
-- free: each provider attempt carries its own actual/estimated evidence.
CREATE TABLE partner_outbox_lab.provider_generation_attempts (
  provider_attempt_id text PRIMARY KEY,
  request_id text NOT NULL REFERENCES partner_outbox_lab.generation_expectations(request_id),
  provider text NOT NULL,
  provider_task_id text,
  attempt_state text NOT NULL CHECK (attempt_state IN ('submitted','succeeded','failed','unknown')),
  cost_minor_units bigint CHECK (cost_minor_units IS NULL OR cost_minor_units >= 0),
  currency char(3),
  cost_basis text NOT NULL CHECK (cost_basis IN ('actual','estimated','unknown')),
  CHECK (
    (cost_minor_units IS NULL AND currency IS NULL AND cost_basis='unknown')
    OR (cost_minor_units IS NOT NULL AND currency IS NOT NULL AND cost_basis IN ('actual','estimated'))
  )
);

CREATE INDEX provider_generation_attempts_request_idx
  ON partner_outbox_lab.provider_generation_attempts(request_id);

CREATE VIEW partner_outbox_lab.generation_cost_reconciliation AS
SELECT
  e.request_id,
  e.user_id,
  e.model_key,
  e.charged_tokens,
  count(a.provider_attempt_id) AS provider_attempt_count,
  count(*) FILTER (WHERE a.cost_basis='unknown') AS unknown_cost_attempts,
  count(*) FILTER (WHERE a.cost_basis='estimated') AS estimated_cost_attempts,
  count(*) FILTER (WHERE a.cost_basis='actual') AS actual_cost_attempts,
  CASE
    WHEN count(a.provider_attempt_id)=0 AND e.settlement_state='succeeded' THEN 'missing_provider_attempt'
    WHEN count(*) FILTER (WHERE a.attempt_state='unknown') > 0 THEN 'provider_outcome_unknown'
    WHEN count(*) FILTER (WHERE a.cost_basis='unknown') > 0 THEN 'provider_cost_unknown'
    WHEN count(*) FILTER (WHERE a.cost_basis='estimated') > 0 THEN 'provider_cost_estimated'
    WHEN e.settlement_state='failed_refunded'
      AND NOT EXISTS (
        SELECT 1 FROM partner_outbox_lab.generation_charge_ledger g
        WHERE g.request_id=e.request_id AND g.user_id=e.user_id
          AND g.reason='generation_refund' AND g.token_delta=e.charged_tokens
      ) THEN 'missing_token_refund'
    WHEN e.settlement_state='succeeded'
      AND NOT EXISTS (
        SELECT 1 FROM partner_outbox_lab.generation_charge_ledger g
        WHERE g.request_id=e.request_id AND g.user_id=e.user_id
          AND g.reason='generation_debit' AND g.token_delta=-e.charged_tokens
      ) THEN 'missing_token_debit'
    ELSE 'evidence_complete'
  END AS disposition
FROM partner_outbox_lab.generation_expectations e
LEFT JOIN partner_outbox_lab.provider_generation_attempts a USING (request_id)
GROUP BY e.request_id,e.user_id,e.model_key,e.charged_tokens,e.settlement_state;

INSERT INTO partner_outbox_lab.generation_expectations
  (request_id,user_id,model_key,charged_tokens,settlement_state)
VALUES
  ('gen-success',901,'happywan',12,'succeeded'),
  ('gen-failed',902,'seedance25',8,'failed_refunded'),
  ('gen-retry',903,'kling',15,'succeeded'),
  ('gen-no-cost',904,'topaz',4,'succeeded');

INSERT INTO partner_outbox_lab.generation_charge_ledger
  (request_id,user_id,token_delta,reason)
VALUES
  ('gen-success',901,-12,'generation_debit'),
  ('gen-failed',902,8,'generation_refund'),
  ('gen-retry',903,-15,'generation_debit'),
  ('gen-no-cost',904,-4,'generation_debit');

INSERT INTO partner_outbox_lab.provider_generation_attempts
  (provider_attempt_id,request_id,provider,provider_task_id,attempt_state,cost_minor_units,currency,cost_basis)
VALUES
  ('attempt-success-1','gen-success','kie','task-901','succeeded',125,'USD','actual'),
  ('attempt-failed-1','gen-failed','kie','task-902','failed',25,'USD','actual'),
  ('attempt-retry-1','gen-retry','kling','task-903-a','failed',40,'USD','actual'),
  ('attempt-retry-2','gen-retry','kling','task-903-b','succeeded',70,'USD','actual');

DO $generation_cost_reconciliation$
BEGIN
  IF (SELECT disposition FROM partner_outbox_lab.generation_cost_reconciliation
      WHERE request_id='gen-success') <> 'evidence_complete' THEN
    RAISE EXCEPTION 'successful generation evidence not reconciled';
  END IF;
  IF (SELECT disposition FROM partner_outbox_lab.generation_cost_reconciliation
      WHERE request_id='gen-failed') <> 'evidence_complete' THEN
    RAISE EXCEPTION 'failed generation refund evidence not reconciled';
  END IF;
  IF (SELECT provider_attempt_count FROM partner_outbox_lab.generation_cost_reconciliation
      WHERE request_id='gen-retry') <> 2 THEN
    RAISE EXCEPTION 'provider retry costs were not retained as separate attempts';
  END IF;
  IF (SELECT disposition FROM partner_outbox_lab.generation_cost_reconciliation
      WHERE request_id='gen-no-cost') <> 'missing_provider_attempt' THEN
    RAISE EXCEPTION 'missing provider attempt evidence was not detected';
  END IF;
END;
$generation_cost_reconciliation$;


-- Model-level profitability lab. Monetary facts stay in minor units and are
-- grouped by currency; no implicit FX conversion or token-to-currency guess.
CREATE TABLE partner_outbox_lab.generation_revenue_facts (
  request_id text PRIMARY KEY REFERENCES partner_outbox_lab.generation_expectations(request_id),
  gross_revenue_minor_units bigint NOT NULL CHECK (gross_revenue_minor_units >= 0),
  refund_minor_units bigint NOT NULL CHECK (refund_minor_units >= 0),
  partner_commission_minor_units bigint NOT NULL CHECK (partner_commission_minor_units >= 0),
  currency char(3) NOT NULL,
  CHECK (refund_minor_units <= gross_revenue_minor_units)
);

CREATE VIEW partner_outbox_lab.model_profitability_by_currency AS
WITH provider_costs AS (
  SELECT
    e.model_key,
    a.currency,
    sum(a.cost_minor_units) FILTER (WHERE a.cost_basis='actual')::bigint AS actual_provider_cost_minor_units,
    sum(a.cost_minor_units) FILTER (WHERE a.cost_basis='estimated')::bigint AS estimated_provider_cost_minor_units,
    count(*) FILTER (WHERE a.cost_basis='unknown') AS unknown_cost_attempts,
    count(*) FILTER (WHERE a.cost_basis='estimated') AS estimated_cost_attempts
  FROM partner_outbox_lab.generation_expectations e
  JOIN partner_outbox_lab.provider_generation_attempts a USING (request_id)
  GROUP BY e.model_key,a.currency
),
revenue AS (
  SELECT
    e.model_key,
    r.currency,
    sum(r.gross_revenue_minor_units)::bigint AS gross_revenue_minor_units,
    sum(r.refund_minor_units)::bigint AS refund_minor_units,
    sum(r.partner_commission_minor_units)::bigint AS partner_commission_minor_units,
    count(*) AS monetized_requests
  FROM partner_outbox_lab.generation_expectations e
  JOIN partner_outbox_lab.generation_revenue_facts r USING (request_id)
  GROUP BY e.model_key,r.currency
)
SELECT
  r.model_key,
  r.currency,
  r.gross_revenue_minor_units,
  r.refund_minor_units,
  r.partner_commission_minor_units,
  coalesce(p.actual_provider_cost_minor_units,0) AS actual_provider_cost_minor_units,
  coalesce(p.estimated_provider_cost_minor_units,0) AS estimated_provider_cost_minor_units,
  coalesce(p.unknown_cost_attempts,0) AS unknown_cost_attempts,
  coalesce(p.estimated_cost_attempts,0) AS estimated_cost_attempts,
  (r.gross_revenue_minor_units-r.refund_minor_units-r.partner_commission_minor_units
    -coalesce(p.actual_provider_cost_minor_units,0))::bigint AS provisional_contribution_minor_units,
  r.monetized_requests
FROM revenue r
LEFT JOIN provider_costs p
  ON p.model_key=r.model_key AND p.currency=r.currency;

INSERT INTO partner_outbox_lab.generation_revenue_facts
  (request_id,gross_revenue_minor_units,refund_minor_units,partner_commission_minor_units,currency)
VALUES
  ('gen-success',500,0,50,'USD'),
  ('gen-failed',300,300,0,'USD'),
  ('gen-retry',900,0,90,'USD');

DO $model_profitability$
BEGIN
  IF (SELECT actual_provider_cost_minor_units
      FROM partner_outbox_lab.model_profitability_by_currency
      WHERE model_key='kling' AND currency='USD') <> 110 THEN
    RAISE EXCEPTION 'provider retry costs were not fully included in model profitability';
  END IF;
  IF (SELECT provisional_contribution_minor_units
      FROM partner_outbox_lab.model_profitability_by_currency
      WHERE model_key='kling' AND currency='USD') <> 700 THEN
    RAISE EXCEPTION 'model contribution did not subtract refunds, commission and provider attempts';
  END IF;
  IF (SELECT refund_minor_units
      FROM partner_outbox_lab.model_profitability_by_currency
      WHERE model_key='seedance25' AND currency='USD') <> 300 THEN
    RAISE EXCEPTION 'failed generation refund was not included in profitability';
  END IF;
END;
$model_profitability$;
