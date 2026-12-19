-- Disposable transaction contract lab. Never run against staging or production.
-- Creates and drops only the isolated refund_lab schema in the disposable CI database.
DROP SCHEMA IF EXISTS refund_lab CASCADE;
CREATE SCHEMA refund_lab;

CREATE TABLE refund_lab.orders (
  order_id text PRIMARY KEY,
  original_kopecks bigint NOT NULL CHECK (original_kopecks > 0),
  refunded_kopecks bigint NOT NULL DEFAULT 0
    CHECK (refunded_kopecks >= 0 AND refunded_kopecks <= original_kopecks)
);

CREATE TABLE refund_lab.events (
  provider_event_id text PRIMARY KEY,
  order_id text NOT NULL REFERENCES refund_lab.orders(order_id),
  cumulative_kopecks bigint NOT NULL CHECK (cumulative_kopecks > 0),
  delta_kopecks bigint NOT NULL CHECK (delta_kopecks > 0),
  currency text NOT NULL CHECK (currency = 'RUB')
);

CREATE TABLE refund_lab.ledger (
  ledger_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  order_id text NOT NULL REFERENCES refund_lab.orders(order_id),
  provider_event_id text NOT NULL UNIQUE REFERENCES refund_lab.events(provider_event_id),
  delta_kopecks bigint NOT NULL CHECK (delta_kopecks > 0)
);

CREATE OR REPLACE FUNCTION refund_lab.apply_refund(
  p_order_id text,
  p_event_id text,
  p_cumulative_kopecks bigint,
  p_currency text DEFAULT 'RUB',
  p_fail_after_ledger boolean DEFAULT false
) RETURNS bigint
LANGUAGE plpgsql
AS $$
DECLARE
  v_original bigint;
  v_previous bigint;
  v_delta bigint;
BEGIN
  -- Serialize all refund reconciliation for one original payment.
  SELECT original_kopecks, refunded_kopecks
    INTO v_original, v_previous
    FROM refund_lab.orders
    WHERE order_id = p_order_id
    FOR UPDATE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'unknown order';
  END IF;

  -- Same event identity is idempotent only if its immutable payload matches.
  IF EXISTS (SELECT 1 FROM refund_lab.events WHERE provider_event_id = p_event_id) THEN
    IF EXISTS (
      SELECT 1 FROM refund_lab.events
      WHERE provider_event_id = p_event_id
        AND order_id = p_order_id
        AND cumulative_kopecks = p_cumulative_kopecks
        AND currency = p_currency
    ) THEN
      RETURN 0;
    END IF;
    RAISE EXCEPTION 'provider event identity conflict';
  END IF;

  IF p_currency <> 'RUB' THEN
    RAISE EXCEPTION 'currency mismatch';
  END IF;
  IF p_cumulative_kopecks <= v_previous THEN
    RAISE EXCEPTION 'duplicate or stale cumulative snapshot';
  END IF;
  IF p_cumulative_kopecks > v_original THEN
    RAISE EXCEPTION 'refund exceeds original payment';
  END IF;

  v_delta := p_cumulative_kopecks - v_previous;

  INSERT INTO refund_lab.events(provider_event_id, order_id, cumulative_kopecks, delta_kopecks, currency)
  VALUES (p_event_id, p_order_id, p_cumulative_kopecks, v_delta, p_currency);

  UPDATE refund_lab.orders
    SET refunded_kopecks = p_cumulative_kopecks
    WHERE order_id = p_order_id;

  INSERT INTO refund_lab.ledger(order_id, provider_event_id, delta_kopecks)
  VALUES (p_order_id, p_event_id, v_delta);

  -- Test-only fault injection proves all writes roll back together.
  IF p_fail_after_ledger THEN
    RAISE EXCEPTION 'injected failure after ledger write';
  END IF;

  RETURN v_delta;
END;
$$;

INSERT INTO refund_lab.orders(order_id, original_kopecks)
VALUES ('order-A', 10000), ('order-B', 5000), ('order-C', 10000), ('order-D', 10000);

DO $$
DECLARE v_delta bigint;
BEGIN
  -- First partial refund and idempotent replay.
  v_delta := refund_lab.apply_refund('order-A', 'evt-1', 2500);
  IF v_delta <> 2500 THEN RAISE EXCEPTION 'first delta mismatch'; END IF;
  v_delta := refund_lab.apply_refund('order-A', 'evt-1', 2500);
  IF v_delta <> 0 THEN RAISE EXCEPTION 'duplicate event was not idempotent'; END IF;

  -- Subsequent full refund applies only the new cumulative delta.
  v_delta := refund_lab.apply_refund('order-A', 'evt-2', 10000);
  IF v_delta <> 7500 THEN RAISE EXCEPTION 'second delta mismatch'; END IF;

  IF (SELECT refunded_kopecks FROM refund_lab.orders WHERE order_id='order-A') <> 10000 THEN
    RAISE EXCEPTION 'cumulative refund watermark mismatch';
  END IF;
  IF (SELECT SUM(delta_kopecks) FROM refund_lab.ledger WHERE order_id='order-A') <> 10000 THEN
    RAISE EXCEPTION 'ledger total mismatch';
  END IF;
  IF (SELECT COUNT(*) FROM refund_lab.events WHERE order_id='order-A') <> 2 THEN
    RAISE EXCEPTION 'event count mismatch';
  END IF;
END;
$$;

-- A stale snapshot and conflicting event identity must be rejected.
DO $$
BEGIN
  BEGIN
    PERFORM refund_lab.apply_refund('order-A', 'evt-stale', 2500);
    RAISE EXCEPTION 'stale snapshot unexpectedly accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'stale snapshot unexpectedly accepted' THEN RAISE; END IF;
  END;

  BEGIN
    PERFORM refund_lab.apply_refund('order-A', 'evt-1', 3000);
    RAISE EXCEPTION 'conflicting identity unexpectedly accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'conflicting identity unexpectedly accepted' THEN RAISE; END IF;
  END;
END;
$$;

-- Failure after all writes must roll back event, watermark and ledger.
DO $$
DECLARE v_before bigint;
BEGIN
  SELECT refunded_kopecks INTO v_before FROM refund_lab.orders WHERE order_id='order-B';
  BEGIN
    PERFORM refund_lab.apply_refund('order-B', 'evt-fail', 2000, 'RUB', true);
    RAISE EXCEPTION 'fault injection unexpectedly committed';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'fault injection unexpectedly committed' THEN RAISE; END IF;
  END;

  IF (SELECT refunded_kopecks FROM refund_lab.orders WHERE order_id='order-B') <> v_before THEN
    RAISE EXCEPTION 'order watermark was not rolled back';
  END IF;
  IF EXISTS (SELECT 1 FROM refund_lab.events WHERE provider_event_id='evt-fail') THEN
    RAISE EXCEPTION 'refund event was not rolled back';
  END IF;
  IF EXISTS (SELECT 1 FROM refund_lab.ledger WHERE provider_event_id='evt-fail') THEN
    RAISE EXCEPTION 'ledger row was not rolled back';
  END IF;
END;
$$;

-- Retry the same provider event after a rolled-back attempt: it must apply exactly once.
DO $$
DECLARE v_delta bigint;
BEGIN
  v_delta := refund_lab.apply_refund('order-B', 'evt-fail', 2000);
  IF v_delta <> 2000 THEN
    RAISE EXCEPTION 'retry after rollback did not apply expected delta';
  END IF;
  IF (SELECT COUNT(*) FROM refund_lab.events WHERE provider_event_id='evt-fail') <> 1 THEN
    RAISE EXCEPTION 'retry after rollback did not create exactly one event';
  END IF;
  IF (SELECT COUNT(*) FROM refund_lab.ledger WHERE provider_event_id='evt-fail') <> 1 THEN
    RAISE EXCEPTION 'retry after rollback did not create exactly one ledger row';
  END IF;
END;
$$;

-- Currency mismatch and over-refund attempts must leave the order unchanged.
DO $$
DECLARE v_before bigint;
BEGIN
  SELECT refunded_kopecks INTO v_before FROM refund_lab.orders WHERE order_id='order-B';
  BEGIN
    PERFORM refund_lab.apply_refund('order-B', 'evt-eur', 3000, 'EUR');
    RAISE EXCEPTION 'currency mismatch unexpectedly accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'currency mismatch unexpectedly accepted' THEN RAISE; END IF;
  END;
  BEGIN
    PERFORM refund_lab.apply_refund('order-B', 'evt-over', 6000, 'RUB');
    RAISE EXCEPTION 'over-refund unexpectedly accepted';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM = 'over-refund unexpectedly accepted' THEN RAISE; END IF;
  END;
  IF (SELECT refunded_kopecks FROM refund_lab.orders WHERE order_id='order-B') <> v_before THEN
    RAISE EXCEPTION 'rejected refund attempt changed order watermark';
  END IF;
END;
$$;

SELECT 'refund transaction lab: PASS' AS result;

