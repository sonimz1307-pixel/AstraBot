-- Run on the staging source schema before applying the analytics migrations.
-- Catalog reads only. An empty result means the source tables/columns used by
-- the read-only cash and token adapters have compatible types. Review identity,
-- money semantics, constraints and data completeness separately.
WITH required_columns(table_name, column_name, type_group) AS (
    VALUES
        ('bot_users', 'telegram_user_id', 'integer'),
        ('workspace_accounts', 'id', 'integer'),
        ('workspace_accounts', 'telegram_user_id', 'integer'),
        ('bot_balance_ledger', 'id', 'row_id'),
        ('bot_balance_ledger', 'telegram_user_id', 'integer'),
        ('bot_balance_ledger', 'created_at', 'timestamp'),
        ('bot_balance_ledger', 'delta_tokens', 'integer'),
        ('bot_balance_ledger', 'reason', 'text'),
        ('bot_balance_ledger', 'meta', 'json'),
        ('bot_balance_ledger', 'ref_id', 'reference'),
        ('bot_user_balance', 'telegram_user_id', 'integer'),
        ('bot_user_balance', 'balance_tokens', 'integer'),
        ('free_usage_events', 'id', 'row_id'),
        ('free_usage_events', 'created_at', 'timestamp'),
        ('free_usage_events', 'status', 'text'),
        ('free_usage_events', 'telegram_user_id', 'integer'),
        ('free_usage_events', 'workspace_account_id', 'integer'),
        ('yookassa_payment_intents', 'payment_id', 'text'),
        ('yookassa_payment_intents', 'user_id', 'integer'),
        ('yookassa_payment_intents', 'amount_rub', 'money'),
        ('yookassa_payment_intents', 'state', 'text'),
        ('yookassa_payment_intents', 'provider_status', 'text'),
        ('yookassa_payment_intents', 'metadata', 'json'),
        ('yookassa_payment_intents', 'tokens', 'integer'),
        ('yookassa_payment_intents', 'payment_type', 'text'),
        ('yookassa_refunds', 'payment_id', 'text'),
        ('yookassa_refunds', 'status', 'text'),
        ('nabex_tbank_orders', 'id', 'row_id'),
        ('nabex_tbank_orders', 'state', 'text'),
        ('nabex_tbank_orders', 'applied_at', 'timestamp'),
        ('nabex_tbank_orders', 'user_id', 'integer'),
        ('nabex_tbank_orders', 'tokens', 'integer'),
        ('nabex_tbank_orders', 'plan_code', 'text'),
        ('nabex_tbank_orders', 'amount_kopecks', 'integer'),
        ('nabex_tbank_orders', 'bank_payment_id', 'text')
), expected_types(type_group, allowed_types) AS (
    VALUES
        ('integer', ARRAY['smallint', 'integer', 'bigint']::regtype[]),
        ('row_id', ARRAY['smallint', 'integer', 'bigint', 'uuid']::regtype[]),
        ('timestamp', ARRAY['timestamp with time zone']::regtype[]),
        ('text', ARRAY['text', 'character varying']::regtype[]),
        ('json', ARRAY['json', 'jsonb']::regtype[]),
        ('reference', ARRAY['text', 'character varying', 'uuid']::regtype[]),
        ('money', ARRAY['smallint', 'integer', 'bigint', 'numeric']::regtype[])
), source_columns AS (
    SELECT r.table_name, r.column_name, t.allowed_types,
           c.oid AS table_oid, a.atttypid, a.atttypmod
      FROM required_columns r
      JOIN expected_types t USING (type_group)
      LEFT JOIN pg_catalog.pg_namespace n ON n.nspname = 'public'
      LEFT JOIN pg_catalog.pg_class c ON c.relnamespace = n.oid AND c.relname = r.table_name
                                      AND c.relkind IN ('r', 'p')
      LEFT JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attname = r.column_name
                                          AND a.attnum > 0 AND NOT a.attisdropped
), findings AS (
    SELECT DISTINCT 'MISSING_SOURCE_TABLE' AS finding, table_name,
           NULL::text AS column_name, NULL::text AS expected_type, NULL::text AS actual_type
      FROM source_columns
     WHERE table_oid IS NULL

    UNION ALL
    SELECT CASE WHEN atttypid IS NULL THEN 'MISSING_SOURCE_COLUMN'
                ELSE 'UNEXPECTED_SOURCE_TYPE' END,
           table_name, column_name, array_to_string(allowed_types, ', '),
           pg_catalog.format_type(atttypid, atttypmod)
      FROM source_columns
     WHERE table_oid IS NOT NULL
       AND (atttypid IS NULL OR NOT atttypid = ANY (allowed_types))
)
SELECT finding, table_name, column_name, expected_type, actual_type
  FROM findings
 ORDER BY table_name, column_name;
