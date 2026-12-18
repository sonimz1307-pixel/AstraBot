-- Reject the same source document bytes being imported under multiple names.
-- Existing duplicates must be reviewed manually before this migration is applied.
BEGIN;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
          FROM nabex_analytics.financial_import_documents
         GROUP BY source_kind, content_sha256
        HAVING count(*) > 1
    ) THEN
        RAISE EXCEPTION
            'duplicate financial import document hashes exist; reconcile staging evidence before applying migration 012';
    END IF;
END;
$$;

CREATE UNIQUE INDEX IF NOT EXISTS financial_import_documents_source_kind_content_sha256_key
    ON nabex_analytics.financial_import_documents (source_kind, content_sha256);

COMMIT;
