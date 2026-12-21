-- Candidate only. Requires the partner token purchase and receipt schema.
-- Records reviewer decisions. Does not adjust balances or clear refund evidence.
BEGIN;

CREATE TABLE partner_rewards_private.refund_review_decisions (
    request_id uuid PRIMARY KEY,
    event_id uuid NOT NULL REFERENCES partner_rewards_private.token_purchase_events(event_id),
    reviewer_id bigint NOT NULL CHECK (reviewer_id > 0),
    decision text NOT NULL CHECK (decision IN ('reviewed_no_adjustment', 'escalate')),
    evidence_reference text NOT NULL CHECK (length(btrim(evidence_reference)) BETWEEN 1 AND 500),
    recorded_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON partner_rewards_private.refund_review_decisions
    FROM PUBLIC, anon, authenticated, service_role;

-- Only a trusted backend may call this function. It must authenticate and
-- authorize the reviewer before passing reviewer_id. No public UI is provided.
CREATE FUNCTION public.nabex_record_partner_refund_review(
    p_request_id uuid, p_event_id uuid, p_reviewer_id bigint,
    p_decision text, p_evidence_reference text
) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    prior partner_rewards_private.refund_review_decisions;
    ref text := btrim(coalesce(p_evidence_reference, ''));
BEGIN
    IF p_request_id IS NULL OR p_event_id IS NULL OR p_reviewer_id IS NULL
       OR p_reviewer_id <= 0 OR p_decision IS NULL
       OR p_decision NOT IN ('reviewed_no_adjustment', 'escalate')
       OR length(ref) NOT BETWEEN 1 AND 500 THEN
        RAISE EXCEPTION 'Invalid review decision';
    END IF;

    -- Require a recorded receipt and observed refund for this event.
    IF NOT EXISTS (
        SELECT 1 FROM partner_rewards_private.token_purchase_events e
        JOIN partner_rewards_private.receipts r ON r.commission_id = e.event_id
        JOIN partner_rewards_private.provider_refund_evidence p
          ON p.provider = e.provider AND p.payment_id = e.payment_id
        WHERE e.event_id = p_event_id
          AND (p.refund_detected IS TRUE OR p.refunded_amount_kop > 0)
    ) THEN
        RAISE EXCEPTION 'Recorded reward and refund evidence required';
    END IF;

    INSERT INTO partner_rewards_private.refund_review_decisions
        (request_id, event_id, reviewer_id, decision, evidence_reference)
    VALUES (p_request_id, p_event_id, p_reviewer_id, p_decision, ref)
    ON CONFLICT (request_id) DO NOTHING;

    SELECT * INTO STRICT prior
      FROM partner_rewards_private.refund_review_decisions
     WHERE request_id = p_request_id;
    IF prior.event_id IS DISTINCT FROM p_event_id
       OR prior.reviewer_id IS DISTINCT FROM p_reviewer_id
       OR prior.decision IS DISTINCT FROM p_decision
       OR prior.evidence_reference IS DISTINCT FROM ref THEN
        RAISE EXCEPTION 'Review request identity conflict';
    END IF;
    RETURN prior.request_id;
END;
$$;
REVOKE ALL ON FUNCTION public.nabex_record_partner_refund_review(uuid,uuid,bigint,text,text)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_record_partner_refund_review(uuid,uuid,bigint,text,text)
    TO service_role;
COMMIT;
