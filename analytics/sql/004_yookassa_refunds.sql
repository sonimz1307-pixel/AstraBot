-- YooKassa monetary refund ledger.
-- Preparation only: do NOT apply to Supabase without an explicit approval.
BEGIN;

CREATE TABLE IF NOT EXISTS public.yookassa_refunds (
    id bigserial PRIMARY KEY,
    refund_id text NOT NULL,
    payment_id text NOT NULL,
    shop_account text NOT NULL CHECK (shop_account IN ('legacy', 'new')),
    shop_id text NOT NULL,
    status text NOT NULL CHECK (status IN ('pending', 'succeeded', 'canceled')),
    amount numeric(18, 2) NOT NULL CHECK (amount > 0),
    payment_amount numeric(18, 2) NOT NULL CHECK (payment_amount > 0 AND payment_amount >= amount),
    currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    provider_created_at timestamptz,
    provider_updated_at timestamptz,
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT yookassa_refunds_shop_refund_unique UNIQUE (shop_id, refund_id)
);

CREATE INDEX IF NOT EXISTS yookassa_refunds_payment_idx
    ON public.yookassa_refunds (shop_id, payment_id);

CREATE INDEX IF NOT EXISTS yookassa_refunds_status_idx
    ON public.yookassa_refunds (status, last_seen_at);

ALTER TABLE public.yookassa_refunds ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.yookassa_refunds FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.yookassa_refunds TO service_role;
GRANT USAGE, SELECT ON SEQUENCE public.yookassa_refunds_id_seq TO service_role;


-- Aggregate-only view for financial analytics. It intentionally omits refund IDs,
-- payment IDs and customer identifiers. Grant SELECT only to the audited analytics
-- reader role after staging review.
CREATE SCHEMA IF NOT EXISTS nabex_analytics;
CREATE OR REPLACE VIEW nabex_analytics.daily_cash_refunds AS
SELECT
    (coalesce(provider_created_at, first_seen_at) AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
    shop_account,
    count(*) AS succeeded_refund_count,
    sum(amount) AS cash_refunds_rub
FROM public.yookassa_refunds
WHERE status = 'succeeded' AND currency = 'RUB'
GROUP BY 1, 2;
REVOKE ALL ON nabex_analytics.daily_cash_refunds FROM PUBLIC, anon, authenticated;
-- After creating the dedicated analytics reader role, grant only this aggregate view:
-- GRANT USAGE ON SCHEMA nabex_analytics TO nabex_analytics_reader;
-- GRANT SELECT ON nabex_analytics.daily_cash_refunds TO nabex_analytics_reader;


-- Idempotent upsert. A refund's identity, payment link, shop and amount are
-- immutable; a conflicting provider payload is rejected rather than silently
-- changing the financial record.
CREATE OR REPLACE FUNCTION public.nabex_upsert_yookassa_refund(
    p_refund_id text,
    p_payment_id text,
    p_shop_account text,
    p_shop_id text,
    p_status text,
    p_amount numeric,
    p_payment_amount numeric,
    p_currency text,
    p_provider_created_at timestamptz DEFAULT NULL,
    p_provider_updated_at timestamptz DEFAULT NULL
) RETURNS TABLE (refund_id text, inserted boolean, status text)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    existing public.yookassa_refunds%ROWTYPE;
    inserted_row boolean := false;
BEGIN
    IF coalesce(trim(p_refund_id), '') = ''
       OR coalesce(trim(p_payment_id), '') = ''
       OR coalesce(trim(p_shop_id), '') = ''
       OR p_shop_account NOT IN ('legacy', 'new')
       OR p_status NOT IN ('pending', 'succeeded', 'canceled')
       OR p_amount IS NULL OR p_amount <= 0
       OR p_payment_amount IS NULL OR p_payment_amount <= 0 OR p_payment_amount < p_amount
       OR p_currency !~ '^[A-Z]{3}$' THEN
        RAISE EXCEPTION 'invalid YooKassa refund payload';
    END IF;

    -- Serialize all refunds for one originating payment. This makes the
    -- aggregate cap safe even when different refund IDs arrive concurrently.
    PERFORM pg_advisory_xact_lock(hashtextextended(p_shop_id || ':' || p_payment_id, 0));

    -- Every refund for one payment must agree on the original amount and
    -- currency; otherwise a conflicting payload could raise the cap.
    IF EXISTS (
        SELECT 1
          FROM public.yookassa_refunds r
         WHERE r.shop_id = p_shop_id
           AND r.payment_id = p_payment_id
           AND (r.payment_amount <> p_payment_amount OR r.currency <> p_currency
                OR r.shop_account <> p_shop_account)
    ) THEN
        RAISE EXCEPTION 'conflicting YooKassa originating payment details';
    END IF;

    -- Only succeeded refunds consume the original payment amount. Exclude
    -- this refund ID so retries/upserts do not count the same refund twice.
    IF p_status = 'succeeded' AND (
        SELECT coalesce(sum(r.amount), 0) + p_amount
          FROM public.yookassa_refunds r
         WHERE r.shop_id = p_shop_id
           AND r.payment_id = p_payment_id
           AND r.status = 'succeeded'
           AND r.refund_id <> p_refund_id
    ) > p_payment_amount THEN
        RAISE EXCEPTION 'YooKassa refunds exceed original payment amount';
    END IF;

    INSERT INTO public.yookassa_refunds (
        refund_id, payment_id, shop_account, shop_id, status, amount, payment_amount,
        currency, provider_created_at, provider_updated_at
    ) VALUES (
        p_refund_id, p_payment_id, p_shop_account, p_shop_id, p_status, p_amount, p_payment_amount,
        p_currency, p_provider_created_at, p_provider_updated_at
    )
    ON CONFLICT ON CONSTRAINT yookassa_refunds_shop_refund_unique DO NOTHING
    RETURNING true INTO inserted_row;

    IF coalesce(inserted_row, false) THEN
        RETURN QUERY SELECT p_refund_id, true, p_status;
        RETURN;
    END IF;

    SELECT * INTO existing
      FROM public.yookassa_refunds
     WHERE shop_id = p_shop_id AND yookassa_refunds.refund_id = p_refund_id
     FOR UPDATE;

    IF existing.payment_id <> p_payment_id
       OR existing.shop_account <> p_shop_account
       OR existing.amount <> p_amount
       OR existing.payment_amount <> p_payment_amount
       OR existing.currency <> p_currency THEN
        RAISE EXCEPTION 'conflicting YooKassa refund identity or amount';
    END IF;

    -- Do not downgrade a completed refund if an older webhook arrives later.
    UPDATE public.yookassa_refunds
       SET status = CASE
             WHEN existing.status = 'succeeded' THEN 'succeeded'
             WHEN p_status = 'succeeded' THEN 'succeeded'
             WHEN existing.status = 'canceled' THEN 'canceled'
             WHEN p_status = 'canceled' THEN 'canceled'
             ELSE 'pending'
           END,
           provider_created_at = coalesce(existing.provider_created_at, p_provider_created_at),
           provider_updated_at = greatest(existing.provider_updated_at, p_provider_updated_at),
           last_seen_at = now()
     WHERE id = existing.id;

    RETURN QUERY
      SELECT p_refund_id, false, (
        SELECT yr.status FROM public.yookassa_refunds yr WHERE yr.id = existing.id
      );
END;
$$;

REVOKE ALL ON FUNCTION public.nabex_upsert_yookassa_refund(
    text, text, text, text, text, numeric, numeric, text, timestamptz, timestamptz
) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.nabex_upsert_yookassa_refund(
    text, text, text, text, text, numeric, numeric, text, timestamptz, timestamptz
) TO service_role;

COMMIT;
