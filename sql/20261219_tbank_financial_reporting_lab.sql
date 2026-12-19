-- Disposable reporting contract lab. Synthetic rows only; never run against live data.
DROP SCHEMA IF EXISTS refund_reporting_lab CASCADE;
CREATE SCHEMA refund_reporting_lab;

CREATE TABLE refund_reporting_lab.payments (
  payment_id text PRIMARY KEY,
  gross_kopecks bigint NOT NULL CHECK (gross_kopecks > 0),
  settled boolean NOT NULL
);
CREATE TABLE refund_reporting_lab.refunds (
  provider_event_id text PRIMARY KEY,
  payment_id text NOT NULL REFERENCES refund_reporting_lab.payments(payment_id),
  cumulative_refunded_kopecks bigint NOT NULL CHECK (cumulative_refunded_kopecks >= 0),
  event_type text NOT NULL CHECK (event_type IN ('refund','authorization_reversal')),
  applied boolean NOT NULL
);
CREATE TABLE refund_reporting_lab.partner_commissions (
  commission_id text PRIMARY KEY,
  source_payment_id text NOT NULL REFERENCES refund_reporting_lab.payments(payment_id),
  amount_kopecks bigint NOT NULL CHECK (amount_kopecks >= 0),
  payout_state text NOT NULL CHECK (payout_state IN ('available','reserved','paid','rejected'))
);
CREATE TABLE refund_reporting_lab.reconciliation_cases (
  case_id text PRIMARY KEY,
  payment_id text NOT NULL REFERENCES refund_reporting_lab.payments(payment_id),
  token_disposition text NOT NULL,
  subscription_disposition text NOT NULL,
  partner_disposition text NOT NULL
);

-- Aggregate each payment's latest verified cumulative refund watermark exactly once.
CREATE VIEW refund_reporting_lab.cash_report AS
WITH latest_refund AS (
  SELECT payment_id, max(cumulative_refunded_kopecks) AS refunded_kopecks
  FROM refund_reporting_lab.refunds
  WHERE applied = true AND event_type = 'refund'
  GROUP BY payment_id
)
SELECT
  COALESCE(sum(p.gross_kopecks) FILTER (WHERE p.settled),0)::bigint AS gross_settled_kopecks,
  COALESCE(sum(COALESCE(r.refunded_kopecks,0))
    FILTER (WHERE p.settled),0)::bigint AS verified_refunds_kopecks,
  (COALESCE(sum(p.gross_kopecks) FILTER (WHERE p.settled),0)
   - COALESCE(sum(COALESCE(r.refunded_kopecks,0))
      FILTER (WHERE p.settled),0))::bigint AS net_cash_receipts_kopecks,
  COALESCE(sum(GREATEST(COALESCE(r.refunded_kopecks,0)-p.gross_kopecks,0))
    FILTER (WHERE p.settled),0)::bigint AS refund_overage_kopecks
FROM refund_reporting_lab.payments p
LEFT JOIN latest_refund r USING(payment_id);

-- Partner liabilities remain a separate dimension; not subtracted from cash receipts here.
CREATE VIEW refund_reporting_lab.partner_liability_report AS
SELECT
  COALESCE(sum(amount_kopecks) FILTER (WHERE payout_state='available'),0)::bigint AS available_kopecks,
  COALESCE(sum(amount_kopecks) FILTER (WHERE payout_state='reserved'),0)::bigint AS reserved_kopecks,
  COALESCE(sum(amount_kopecks) FILTER (WHERE payout_state='paid'),0)::bigint AS paid_kopecks
FROM refund_reporting_lab.partner_commissions;

CREATE VIEW refund_reporting_lab.review_report AS
SELECT
  count(*) FILTER (WHERE token_disposition='review_required')::bigint AS token_cases_review,
  count(*) FILTER (WHERE subscription_disposition='review_required')::bigint AS subscription_cases_review,
  count(*) FILTER (WHERE partner_disposition='review_required')::bigint AS partner_cases_review
FROM refund_reporting_lab.reconciliation_cases;

INSERT INTO refund_reporting_lab.payments VALUES
 ('payment-partial',10000,true),
 ('payment-full',12000,true),
 ('payment-open',7000,true),
 ('payment-reversal',5000,false);

-- Partial snapshots are cumulative. The report uses the maximum verified watermark, not sum of snapshots.
INSERT INTO refund_reporting_lab.refunds VALUES
 ('partial-1','payment-partial',2500,'refund',true),
 ('partial-2','payment-partial',6000,'refund',true),
 ('full-1','payment-full',12000,'refund',true),
 ('auth-reversal-1','payment-reversal',5000,'authorization_reversal',true),
 ('unapplied-1','payment-open',3000,'refund',false);

INSERT INTO refund_reporting_lab.partner_commissions VALUES
 ('commission-a','payment-partial',1000,'available'),
 ('commission-b','payment-full',1200,'reserved'),
 ('commission-c','payment-open',700,'paid');

INSERT INTO refund_reporting_lab.reconciliation_cases VALUES
 ('case-a','payment-partial','review_required','adjusted','available'),
 ('case-b','payment-full','adjusted','review_required','review_required');

DO $report_tests$
DECLARE v_gross bigint; v_refunds bigint; v_net bigint;
        v_available bigint; v_reserved bigint; v_paid bigint;
        v_token_review bigint; v_sub_review bigint; v_partner_review bigint;
BEGIN
  SELECT gross_settled_kopecks, verified_refunds_kopecks, net_cash_receipts_kopecks
    INTO v_gross,v_refunds,v_net FROM refund_reporting_lab.cash_report;
  IF v_gross <> 29000 THEN RAISE EXCEPTION 'gross settled mismatch: %',v_gross; END IF;
  IF v_refunds <> 18000 THEN RAISE EXCEPTION 'verified refunds mismatch: %',v_refunds; END IF;
  IF v_net <> 11000 THEN RAISE EXCEPTION 'net cash receipts mismatch: %',v_net; END IF;

  -- Do not silently clamp an over-refund to the original payment amount.
  INSERT INTO refund_reporting_lab.refunds VALUES
    ('over-refund-test','payment-open',8000,'refund',true);
  IF (SELECT refund_overage_kopecks FROM refund_reporting_lab.cash_report) <> 1000 THEN
    RAISE EXCEPTION 'over-refund anomaly was hidden instead of surfaced';
  END IF;
  IF (SELECT net_cash_receipts_kopecks FROM refund_reporting_lab.cash_report) <> 3000 THEN
    RAISE EXCEPTION 'over-refund raw amount was silently capped';
  END IF;
  DELETE FROM refund_reporting_lab.refunds WHERE provider_event_id='over-refund-test';

  -- Replaying the same event cannot change the report due to provider event identity.
  BEGIN
    INSERT INTO refund_reporting_lab.refunds VALUES
      ('partial-2','payment-partial',6000,'refund',true);
    RAISE EXCEPTION 'duplicate provider event unexpectedly inserted';
  EXCEPTION WHEN unique_violation THEN NULL;
  END;
  SELECT gross_settled_kopecks, verified_refunds_kopecks, net_cash_receipts_kopecks
    INTO v_gross,v_refunds,v_net FROM refund_reporting_lab.cash_report;
  IF (v_gross,v_refunds,v_net) <> (29000,18000,11000) THEN
    RAISE EXCEPTION 'duplicate event changed cash report';
  END IF;

  SELECT available_kopecks,reserved_kopecks,paid_kopecks
    INTO v_available,v_reserved,v_paid FROM refund_reporting_lab.partner_liability_report;
  IF (v_available,v_reserved,v_paid) <> (1000,1200,700) THEN
    RAISE EXCEPTION 'partner liability dimensions mismatch';
  END IF;

  SELECT token_cases_review,subscription_cases_review,partner_cases_review
    INTO v_token_review,v_sub_review,v_partner_review FROM refund_reporting_lab.review_report;
  IF (v_token_review,v_sub_review,v_partner_review) <> (1,1,1) THEN
    RAISE EXCEPTION 'review-required cases not surfaced independently';
  END IF;
END;
$report_tests$;

SELECT 'financial reporting reconciliation lab: PASS' AS result;
