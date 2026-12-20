-- Install with psql -1 -v ON_ERROR_STOP=1. Installation does NOT activate token mode.
SET LOCAL lock_timeout='3s';
CREATE TABLE partner_rewards_private.cutover (
 singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
 starts_at timestamptz NOT NULL CHECK (isfinite(starts_at))
);
REVOKE ALL ON partner_rewards_private.cutover FROM PUBLIC, anon, authenticated, service_role;

CREATE FUNCTION partner_rewards_private.check_reward_epoch()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
 boundary timestamptz;
 applied timestamptz;
 source_id text;
 source_provider text;
 canonical text;
 oid_value uuid;
 cash boolean := TG_TABLE_NAME='partner_commissions';
BEGIN
 SELECT starts_at INTO boundary FROM partner_rewards_private.cutover WHERE singleton;
 IF cash AND boundary IS NULL THEN RETURN NEW; END IF;
 IF boundary IS NULL THEN RAISE EXCEPTION 'Token cutover inactive'; END IF;
 IF cash THEN
   source_id := NEW.source_payment_id;
   source_provider := NEW.payment_provider;
 ELSE
   source_id := NEW.payment_id;
   source_provider := NEW.provider;
 END IF;
 IF source_id IS NULL OR source_id='' OR source_id<>btrim(source_id) THEN
   RAISE EXCEPTION 'Invalid reward source';
 END IF;
 IF source_provider='tbank' THEN
   SELECT applied_at,bank_payment_id::text,id INTO STRICT applied,canonical,oid_value
   FROM public.nabex_tbank_orders
   WHERE source_id IN (bank_payment_id::text,id::text,'tb-'||id::text)
     AND state='applied' FOR SHARE;
 ELSIF source_provider='yookassa' THEN
   SELECT applied_at,payment_id::text INTO STRICT applied,canonical
   FROM public.yookassa_payment_intents
   WHERE payment_id::text=source_id AND state='applied' FOR SHARE;
 ELSE
   RAISE EXCEPTION 'Unknown reward provider';
 END IF;
 IF applied IS NULL OR NOT isfinite(applied) OR canonical IS NULL OR btrim(canonical)=''
    OR (cash AND applied>=boundary) OR (NOT cash AND applied<boundary) THEN
   RAISE EXCEPTION 'Payment outside reward epoch';
 END IF;
 IF cash THEN
   IF EXISTS (SELECT FROM partner_rewards_private.token_purchase_events e
              WHERE e.provider=source_provider AND e.payment_id=canonical) THEN
     RAISE EXCEPTION 'Token payment already staged';
   END IF;
 ELSE
   IF canonical<>source_id OR EXISTS (SELECT FROM public.partner_commissions c
       WHERE c.source_payment_id IN (canonical,oid_value::text,'tb-'||oid_value::text)) THEN
     RAISE EXCEPTION 'Invalid or previously rewarded payment';
   END IF;
   IF TG_TABLE_NAME='token_purchase_events' THEN
     IF NEW.order_id IS DISTINCT FROM oid_value THEN RAISE EXCEPTION 'Order mismatch'; END IF;
   ELSE
     UPDATE partner_rewards_private.reviewed_accounts m
     SET expected_count=m.expected_count+1, expected_tenths=m.expected_tenths+NEW.net_paid_tokens
     FROM partner_rewards_private.token_purchase_events e
     WHERE e.event_id=NEW.commission_id AND e.provider=source_provider AND e.payment_id=canonical
       AND e.order_id IS NOT DISTINCT FROM oid_value AND e.partner_id=m.partner_id
       AND e.account_id=m.account_id AND e.account_id=NEW.account_id
       AND e.buyer_id=NEW.buyer_id AND e.paid_tokens=NEW.net_paid_tokens;
     IF NOT FOUND THEN RAISE EXCEPTION 'Missing verified purchase mapping'; END IF;
   END IF;
 END IF;
 RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION partner_rewards_private.check_reward_epoch() FROM PUBLIC,anon,authenticated,service_role;
CREATE TRIGGER reward_cash_epoch BEFORE INSERT ON public.partner_commissions
 FOR EACH ROW EXECUTE FUNCTION partner_rewards_private.check_reward_epoch();
CREATE TRIGGER reward_event_epoch BEFORE INSERT ON partner_rewards_private.token_purchase_events
 FOR EACH ROW EXECUTE FUNCTION partner_rewards_private.check_reward_epoch();
CREATE TRIGGER reward_approval_epoch AFTER INSERT ON partner_rewards_private.approved
 FOR EACH ROW EXECUTE FUNCTION partner_rewards_private.check_reward_epoch();
