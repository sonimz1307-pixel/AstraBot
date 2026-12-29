-- Optional T-Bank integration on staging, after pricing.sql and the T-Bank orders migration.
begin;

alter table public.nabex_tbank_orders add column nbp_1k_pack boolean not null default false;
alter table public.nabex_tbank_orders drop constraint nabex_tbank_orders_tokens_check;
alter table public.nabex_tbank_orders add constraint nabex_tbank_orders_product_check check (
    (not nbp_1k_pack and tokens > 0) or
    (nbp_1k_pack and tokens = 0 and amount_kopecks = 4970 and plan_code is null and duration_days is null)
);

create function public.nabex_apply_nbp_tbank_pack(
    p_order_id uuid, p_terminal_key text, p_bank_payment_id text, p_amount_kopecks bigint,
    p_refunded boolean
) returns jsonb
language plpgsql security invoker set search_path = pg_catalog, public
as $$
declare
    sale public.nabex_tbank_orders%rowtype;
    changed boolean;
begin
    select * into strict sale from public.nabex_tbank_orders where id = p_order_id for update;
    if not sale.nbp_1k_pack or p_refunded is null
        or (sale.terminal_key, sale.bank_payment_id, sale.amount_kopecks)
        is distinct from (p_terminal_key, p_bank_payment_id, p_amount_kopecks) then
        raise exception 'NBP_TBANK_PROOF_MISMATCH';
    end if;

    if p_refunded then
        if sale.state <> 'applied' then
            raise exception 'NBP_TBANK_ORDER_NOT_APPLIED';
        end if;
        changed := public.nabex_nbp_cancel_pack(sale.id, sale.user_id, sale.bank_payment_id, p_amount_kopecks);
    else
        changed := public.nabex_nbp_confirm_pack(sale.id, sale.user_id, sale.bank_payment_id, p_amount_kopecks);
        if changed then
            update public.nabex_tbank_orders
                set state = 'applied', applied_at = now(), next_check_at = null
                where id = sale.id;
        end if;
    end if;

    return jsonb_build_object('ok', true, 'changed', changed);
end;
$$;

revoke all on function public.nabex_apply_nbp_tbank_pack(uuid,text,text,bigint,boolean)
    from public, anon, authenticated;
grant execute on function public.nabex_apply_nbp_tbank_pack(uuid,text,text,bigint,boolean)
    to service_role;

commit;
