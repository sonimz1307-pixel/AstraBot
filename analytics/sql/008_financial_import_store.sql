-- Append-only staging store for normalized provider-cost and payment-fee imports.
-- This migration is preparation only; it is never applied to Supabase automatically.
BEGIN;

CREATE TABLE IF NOT EXISTS nabex_analytics.financial_import_documents (
    document_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_kind text NOT NULL CHECK (source_kind IN ('provider_cost', 'payment_fee')),
    source_document text NOT NULL CHECK (trim(source_document) <> ''),
    content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    imported_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_kind, source_document)
);

CREATE TABLE IF NOT EXISTS nabex_analytics.financial_import_entries (
    entry_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id bigint NOT NULL REFERENCES nabex_analytics.financial_import_documents(document_id),
    source_entry_id text NOT NULL CHECK (trim(source_entry_id) <> ''),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (document_id, source_entry_id)
);

CREATE OR REPLACE FUNCTION nabex_analytics.reject_financial_import_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'financial import evidence is append-only';
END;
$$;

DROP TRIGGER IF EXISTS financial_import_documents_immutable
    ON nabex_analytics.financial_import_documents;
CREATE TRIGGER financial_import_documents_immutable
BEFORE UPDATE OR DELETE ON nabex_analytics.financial_import_documents
FOR EACH ROW EXECUTE FUNCTION nabex_analytics.reject_financial_import_mutation();

DROP TRIGGER IF EXISTS financial_import_entries_immutable
    ON nabex_analytics.financial_import_entries;
CREATE TRIGGER financial_import_entries_immutable
BEFORE UPDATE OR DELETE ON nabex_analytics.financial_import_entries
FOR EACH ROW EXECUTE FUNCTION nabex_analytics.reject_financial_import_mutation();

CREATE OR REPLACE FUNCTION nabex_analytics.persist_financial_import_entry(
    p_source_kind text,
    p_source_document text,
    p_content_sha256 text,
    p_source_entry_id text,
    p_payload jsonb
) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, nabex_analytics
AS $$
DECLARE
    v_document_id bigint;
    v_existing_hash text;
    v_existing_payload jsonb;
    v_inserted boolean := false;
BEGIN
    IF p_source_kind NOT IN ('provider_cost', 'payment_fee')
       OR p_source_document IS NULL OR trim(p_source_document) = ''
       OR p_content_sha256 IS NULL OR p_content_sha256 !~ '^[0-9a-f]{64}$'
       OR p_source_entry_id IS NULL OR trim(p_source_entry_id) = ''
       OR p_payload IS NULL OR jsonb_typeof(p_payload) <> 'object' THEN
        RAISE EXCEPTION 'invalid financial import evidence';
    END IF;

    INSERT INTO nabex_analytics.financial_import_documents
        (source_kind, source_document, content_sha256)
    VALUES (p_source_kind, p_source_document, p_content_sha256)
    ON CONFLICT (source_kind, source_document) DO NOTHING
    RETURNING document_id INTO v_document_id;

    IF v_document_id IS NULL THEN
        SELECT document_id, content_sha256
          INTO v_document_id, v_existing_hash
          FROM nabex_analytics.financial_import_documents
         WHERE source_kind = p_source_kind AND source_document = p_source_document
         FOR SHARE;
        IF v_existing_hash IS DISTINCT FROM p_content_sha256 THEN
            RAISE EXCEPTION 'financial import document content conflicts with stored evidence';
        END IF;
    END IF;

    INSERT INTO nabex_analytics.financial_import_entries
        (document_id, source_entry_id, payload)
    VALUES (v_document_id, p_source_entry_id, p_payload)
    ON CONFLICT (document_id, source_entry_id) DO NOTHING
    RETURNING true INTO v_inserted;

    IF NOT coalesce(v_inserted, false) THEN
        SELECT payload INTO v_existing_payload
          FROM nabex_analytics.financial_import_entries
         WHERE document_id = v_document_id AND source_entry_id = p_source_entry_id;
        IF v_existing_payload IS DISTINCT FROM p_payload THEN
            RAISE EXCEPTION 'financial import entry conflicts with stored evidence';
        END IF;
    END IF;

    RETURN coalesce(v_inserted, false);
END;
$$;

REVOKE ALL ON nabex_analytics.financial_import_documents,
              nabex_analytics.financial_import_entries FROM PUBLIC;
REVOKE ALL ON FUNCTION nabex_analytics.reject_financial_import_mutation() FROM PUBLIC;
REVOKE ALL ON FUNCTION nabex_analytics.persist_financial_import_entry(
    text, text, text, text, jsonb
) FROM PUBLIC;
-- A DBA may grant EXECUTE to a dedicated staging ingestion role after review.
COMMIT;
