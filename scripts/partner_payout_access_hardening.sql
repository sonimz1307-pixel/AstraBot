BEGIN;
DO $$
DECLARE f record; found_count integer := 0;
BEGIN
 FOR f IN SELECT p.oid AS oid, p.oid::regprocedure AS signature
 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
 WHERE n.nspname='public' AND p.proname IN ('partner_mark_payout_paid','partner_reject_payout')
 LOOP
  found_count := found_count + 1;
  EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC, anon, authenticated', f.signature);
  EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO service_role', f.signature);
  IF has_function_privilege('anon',f.oid,'EXECUTE') OR has_function_privilege('authenticated',f.oid,'EXECUTE') OR NOT has_function_privilege('service_role',f.oid,'EXECUTE') THEN
   RAISE EXCEPTION 'Unexpected payout RPC privileges';
  END IF;
 END LOOP;
 IF found_count <> 2 THEN RAISE EXCEPTION 'Unexpected payout RPC count: %', found_count; END IF;
END $$;
COMMIT;
