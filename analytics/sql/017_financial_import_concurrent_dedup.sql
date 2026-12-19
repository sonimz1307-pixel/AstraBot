-- Make the append-only financial import function safe when the same
-- document is imported concurrently. Handle conflicts on either unique key,
-- then verify that both keys identify the same immutable document.
BEGIN;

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
    v_existing_document text;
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

    -- A document is unique by both logical reference and content digest.
    -- A conflict on either constraint is handled below, not leaked as a
    -- raw unique-violation error during concurrent replay.
    INSERT INTO nabex_analytics.financial_import_documents
        (source_kind, source_document, content_sha256)
    VALUES (p_source_kind, p_source_document, p_content_sha256)
    ON CONFLICT DO NOTHING
    RETURNING document_id INTO v_document_id;

    IF v_document_id IS NULL THEN
        SELECT document_id, content_sha256, source_document
          INTO v_document_id, v_existing_hash, v_existing_document
          FROM nabex_analytics.financial_import_documents
         WHERE source_kind = p_source_kind
           AND (source_document = p_source_document
                OR content_sha256 = p_content_sha256)
         ORDER BY (source_document = p_source_document) DESC
         LIMIT 1
         FOR SHARE;

        IF NOT FOUND THEN
            RAISE EXCEPTION 'financial import document conflict could not be resolved';
        END IF;

        IF v_existing_document IS DISTINCT FROM p_source_document THEN
            RAISE EXCEPTION 'financial import document content already imported under another reference';
        END IF;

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

REVOKE ALL ON FUNCTION nabex_analytics.persist_financial_import_entry(
    text, text, text, text, jsonb
) FROM PUBLIC;

COMMIT;
