-- Run only with psql against a disposable, empty database named
-- nabex_manual_review_test. Roles anon, authenticated and service_role
-- must already exist in the isolated test cluster.
\set ON_ERROR_STOP on
SELECT current_database() = 'nabex_manual_review_test'
       AND (inet_server_addr() IS NULL OR inet_server_addr() <<= '127.0.0.0/8'::inet
            OR inet_server_addr() = '::1'::inet) AS correct_database \gset
\if :correct_database
\else
  \echo 'Refusing to run outside nabex_manual_review_test'
  SELECT 1 / 0;
\endif

CREATE SCHEMA partner_rewards_private;
CREATE TABLE partner_rewards_private.token_purchase_events (
    event_id uuid PRIMARY KEY, provider text NOT NULL, payment_id text NOT NULL
);
CREATE TABLE partner_rewards_private.receipts (commission_id uuid PRIMARY KEY);
CREATE TABLE partner_rewards_private.provider_refund_evidence (
    provider text NOT NULL, payment_id text NOT NULL,
    refund_detected boolean NOT NULL, refunded_amount_kop bigint NOT NULL,
    PRIMARY KEY (provider, payment_id)
);
\ir ../../scripts/partner_token_manual_review_candidate.sql

INSERT INTO partner_rewards_private.token_purchase_events VALUES
    ('00000000-0000-0000-0000-000000000001', 'tbank', 'fixture-1'),
    ('00000000-0000-0000-0000-000000000002', 'yookassa', 'fixture-2');
INSERT INTO partner_rewards_private.receipts VALUES
    ('00000000-0000-0000-0000-000000000001');
INSERT INTO partner_rewards_private.provider_refund_evidence VALUES
    ('tbank', 'fixture-1', true, 0), ('yookassa', 'fixture-2', true, 100);

DO $$
BEGIN
    IF has_function_privilege('anon',
        'public.nabex_record_partner_refund_review(uuid,uuid,bigint,text,text)', 'EXECUTE')
       OR has_function_privilege('authenticated',
        'public.nabex_record_partner_refund_review(uuid,uuid,bigint,text,text)', 'EXECUTE')
       OR NOT has_function_privilege('service_role',
        'public.nabex_record_partner_refund_review(uuid,uuid,bigint,text,text)', 'EXECUTE')
       OR has_table_privilege('service_role',
        'partner_rewards_private.refund_review_decisions', 'INSERT,UPDATE,DELETE') THEN
        RAISE EXCEPTION 'Unexpected review permissions';
    END IF;
END;
$$;

SET ROLE service_role;
SELECT public.nabex_record_partner_refund_review(
    '00000000-0000-0000-0000-000000000101',
    '00000000-0000-0000-0000-000000000001', 42, 'escalate', 'fixture-case');
SELECT public.nabex_record_partner_refund_review(
    '00000000-0000-0000-0000-000000000101',
    '00000000-0000-0000-0000-000000000001', 42, 'escalate', 'fixture-case');
RESET ROLE;

DO $$
BEGIN
    IF (SELECT count(*) FROM partner_rewards_private.refund_review_decisions) <> 1 THEN
        RAISE EXCEPTION 'Duplicate review recorded';
    END IF;
    BEGIN
        PERFORM public.nabex_record_partner_refund_review(
            '00000000-0000-0000-0000-000000000101',
            '00000000-0000-0000-0000-000000000001', 42,
            'reviewed_no_adjustment', 'fixture-case');
        RAISE EXCEPTION 'Conflicting request unexpectedly accepted';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'Review request identity conflict' THEN RAISE; END IF;
    END;
    BEGIN
        PERFORM public.nabex_record_partner_refund_review(
            '00000000-0000-0000-0000-000000000102',
            '00000000-0000-0000-0000-000000000002', 42, 'escalate', 'fixture-case');
        RAISE EXCEPTION 'Missing receipt unexpectedly accepted';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM <> 'Recorded reward and refund evidence required' THEN RAISE; END IF;
    END;
END;
$$;
