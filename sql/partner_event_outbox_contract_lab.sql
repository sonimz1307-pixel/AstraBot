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
  applied_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (provider, payment_id)
);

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

CREATE TABLE partner_outbox_lab.partner_commissions (
  commission_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  provider text NOT NULL,
  source_payment_id text NOT NULL,
  referred_user_id bigint NOT NULL CHECK (referred_user_id > 0),
  commission_amount_kopecks bigint NOT NULL CHECK (commission_amount_kopecks > 0),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (provider, source_payment_id)
);

CREATE OR REPLACE FUNCTION partner_outbox_lab.apply_commission(
  p_provider text, p_source_payment_id text, p_referred_user_id bigint,
  p_commission_amount_kopecks bigint
) RETURNS boolean LANGUAGE plpgsql AS $
DECLARE v_existing partner_outbox_lab.partner_commissions%ROWTYPE;
BEGIN
  INSERT INTO partner_outbox_lab.partner_commissions(
    provider,source_payment_id,referred_user_id,commission_amount_kopecks
  ) VALUES (p_provider,p_source_payment_id,p_referred_user_id,p_commission_amount_kopecks)
  ON CONFLICT (provider,source_payment_id) DO NOTHING;
  IF FOUND THEN RETURN true; END IF;

  SELECT * INTO v_existing FROM partner_outbox_lab.partner_commissions
  WHERE provider=p_provider AND source_payment_id=p_source_payment_id;
  IF v_existing.referred_user_id <> p_referred_user_id
     OR v_existing.commission_amount_kopecks <> p_commission_amount_kopecks THEN
    RAISE EXCEPTION 'commission identity payload conflict';
  END IF;
  RETURN false;
END;
$;

-- Simulates one payment-application transaction: payment, balance ledger and
-- partner outbox are committed together or rolled back together.
CREATE OR REPLACE FUNCTION partner_outbox_lab.apply_payment(
  p_provider text, p_payment_id text, p_user_id bigint,
  p_amount_kopecks bigint, p_tokens bigint, p_referred_user_id bigint,
  p_fail_after_outbox boolean DEFAULT false
) RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE v_existing partner_outbox_lab.payments%ROWTYPE;
BEGIN
  INSERT INTO partner_outbox_lab.payments(provider,payment_id,user_id,amount_kopecks,tokens)
  VALUES (p_provider,p_payment_id,p_user_id,p_amount_kopecks,p_tokens)
  ON CONFLICT (provider,payment_id) DO NOTHING;

  IF NOT FOUND THEN
    SELECT * INTO v_existing FROM partner_outbox_lab.payments
      WHERE provider=p_provider AND payment_id=p_payment_id;
    IF v_existing.user_id <> p_user_id
       OR v_existing.amount_kopecks <> p_amount_kopecks
       OR v_existing.tokens <> p_tokens THEN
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
    AND lease_owner=p_worker AND lease_token=p_lease_token;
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
    AND lease_owner=p_worker AND lease_token=p_lease_token;
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n=1;
END;
$$;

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

-- Commission ledger is the final idempotency boundary, even if delivery repeats.
DO $commission$
BEGIN
  IF NOT partner_outbox_lab.apply_commission('yookassa','yk-1',202,1500) THEN
    RAISE EXCEPTION 'first commission was not applied';
  END IF;
  IF partner_outbox_lab.apply_commission('yookassa','yk-1',202,1500) THEN
    RAISE EXCEPTION 'duplicate commission was applied twice';
  END IF;
  IF (SELECT count(*) FROM partner_outbox_lab.partner_commissions
      WHERE provider='yookassa' AND source_payment_id='yk-1') <> 1 THEN
    RAISE EXCEPTION 'commission idempotency invariant failed';
  END IF;
  BEGIN
    PERFORM partner_outbox_lab.apply_commission('yookassa','yk-1',202,1501);
    RAISE EXCEPTION 'conflicting commission payload was accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM='conflicting commission payload was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'commission identity payload conflict' THEN RAISE; END IF;
  END;
END;
$commission$;

-- Retry exhaustion must move the event to dead-letter, not leave it cycling.
DO $deadletter$
DECLARE c record; attempt_no integer;
BEGIN
  INSERT INTO partner_outbox_lab.partner_event_outbox(
    provider,source_payment_id,referred_user_id,payment_amount_kopecks,purchased_tokens
  ) VALUES ('tbank','tb-dead-letter',505,9000,450);

  FOR attempt_no IN 1..8 LOOP
    SELECT * INTO c FROM partner_outbox_lab.claim_one('retry-worker',60);
    IF c.source_payment_id <> 'tb-dead-letter' THEN
      RAISE EXCEPTION 'unexpected event claimed during dead-letter test';
    END IF;
    IF NOT partner_outbox_lab.schedule_retry(c.event_id,'retry-worker',c.lease_token,'provider_unavailable') THEN
      RAISE EXCEPTION 'valid lease failed to schedule retry %', attempt_no;
    END IF;
    IF attempt_no < 8 THEN
      UPDATE partner_outbox_lab.partner_event_outbox
        SET next_attempt_at=clock_timestamp()-interval '1 second'
        WHERE event_id=c.event_id;
    END IF;
  END LOOP;

  IF NOT EXISTS (
    SELECT 1 FROM partner_outbox_lab.partner_event_outbox
    WHERE provider='tbank' AND source_payment_id='tb-dead-letter'
      AND state='dead_letter' AND attempts=8 AND lease_token IS NULL
  ) THEN
    RAISE EXCEPTION 'retry exhaustion did not produce a clean dead-letter record';
  END IF;
END;
$deadletter$;
