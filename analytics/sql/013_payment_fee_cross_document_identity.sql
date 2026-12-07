-- Enforce YooKassa fee identity across separately named import documents.
-- Fee IDs are scoped to the originating shop account; provider invoice rows are unaffected.
BEGIN;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
          FROM nabex_analytics.financial_import_entries
         WHERE payload ? 'shop_account' AND payload ? 'fee_id'
         GROUP BY payload->>'shop_account', payload->>'fee_id'
        HAVING count(*) > 1
    ) THEN
        RAISE EXCEPTION
            'duplicate payment fee identities exist across imported documents; reconcile staging evidence before applying migration 013';
    END IF;
END;
$$;

CREATE UNIQUE INDEX IF NOT EXISTS financial_import_entries_payment_fee_identity_key
    ON nabex_analytics.financial_import_entries ((payload->>'shop_account'), (payload->>'fee_id'))
    WHERE payload ? 'shop_account' AND payload ? 'fee_id';

COMMIT;
