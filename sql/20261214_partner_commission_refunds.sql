-- Idempotent partner commission reversals for provider-confirmed cash refunds.
-- PREPARED FOR STAGING REVIEW ONLY. Do not apply to production without separate approval.
BEGIN;

DO $preflight$
BEGIN
    IF to_regclass('public.partner_commissions') IS NULL
       OR to_regclass('public.partner_balances') IS NULL
       OR to_regclass('public.partner_payouts') IS NULL THEN
        RAISE EXCEPTION 'partner refund migration preflight failed: expected partner tables are missing';
    END IF;
    IF to_regprocedure('public.partner_apply_topup_commission(bigint,text,numeric,integer,text,jsonb)') IS NULL THEN
        RAISE EXCEPTION 'partner refund migration preflight failed: existing commission RPC signature differs';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema='public' AND table_name='partner_commissions'
           AND column_name IN ('partner_user_id','source_payment_id','payment_provider',
                               'payment_amount_rub','commission_amount_rub','status')
         GROUP BY table_name
        HAVING count(*) = 6
    ) THEN
        RAISE EXCEPTION 'partner refund migration preflight failed: partner_commissions columns differ';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema='public' AND table_name='partner_balances'
           AND column_name IN ('partner_user_id','earned_total_rub','available_balance_rub',
                               'pending_payout_balance_rub','paid_total_rub')
         GROUP BY table_name
        HAVING count(*) = 5
    ) THEN
        RAISE EXCEPTION 'partner refund migration preflight failed: partner_balances columns differ';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema='public' AND table_name='partner_payouts'
           AND column_name IN ('partner_user_id','status')
         GROUP BY table_name
        HAVING count(*) = 2
    ) THEN
        RAISE EXCEPTION 'partner refund migration preflight failed: partner_payouts columns differ';
    END IF;
END;
$preflight$;

ALTER TABLE public.partner_balances
    ADD COLUMN IF NOT EXISTS reversal_debt_rub numeric(18,2) NOT NULL DEFAULT 0;

ALTER TABLE public.partner_commissions
    ADD COLUMN IF NOT EXISTS refunded_amount_rub numeric(18,2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS reversed_commission_amount_rub numeric(18,2) NOT NULL DEFAULT 0;

DO $constraints$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conrelid = 'public.partner_balances'::regclass
           AND conname = 'partner_balances_reversal_debt_nonnegative'
    ) THEN
        ALTER TABLE public.partner_balances
            ADD CONSTRAINT partner_balances_reversal_debt_nonnegative
            CHECK (reversal_debt_rub >= 0);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conrelid = 'public.partner_commissions'::regclass
           AND conname = 'partner_commissions_refund_amounts_nonnegative'
    ) THEN
        ALTER TABLE public.partner_commissions
            ADD CONSTRAINT partner_commissions_refund_amounts_nonnegative
            CHECK (
                refunded_amount_rub >= 0
                AND reversed_commission_amount_rub >= 0
                AND reversed_commission_amount_rub <= commission_amount_rub
            );
    END IF;
END;
$constraints$;

CREATE TABLE IF NOT EXISTS public.partner_commission_refund_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    payment_provider text NOT NULL CHECK (payment_provider IN ('tbank', 'yookassa')),
    provider_account text NOT NULL CHECK (length(provider_account) BETWEEN 1 AND 128),
    refund_id text NOT NULL CHECK (length(refund_id) BETWEEN 1 AND 255),
    source_payment_id text NOT NULL CHECK (length(source_payment_id) BETWEEN 1 AND 255),
    refund_amount_rub numeric(18,2) NOT NULL CHECK (refund_amount_rub > 0),
    payment_amount_rub numeric(18,2) NOT NULL CHECK (payment_amount_rub > 0 AND payment_amount_rub >= refund_amount_rub),
    currency text NOT NULL CHECK (currency = 'RUB'),
    status text NOT NULL CHECK (status IN ('pending', 'succeeded', 'canceled')),
    commission_reversed_rub numeric(18,2) NOT NULL DEFAULT 0 CHECK (commission_reversed_rub >= 0),
    meta jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT partner_commission_refund_events_provider_refund_key
        UNIQUE (payment_provider, provider_account, refund_id)
);

CREATE INDEX IF NOT EXISTS partner_commission_refund_events_payment_idx
    ON public.partner_commission_refund_events (payment_provider, source_payment_id, status);

CREATE TABLE IF NOT EXISTS public.partner_commission_debt_offsets (
    source_payment_id text PRIMARY KEY,
    partner_user_id bigint NOT NULL,
    offset_amount_rub numeric(18,2) NOT NULL DEFAULT 0 CHECK (offset_amount_rub >= 0),
    reversed_offset_rub numeric(18,2) NOT NULL DEFAULT 0 CHECK (
        reversed_offset_rub >= 0 AND reversed_offset_rub <= offset_amount_rub
    ),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.partner_commission_refund_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.partner_commission_debt_offsets ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.partner_commission_refund_events FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON public.partner_commission_debt_offsets FROM PUBLIC, anon, authenticated, service_role;

-- Apply available funds to an existing refund debt. Used after a payout is rejected,
-- when the rejected amount has returned from pending to available.
CREATE OR REPLACE FUNCTION public.partner_apply_available_refund_debt(p_partner_user_id bigint)
RETURNS numeric
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_balance public.partner_balances%ROWTYPE;
    v_offset numeric(18,2);
BEGIN
    SELECT * INTO v_balance
      FROM public.partner_balances
     WHERE partner_user_id = p_partner_user_id
     FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 0;
    END IF;

    v_offset := LEAST(v_balance.available_balance_rub, v_balance.reversal_debt_rub);
    IF v_offset > 0 THEN
        UPDATE public.partner_balances
           SET available_balance_rub = available_balance_rub - v_offset,
               reversal_debt_rub = reversal_debt_rub - v_offset,
               updated_at = now()
         WHERE partner_user_id = p_partner_user_id;
    END IF;
    RETURN v_offset;
END;
$$;

-- Reconcile all successful refunds for one payment against its single commission row.
-- This function also nets old debt against the still-valid portion of the commission.
CREATE OR REPLACE FUNCTION public.partner_reconcile_payment_refunds(
    p_payment_provider text,
    p_source_payment_id text
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_commission public.partner_commissions%ROWTYPE;
    v_balance public.partner_balances%ROWTYPE;
    v_offset public.partner_commission_debt_offsets%ROWTYPE;
    v_refunded numeric(18,2);
    v_target numeric(18,2);
    v_delta numeric(18,2);
    v_unwind numeric(18,2) := 0;
    v_remaining numeric(18,2) := 0;
    v_deduct numeric(18,2) := 0;
    v_debt_add numeric(18,2) := 0;
    v_available_after numeric(18,2);
    v_debt_after numeric(18,2);
    v_eligible numeric(18,2);
    v_new_offset numeric(18,2) := 0;
BEGIN
    IF coalesce(trim(p_payment_provider), '') = ''
       OR coalesce(trim(p_source_payment_id), '') = '' THEN
        RAISE EXCEPTION 'invalid partner refund reconciliation identity';
    END IF;

    PERFORM pg_advisory_xact_lock(
        hashtextextended('partner-refund:' || p_payment_provider || ':' || p_source_payment_id, 0)
    );

    SELECT * INTO v_commission
      FROM public.partner_commissions
     WHERE payment_provider = p_payment_provider
       AND source_payment_id = p_source_payment_id
     FOR UPDATE;

    IF NOT FOUND THEN
        RETURN jsonb_build_object('ok', true, 'pending_commission', true,
                                  'source_payment_id', p_source_payment_id);
    END IF;

    SELECT coalesce(sum(refund_amount_rub), 0)::numeric(18,2)
      INTO v_refunded
      FROM public.partner_commission_refund_events
     WHERE payment_provider = p_payment_provider
       AND source_payment_id = p_source_payment_id
       AND status = 'succeeded';

    IF v_refunded > v_commission.payment_amount_rub THEN
        RAISE EXCEPTION 'partner refunds exceed original payment amount';
    END IF;

    IF v_commission.payment_amount_rub <= 0 OR v_commission.commission_amount_rub < 0 THEN
        RAISE EXCEPTION 'invalid original partner commission amounts';
    END IF;

    IF v_refunded >= v_commission.payment_amount_rub THEN
        v_target := v_commission.commission_amount_rub;
    ELSE
        v_target := round(v_commission.commission_amount_rub * v_refunded
                          / v_commission.payment_amount_rub, 2);
    END IF;

    v_delta := v_target - v_commission.reversed_commission_amount_rub;
    IF v_delta < 0 THEN
        RAISE EXCEPTION 'partner commission reversal would move backwards';
    END IF;

    INSERT INTO public.partner_commission_debt_offsets (source_payment_id, partner_user_id)
    VALUES (p_source_payment_id, v_commission.partner_user_id)
    ON CONFLICT (source_payment_id) DO NOTHING;

    SELECT * INTO v_offset
      FROM public.partner_commission_debt_offsets
     WHERE source_payment_id = p_source_payment_id
     FOR UPDATE;

    IF v_offset.partner_user_id <> v_commission.partner_user_id THEN
        RAISE EXCEPTION 'partner commission debt offset owner mismatch';
    END IF;

    SELECT * INTO v_balance
      FROM public.partner_balances
     WHERE partner_user_id = v_commission.partner_user_id
     FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'partner balance missing for commission reversal';
    END IF;

    IF v_balance.earned_total_rub < v_delta THEN
        RAISE EXCEPTION 'partner earned total is below the requested reversal';
    END IF;

    IF v_delta > 0 THEN
        -- A previously withheld commission portion is restored to debt if that
        -- same commission is later refunded. The remainder is taken from available funds.
        v_unwind := LEAST(
            GREATEST(0, v_offset.offset_amount_rub - v_offset.reversed_offset_rub),
            v_delta
        );
        v_remaining := v_delta - v_unwind;
        v_deduct := LEAST(v_balance.available_balance_rub, v_remaining);
        v_debt_add := v_unwind + (v_remaining - v_deduct);
    END IF;

    v_available_after := v_balance.available_balance_rub - v_deduct;
    v_debt_after := v_balance.reversal_debt_rub + v_debt_add;
    v_eligible := GREATEST(
        0,
        v_commission.commission_amount_rub - v_target
        - (v_offset.offset_amount_rub - (v_offset.reversed_offset_rub + v_unwind))
    );
    v_new_offset := LEAST(v_available_after, v_debt_after, v_eligible);

    UPDATE public.partner_balances
       SET earned_total_rub = earned_total_rub - v_delta,
           available_balance_rub = v_available_after - v_new_offset,
           reversal_debt_rub = v_debt_after - v_new_offset,
           updated_at = now()
     WHERE partner_user_id = v_commission.partner_user_id;

    UPDATE public.partner_commission_debt_offsets
       SET reversed_offset_rub = reversed_offset_rub + v_unwind,
           offset_amount_rub = offset_amount_rub + v_new_offset,
           updated_at = now()
     WHERE source_payment_id = p_source_payment_id;

    UPDATE public.partner_commissions
       SET refunded_amount_rub = v_refunded,
           reversed_commission_amount_rub = v_target,
           status = CASE
               WHEN v_refunded >= payment_amount_rub THEN 'cancelled'
               ELSE status
           END
     WHERE id = v_commission.id;

    IF v_delta > 0 THEN
        UPDATE public.partner_commission_refund_events
           SET commission_reversed_rub = commission_reversed_rub + v_delta,
               updated_at = now()
         WHERE id = (
             SELECT id
               FROM public.partner_commission_refund_events
              WHERE payment_provider = p_payment_provider
                AND source_payment_id = p_source_payment_id
                AND status = 'succeeded'
              ORDER BY created_at DESC, id DESC
              LIMIT 1
         );
        IF NOT FOUND THEN
            RAISE EXCEPTION 'partner refund event missing during commission reversal';
        END IF;
    END IF;

    RETURN jsonb_build_object(
        'ok', true,
        'pending_commission', false,
        'source_payment_id', p_source_payment_id,
        'partner_user_id', v_commission.partner_user_id,
        'refunded_amount_rub', v_refunded,
        'commission_reversed_rub', v_target,
        'reversed_now_rub', v_delta,
        'debt_added_rub', v_debt_add,
        'debt_offset_now_rub', v_new_offset,
        'reversal_debt_rub', v_debt_after - v_new_offset
    );
END;
$$;

-- Record one YooKassa refund. Identity and money fields are immutable across retries.
CREATE OR REPLACE FUNCTION public.partner_record_payment_refund(
    p_payment_provider text,
    p_provider_account text,
    p_refund_id text,
    p_source_payment_id text,
    p_refund_amount_rub numeric,
    p_payment_amount_rub numeric,
    p_currency text,
    p_status text,
    p_meta jsonb DEFAULT '{}'::jsonb
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_existing public.partner_commission_refund_events%ROWTYPE;
    v_inserted boolean := false;
    v_status text;
    v_prior numeric(18,2);
    v_result jsonb;
BEGIN
    IF p_payment_provider NOT IN ('tbank', 'yookassa')
       OR coalesce(trim(p_provider_account), '') = ''
       OR coalesce(trim(p_refund_id), '') = ''
       OR coalesce(trim(p_source_payment_id), '') = ''
       OR p_refund_amount_rub IS NULL OR p_refund_amount_rub <= 0
       OR p_payment_amount_rub IS NULL OR p_payment_amount_rub <= 0
       OR p_refund_amount_rub > p_payment_amount_rub
       OR upper(coalesce(p_currency, '')) <> 'RUB'
       OR p_status NOT IN ('pending', 'succeeded', 'canceled') THEN
        RAISE EXCEPTION 'invalid partner payment refund payload';
    END IF;

    PERFORM pg_advisory_xact_lock(
        hashtextextended('partner-refund:' || p_payment_provider || ':' || p_source_payment_id, 0)
    );

    SELECT * INTO v_existing
      FROM public.partner_commission_refund_events
     WHERE payment_provider = p_payment_provider
       AND provider_account = p_provider_account
       AND refund_id = p_refund_id
     FOR UPDATE;

    IF FOUND THEN
        IF v_existing.source_payment_id <> p_source_payment_id
           OR v_existing.refund_amount_rub <> p_refund_amount_rub
           OR v_existing.payment_amount_rub <> p_payment_amount_rub
           OR v_existing.currency <> upper(p_currency) THEN
            RAISE EXCEPTION 'conflicting partner refund identity or amount';
        END IF;
        v_status := CASE
            WHEN v_existing.status = 'succeeded' THEN 'succeeded'
            WHEN p_status = 'succeeded' THEN 'succeeded'
            WHEN v_existing.status = 'canceled' THEN 'canceled'
            WHEN p_status = 'canceled' THEN 'canceled'
            ELSE 'pending'
        END;
        UPDATE public.partner_commission_refund_events
           SET status = v_status,
               meta = coalesce(v_existing.meta, '{}'::jsonb) || coalesce(p_meta, '{}'::jsonb),
               updated_at = now()
         WHERE id = v_existing.id;
    ELSE
        SELECT coalesce(sum(refund_amount_rub), 0)::numeric(18,2)
          INTO v_prior
          FROM public.partner_commission_refund_events
         WHERE payment_provider = p_payment_provider
           AND source_payment_id = p_source_payment_id
           AND status = 'succeeded';

        IF p_status = 'succeeded' AND v_prior + p_refund_amount_rub > p_payment_amount_rub THEN
            RAISE EXCEPTION 'partner refunds exceed original payment amount';
        END IF;

        INSERT INTO public.partner_commission_refund_events (
            payment_provider, provider_account, refund_id, source_payment_id,
            refund_amount_rub, payment_amount_rub, currency, status, meta
        ) VALUES (
            p_payment_provider, p_provider_account, p_refund_id, p_source_payment_id,
            p_refund_amount_rub, p_payment_amount_rub, upper(p_currency), p_status,
            coalesce(p_meta, '{}'::jsonb)
        )
        RETURNING true INTO v_inserted;
        v_status := p_status;
    END IF;

    IF v_status = 'succeeded' THEN
        v_result := public.partner_reconcile_payment_refunds(p_payment_provider, p_source_payment_id);
    ELSE
        v_result := jsonb_build_object('ok', true, 'pending_commission', true);
    END IF;

    RETURN v_result || jsonb_build_object(
        'refund_id', p_refund_id, 'status', v_status, 'inserted', coalesce(v_inserted, false)
    );
END;
$$;

-- T-Bank GetState provides a cumulative remaining payment amount after partial refunds.
-- Persist each newly observed cumulative refund snapshot as a stable idempotent delta.
CREATE OR REPLACE FUNCTION public.partner_record_payment_refund_snapshot(
    p_provider_account text,
    p_snapshot_id text,
    p_source_payment_id text,
    p_cumulative_refunded_amount_rub numeric,
    p_payment_amount_rub numeric,
    p_currency text DEFAULT 'RUB',
    p_meta jsonb DEFAULT '{}'::jsonb
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_existing public.partner_commission_refund_events%ROWTYPE;
    v_prior numeric(18,2);
    v_delta numeric(18,2);
    v_result jsonb;
BEGIN
    IF coalesce(trim(p_provider_account), '') = ''
       OR coalesce(trim(p_snapshot_id), '') = ''
       OR coalesce(trim(p_source_payment_id), '') = ''
       OR p_cumulative_refunded_amount_rub IS NULL OR p_cumulative_refunded_amount_rub <= 0
       OR p_payment_amount_rub IS NULL OR p_payment_amount_rub <= 0
       OR p_cumulative_refunded_amount_rub > p_payment_amount_rub
       OR upper(coalesce(p_currency, '')) <> 'RUB' THEN
        RAISE EXCEPTION 'invalid T-Bank cumulative refund snapshot';
    END IF;

    PERFORM pg_advisory_xact_lock(
        hashtextextended('partner-refund:tbank:' || p_source_payment_id, 0)
    );

    SELECT * INTO v_existing
      FROM public.partner_commission_refund_events
     WHERE payment_provider = 'tbank'
       AND provider_account = p_provider_account
       AND refund_id = p_snapshot_id
     FOR UPDATE;

    IF FOUND THEN
        IF v_existing.source_payment_id <> p_source_payment_id
           OR v_existing.payment_amount_rub <> p_payment_amount_rub
           OR v_existing.currency <> upper(p_currency)
           OR coalesce(nullif(v_existing.meta->>'cumulative_refunded_amount_rub', '')::numeric, -1) <>
              p_cumulative_refunded_amount_rub THEN
            RAISE EXCEPTION 'conflicting T-Bank refund snapshot identity';
        END IF;
        v_result := public.partner_reconcile_payment_refunds('tbank', p_source_payment_id);
        RETURN v_result || jsonb_build_object('snapshot_id', p_snapshot_id, 'inserted', false);
    END IF;

    SELECT coalesce(sum(refund_amount_rub), 0)::numeric(18,2)
      INTO v_prior
      FROM public.partner_commission_refund_events
     WHERE payment_provider = 'tbank'
       AND source_payment_id = p_source_payment_id
       AND status = 'succeeded';

    IF p_cumulative_refunded_amount_rub < v_prior THEN
        RAISE EXCEPTION 'stale T-Bank refund snapshot';
    END IF;

    v_delta := p_cumulative_refunded_amount_rub - v_prior;
    IF v_delta = 0 THEN
        v_result := public.partner_reconcile_payment_refunds('tbank', p_source_payment_id);
        RETURN v_result || jsonb_build_object('snapshot_id', p_snapshot_id, 'inserted', false);
    END IF;

    INSERT INTO public.partner_commission_refund_events (
        payment_provider, provider_account, refund_id, source_payment_id,
        refund_amount_rub, payment_amount_rub, currency, status, meta
    ) VALUES (
        'tbank', p_provider_account, p_snapshot_id, p_source_payment_id,
        v_delta, p_payment_amount_rub, 'RUB', 'succeeded',
        coalesce(p_meta, '{}'::jsonb) ||
        jsonb_build_object('cumulative_refunded_amount_rub', p_cumulative_refunded_amount_rub)
    );

    v_result := public.partner_reconcile_payment_refunds('tbank', p_source_payment_id);
    RETURN v_result || jsonb_build_object(
        'snapshot_id', p_snapshot_id, 'inserted', true, 'refund_delta_rub', v_delta
    );
END;
$$;

-- New wrapper preserves the existing commission calculation and idempotency RPC.
-- It adds debt netting and processes refunds that arrived before their commission event.
CREATE OR REPLACE FUNCTION public.partner_apply_topup_commission_v2(
    p_referred_user_id bigint,
    p_source_payment_id text,
    p_payment_amount_rub numeric,
    p_purchased_tokens integer,
    p_payment_provider text,
    p_meta jsonb DEFAULT '{}'::jsonb
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_result jsonb;
    v_refund_result jsonb;
BEGIN
    v_result := public.partner_apply_topup_commission(
        p_referred_user_id, p_source_payment_id, p_payment_amount_rub,
        p_purchased_tokens, p_payment_provider, coalesce(p_meta, '{}'::jsonb)
    );

    IF v_result IS NULL OR jsonb_typeof(v_result) <> 'object' THEN
        RAISE EXCEPTION 'existing partner commission RPC returned an invalid result';
    END IF;
    IF v_result->>'ok' IS DISTINCT FROM 'true' THEN
        RETURN v_result;
    END IF;

    v_refund_result := public.partner_reconcile_payment_refunds(
        p_payment_provider, p_source_payment_id
    );

    RETURN v_result || jsonb_build_object('refund_accounting', v_refund_result);
END;
$$;

-- Prevent new payouts and paid transitions while the partner has unrecovered refund debt.
CREATE OR REPLACE FUNCTION public.partner_guard_payout_refund_debt()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_debt numeric(18,2);
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT coalesce(reversal_debt_rub, 0)
          INTO v_debt
          FROM public.partner_balances
         WHERE partner_user_id = NEW.partner_user_id
         FOR UPDATE;
    ELSIF TG_OP = 'UPDATE' AND NEW.status = 'paid' AND OLD.status IS DISTINCT FROM NEW.status THEN
        SELECT coalesce(reversal_debt_rub, 0)
          INTO v_debt
          FROM public.partner_balances
         WHERE partner_user_id = NEW.partner_user_id
         FOR UPDATE;
    ELSE
        RETURN NEW;
    END IF;

    IF coalesce(v_debt, 0) > 0 THEN
        RAISE EXCEPTION 'partner_refund_debt_unsettled';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.partner_apply_refund_debt_after_payout_reject()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF OLD.status IN ('pending', 'processing') AND NEW.status = 'rejected' THEN
        PERFORM public.partner_apply_available_refund_debt(NEW.partner_user_id);
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS partner_payouts_guard_refund_debt ON public.partner_payouts;
CREATE TRIGGER partner_payouts_guard_refund_debt
    BEFORE INSERT OR UPDATE OF status ON public.partner_payouts
    FOR EACH ROW
    EXECUTE FUNCTION public.partner_guard_payout_refund_debt();

DROP TRIGGER IF EXISTS partner_payouts_apply_refund_debt_after_reject ON public.partner_payouts;
CREATE TRIGGER partner_payouts_apply_refund_debt_after_reject
    AFTER UPDATE OF status ON public.partner_payouts
    FOR EACH ROW
    WHEN (OLD.status IN ('pending', 'processing') AND NEW.status = 'rejected')
    EXECUTE FUNCTION public.partner_apply_refund_debt_after_payout_reject();

REVOKE ALL ON FUNCTION public.partner_apply_available_refund_debt(bigint) FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.partner_reconcile_payment_refunds(text,text) FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.partner_guard_payout_refund_debt() FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.partner_apply_refund_debt_after_payout_reject() FROM PUBLIC, anon, authenticated, service_role;

REVOKE ALL ON FUNCTION public.partner_record_payment_refund(text,text,text,text,numeric,numeric,text,text,jsonb)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.partner_record_payment_refund(text,text,text,text,numeric,numeric,text,text,jsonb)
    TO service_role;

REVOKE ALL ON FUNCTION public.partner_record_payment_refund_snapshot(text,text,text,numeric,numeric,text,jsonb)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.partner_record_payment_refund_snapshot(text,text,text,numeric,numeric,text,jsonb)
    TO service_role;

REVOKE ALL ON FUNCTION public.partner_apply_topup_commission_v2(bigint,text,numeric,integer,text,jsonb)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.partner_apply_topup_commission_v2(bigint,text,numeric,integer,text,jsonb)
    TO service_role;

NOTIFY pgrst, 'reload schema';
COMMIT;
