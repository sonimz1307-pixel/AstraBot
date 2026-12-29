"""Offline only. Uses a disposable local PostgreSQL DSN or optional pgserver; never reads production."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import os
import socket
import subprocess
import psycopg
from psycopg.conninfo import conninfo_to_dict

FIXTURE = """
CREATE TABLE public.bot_balance_ledger(
    id uuid primary key, telegram_user_id bigint, delta_tokens integer,
    reason text, ref_id uuid
);
CREATE TABLE wallet(uid bigint primary key, balance bigint);
CREATE FUNCTION public.nabex_balance_change(p_user_id bigint, p_delta integer,
    p_reason text, p_ref_id uuid, p_meta jsonb, p_ledger_id uuid)
RETURNS jsonb LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO public.wallet VALUES(p_user_id,p_delta)
        ON CONFLICT(uid) DO UPDATE SET balance=wallet.balance+excluded.balance;
    IF current_setting('fixture.fail',true) IS DISTINCT FROM 'missing' THEN
        INSERT INTO public.bot_balance_ledger VALUES(p_ledger_id,p_user_id,p_delta,p_reason,p_ref_id);
    END IF;
    RETURN jsonb_build_object('ok',coalesce(current_setting('fixture.fail',true),'') <> 'reject',
                              'ledger_id',p_ledger_id);
END $$;
"""


def check_verified(db):
    db.execute("""
        CREATE TABLE partner_referrals(partner_user_id bigint,referred_user_id bigint);
        INSERT INTO partner_referrals VALUES (41,42);
        CREATE TABLE partner_commissions(id uuid,partner_user_id bigint,referred_user_id bigint,
            payment_provider text,source_payment_id text,payment_amount_rub numeric,
            purchased_tokens integer,status text,commission_amount_rub numeric);
        CREATE TABLE nabex_tbank_orders(id uuid,user_id bigint,bank_payment_id text,state text,plan_code text,
            amount_kopecks bigint,tokens integer);
        CREATE TABLE yookassa_payment_intents(payment_id text,user_id bigint,state text,
            provider_status text,payment_type text,plan_code text,amount_rub numeric,tokens integer);
    """)
    db.execute("""
        DO $roles$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN
                EXECUTE 'CREATE ROLE anon';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN
                EXECUTE 'CREATE ROLE authenticated';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='service_role') THEN
                EXECUTE 'CREATE ROLE service_role';
            END IF;
        END
        $roles$;
    """)
    db.execute(Path(__file__).with_name("partner_verified_purchase.sql").read_text())
    for provider in ("tbank", "yookassa"):
        cid = uuid4()
        order_id = uuid4() if provider == "tbank" else None
        payment_id = f"tb-payment-{uuid4().hex}" if provider == "tbank" else f"yk-payment-{uuid4().hex}"
        source = ("tb-" + str(order_id)) if provider == "tbank" else payment_id
        db.execute("""INSERT INTO partner_rewards_private.settlement VALUES
            (%s,%s,%s,%s,41,42,61,62,12345,105,50,0,true,'confirmed',%s)""",
            (cid, provider, payment_id, order_id, uuid4()))
        db.execute("""INSERT INTO partner_commissions VALUES
            (%s,41,42,%s,%s,123.45,155,'confirmed',12.35)""", (cid, provider, source))
        if provider == "tbank":
            db.execute("INSERT INTO nabex_tbank_orders VALUES (%s,42,%s,'applied',NULL,12345,155)", (order_id, payment_id))
            changes = ["UPDATE nabex_tbank_orders SET plan_code='monthly'",
                       "UPDATE nabex_tbank_orders SET amount_kopecks=12344"]
        else:
            db.execute("""INSERT INTO yookassa_payment_intents VALUES
                (%s,42,'applied','succeeded','topup',NULL,123.45,155)""", (payment_id,))
            changes = ["UPDATE yookassa_payment_intents SET payment_type='subscription'",
                       "UPDATE yookassa_payment_intents SET provider_status='refunded'"]
        db.execute(
            """INSERT INTO partner_rewards_private.provider_refund_evidence
               (provider,payment_id,provider_status,currency,gross_amount_kop,
                refunded_amount_kop,verified_at,provider_updated_at)
               VALUES (%s,%s,%s,'RUB',12345,0,now(),now())""",
            (provider, payment_id, "CONFIRMED" if provider == "tbank" else "succeeded"),
        )
        evidence_changes = [
            "UPDATE partner_rewards_private.provider_refund_evidence SET provider_status='refunded'",
            "UPDATE partner_rewards_private.provider_refund_evidence SET refunded_amount_kop=1",
            "UPDATE partner_rewards_private.provider_refund_evidence SET gross_amount_kop=12344",
            "UPDATE partner_rewards_private.provider_refund_evidence SET verified_at=now()-interval '6 minutes'",
            "UPDATE partner_rewards_private.provider_refund_evidence SET verified_at=now()+interval '1 minute'",
        ]
        query = "SELECT * FROM partner_rewards_private.credit_verified(%s)"
        for mutation in changes + evidence_changes + [
            "UPDATE partner_rewards_private.settlement SET cash_excluded=false",
            "UPDATE partner_rewards_private.settlement SET refund_kop=1",
            "UPDATE partner_referrals SET partner_user_id=40",
            "UPDATE partner_commissions SET purchased_tokens=156",
            "UPDATE partner_commissions SET status='cancelled'",
            "INSERT INTO partner_commissions SELECT gen_random_uuid(),43,42,payment_provider,"
            "source_payment_id,123.45,155,'confirmed',12.35 FROM partner_commissions",
        ]:
            try:
                with db.transaction():
                    db.execute(mutation)
                    db.execute(query, (cid,))
            except (psycopg.errors.NoDataFound, psycopg.errors.RaiseException):
                pass
            else:
                raise AssertionError(mutation)
        receipt = db.execute(query, (cid,)).fetchone()
        assert receipt == db.execute(query, (cid,)).fetchone()
        assert receipt[1] == (10 if provider == "tbank" else 11)
    assert db.execute("SELECT balance FROM wallet WHERE uid=61").fetchone() == (21,)
    assert db.execute("SELECT count(*) FROM public.bot_balance_ledger WHERE telegram_user_id=61").fetchone() == (2,)
    print("PASS both providers, bonus exclusion, replay, 13 rejected cases per provider")


def check_summary(db):
    db.execute("""
        DO $roles$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN
                EXECUTE 'CREATE ROLE anon';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN
                EXECUTE 'CREATE ROLE authenticated';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='service_role') THEN
                EXECUTE 'CREATE ROLE service_role';
            END IF;
        END
        $roles$;
        CREATE TABLE public.partner_payouts(partner_user_id bigint,status text);
        CREATE TABLE public.workspace_accounts(id bigint, telegram_user_id bigint);
        INSERT INTO public.workspace_accounts VALUES(41,81);
    """)
    db.execute(Path(__file__).with_name("partner_reward_summary.sql").read_text())

    def summary(channel="workspace", uid=41):
        return db.execute("SELECT public.nabex_partner_reward_summary(%s,%s)", (channel, uid)).fetchone()[0]

    pending = {"status": "review"}
    assert summary() == pending
    db.execute("INSERT INTO partner_rewards_private.reviewed_accounts VALUES (41,61,81,2,210,now())")
    db.execute("SET ROLE service_role")
    expected = dict(status="ready", credited_tokens=21, earned_tokens=21, carry_tenths=0)
    assert summary() == summary("telegram", 81) == expected
    assert summary("telegram", 41) == summary("workspace", 81) == pending
    db.execute("RESET ROLE")
    for role in ("anon", "authenticated"):
        db.execute("SET ROLE " + role)
        try:
            summary()
        except psycopg.errors.InsufficientPrivilege:
            pass
        else:
            raise AssertionError("unapproved access")
        finally:
            db.execute("RESET ROLE")
    for change in (
        "DELETE FROM public.bot_balance_ledger WHERE telegram_user_id=61",
        "UPDATE partner_rewards_private.reviewed_accounts SET expected_count=3",
        "UPDATE partner_rewards_private.carry SET tenths=1 WHERE account_id=61",
        "UPDATE partner_rewards_private.settlement SET refund_kop=1",
        "UPDATE public.partner_commissions SET status='cancelled'",
        "INSERT INTO public.partner_payouts VALUES (41,'processing')",
    ):
        with db.transaction(force_rollback=True):
            db.execute(change)
            assert summary() == summary("telegram",81) == pending, change
    db.execute("DELETE FROM public.workspace_accounts")
    assert summary("telegram",81) == pending
    print("PASS site and Telegram totals, restricted access, incomplete ledger and unlink")



def check_settlement_prepare(db):
    # This gate is exercised only against the disposable PostgreSQL fixture.
    db.execute(Path(__file__).with_name("partner_settlement_prepare.sql").read_text())
    db.execute("""
        CREATE TABLE public.partner_balances(
            partner_user_id bigint, available_balance_rub numeric,
            pending_payout_balance_rub numeric, earned_total_rub numeric,
            paid_total_rub numeric
        );
        INSERT INTO public.partner_balances
            (partner_user_id,available_balance_rub,pending_payout_balance_rub,earned_total_rub,paid_total_rub)
        VALUES (41,0,0,0,0);
    """)

    def stage(provider, *, reviewed=True, refund=0, payout=False, cash_balance=0):
        cid = uuid4()
        order_id = uuid4() if provider == "tbank" else None
        payment_id = f"tb-{uuid4()}" if provider == "tbank" else f"yk-{uuid4().hex}"
        external_id = str(100000000 + (uuid4().int % 899999999)) if provider == "tbank" else payment_id
        source = payment_id if provider == "yookassa" else f"tb-{order_id}"
        db.execute("""INSERT INTO public.partner_commissions
            (id,partner_user_id,referred_user_id,payment_provider,source_payment_id,
             payment_amount_rub,purchased_tokens,status,commission_amount_rub)
            VALUES (%s,41,42,%s,%s,123.45,155,'confirmed',12.35)""",
            (cid, provider, source))
        if provider == "tbank":
            db.execute("""INSERT INTO public.nabex_tbank_orders
                (id,user_id,bank_payment_id,state,plan_code,amount_kopecks,tokens)
                VALUES (%s,42,%s,'applied',NULL,12345,155)""", (order_id, external_id))
        else:
            db.execute("""INSERT INTO public.yookassa_payment_intents
                (payment_id,user_id,state,provider_status,payment_type,plan_code,amount_rub,tokens)
                VALUES (%s,42,'applied','succeeded','topup',NULL,123.45,155)""", (external_id,))
        db.execute("""INSERT INTO partner_rewards_private.provider_refund_evidence
            (provider,payment_id,provider_status,currency,gross_amount_kop,
             refunded_amount_kop,verified_at,provider_updated_at)
            VALUES (%s,%s,%s,'RUB',12345,%s,now(),now())""",
            (provider, external_id, "CONFIRMED" if provider == "tbank" else "succeeded", refund))
        if reviewed:
            db.execute("""INSERT INTO partner_rewards_private.cash_exclusion_reviews
                VALUES (%s,41,999,'manual-review-fixture',now())""", (cid,))
        if payout:
            db.execute("INSERT INTO public.partner_payouts VALUES (41,'paid')")
        if cash_balance:
            db.execute("UPDATE public.partner_balances SET available_balance_rub=%s WHERE partner_user_id=41",
                       (cash_balance,))
        return cid, order_id, external_id

    # No manual cash-exclusion attestation: do not create a settlement.
    cid, _, _ = stage("tbank", reviewed=False)
    result = db.execute("SELECT public.nabex_prepare_partner_token_settlement(%s)", (cid,)).fetchone()[0]
    assert result == {"status": "review_required", "reason": "cash_exclusion_not_reviewed"}
    assert db.execute("SELECT count(*) FROM partner_rewards_private.settlement WHERE commission_id=%s",
                      (cid,)).fetchone()[0] == 0

    # Both providers: only reviewed identity, cleared cash position, exact top-up
    # intent and fresh no-refund provider evidence can create a settlement.
    for provider in ("tbank", "yookassa"):
        cid, _, _ = stage(provider)
        result = db.execute("SELECT public.nabex_prepare_partner_token_settlement(%s)", (cid,)).fetchone()[0]
        assert result["status"] == "prepared", result
        row = db.execute("""SELECT provider,payment_id,partner_id,referred_id,account_id,buyer_id,
            paid_tokens,bonus_tokens,cash_excluded FROM partner_rewards_private.settlement
            WHERE commission_id=%s""", (cid,)).fetchone()
        assert row[0] == provider and row[2:] == (41,42,61,42,155,0,True), row
        replay = db.execute("SELECT public.nabex_prepare_partner_token_settlement(%s)", (cid,)).fetchone()[0]
        assert replay == {"status": "already_prepared", "commission_id": str(cid)}

        # Exercise the same public service-role bridge used by the runtime adapter.
        # Evidence was refreshed by the fixture immediately before this call.
        credited = db.execute(
            "SELECT public.nabex_credit_verified_partner_reward(%s)", (cid,)
        ).fetchone()[0]
        assert credited["ok"] is True and credited["commission_id"] == str(cid), credited
        assert type(credited["credited_tokens"]) is int and credited["credited_tokens"] >= 0
        credited_replay = db.execute(
            "SELECT public.nabex_credit_verified_partner_reward(%s)", (cid,)
        ).fetchone()[0]
        assert credited_replay == credited, credited_replay
        assert db.execute(
            "SELECT count(*) FROM partner_rewards_private.receipts WHERE commission_id=%s",
            (cid,),
        ).fetchone()[0] == 1

    # Existing payout history cannot be allocated to a specific commission in
    # the legacy schema; fail closed rather than guessing.
    payout_id, _, _ = stage("yookassa", payout=True)
    result = db.execute("SELECT public.nabex_prepare_partner_token_settlement(%s)", (payout_id,)).fetchone()[0]
    assert result == {"status": "review_required", "reason": "payout_history_requires_allocation_review"}
    db.execute("DELETE FROM public.partner_payouts")

    # A non-zero cash balance also blocks preparation.
    balance_id, _, _ = stage("tbank", cash_balance=1)
    result = db.execute("SELECT public.nabex_prepare_partner_token_settlement(%s)", (balance_id,)).fetchone()[0]
    assert result == {"status": "review_required", "reason": "cash_balance_not_cleared"}
    db.execute("UPDATE public.partner_balances SET available_balance_rub=0")

    # Partial refunds must never create a token settlement.
    refund_id, _, _ = stage("yookassa", refund=1)
    result = db.execute("SELECT public.nabex_prepare_partner_token_settlement(%s)", (refund_id,)).fetchone()[0]
    assert result == {"status": "review_required", "reason": "provider_evidence_missing_or_refunded"}
    print("PASS settlement preparation: T-Bank/YooKassa, identity, manual cash exclusion, payout/balance/refund gates")

def check_token_purchase_events(db):
    # Token-mode path must work without creating legacy RUB commission/balance rows.
    db.execute("""
        CREATE TABLE public.partner_profiles(user_id bigint PRIMARY KEY,status text);
        INSERT INTO public.partner_profiles VALUES (141,'active'),(143,'active'),(145,'active');
        INSERT INTO public.partner_referrals VALUES (141,142),(143,144),(145,146);
        INSERT INTO partner_rewards_private.reviewed_accounts
            (partner_id,account_id,telegram_id,expected_count,expected_tenths,reviewed_at)
        VALUES (141,161,181,0,0,now()),(143,163,183,0,0,now()),(145,165,185,0,0,now());
    """)
    db.execute(Path(__file__).with_name("partner_token_purchase_events.sql").read_text())
    db.execute("""
        INSERT INTO partner_rewards_private.cash_exclusion_reviews_by_partner
            (partner_id,reviewed_by,review_reference,reviewed_at)
        VALUES (141,999,'offline-review-141',now()),
               (143,999,'offline-review-143',now()),
               (145,999,'offline-review-145',now());
    """)

    db.execute("""
        ALTER TABLE public.nabex_tbank_orders ADD COLUMN applied_at timestamptz DEFAULT '2026-01-01 00:00Z';
        ALTER TABLE public.yookassa_payment_intents ADD COLUMN applied_at timestamptz DEFAULT '2026-01-01 00:00Z';
    """)
    with db.transaction():
        db.execute(Path(__file__).with_name("partner_cutover_guard.sql").read_text())
    db.execute("INSERT INTO partner_rewards_private.cutover(starts_at) VALUES ('2026-01-01 00:00Z')")

    with db.transaction(force_rollback=True):
        db.execute("UPDATE partner_rewards_private.cutover SET starts_at='2026-12-21 21:50:00.752873+00'")
        for payment_id, amount, tokens, applied in (
            ("no-referral-large", 180000, 200, "2026-12-24 09:23:01.78931+00"),
            ("no-referral-small", 6500, 5, "2026-12-24 09:55:57.379405+00"),
        ):
            db.execute("""
                INSERT INTO public.nabex_tbank_orders
                    (id,user_id,bank_payment_id,state,amount_kopecks,tokens,applied_at)
                VALUES (%s,99901,%s,'applied',%s,%s,%s)
            """, (uuid4(), payment_id, amount, tokens, applied))
            for _ in range(2):
                result = db.execute(
                    "SELECT public.nabex_prepare_partner_token_purchase('tbank',%s)", (payment_id,)
                ).fetchone()[0]
                assert result == {"status": "skipped", "reason": "no_referral"}, result
            assert db.execute("""
                SELECT count(*) FROM partner_rewards_private.token_purchase_events
                WHERE provider='tbank' AND payment_id=%s
            """, (payment_id,)).fetchone() == (0,)
            assert db.execute("""
                SELECT count(*) FROM partner_rewards_private.approved
                WHERE provider='tbank' AND payment_id=%s
            """, (payment_id,)).fetchone() == (0,)
        print("PASS both T-Bank orders without referrals skip repeatedly without creating awards")

    def stage(provider, partner, buyer, account_id):
        payment_id = str(700000000 + partner) if provider == "tbank" else f"yk-token-{partner}"
        order_id = uuid4() if provider == "tbank" else None
        if provider == "tbank":
            db.execute("""
                INSERT INTO public.nabex_tbank_orders
                    (id,user_id,bank_payment_id,state,plan_code,amount_kopecks,tokens)
                VALUES (%s,%s,%s,'applied',NULL,58000,60)
            """, (order_id,buyer,payment_id))
            status = "CONFIRMED"
        else:
            db.execute("""
                INSERT INTO public.yookassa_payment_intents
                    (payment_id,user_id,state,provider_status,payment_type,plan_code,amount_rub,tokens)
                VALUES (%s,%s,'applied','succeeded','topup',NULL,580,60)
            """, (payment_id,buyer))
            status = "succeeded"
        db.execute("""
            INSERT INTO partner_rewards_private.provider_refund_evidence
                (provider,payment_id,provider_status,currency,gross_amount_kop,
                 refunded_amount_kop,verified_at,provider_updated_at)
            VALUES (%s,%s,%s,'RUB',58000,0,now(),now())
        """, (provider,payment_id,status))
        table, key, amount = (("nabex_tbank_orders","bank_payment_id","amount_kopecks")
                              if provider == "tbank" else
                              ("yookassa_payment_intents","payment_id","amount_rub"))
        with db.transaction(force_rollback=True):
            db.execute(f"UPDATE public.{table} SET state=NULL WHERE {key}=%s", (payment_id,))
            denied = db.execute("SELECT public.nabex_prepare_partner_token_purchase(%s,%s)",
                                (provider,payment_id)).fetchone()[0]
            assert denied.get("reason") == "payment_not_eligible_topup", denied
        legacy_ids = [payment_id] if order_id is None else [payment_id, f"tb-{order_id}", str(order_id)]
        for legacy_id in legacy_ids:
            with db.transaction(force_rollback=True):
                db.execute("DELETE FROM partner_rewards_private.cutover")
                db.execute("""
                    INSERT INTO public.partner_commissions
                        (id,partner_user_id,referred_user_id,payment_provider,source_payment_id)
                    VALUES (%s,%s,%s,%s,%s)
                """, (uuid4(),partner,buyer,provider,legacy_id))
                denied = db.execute("SELECT public.nabex_prepare_partner_token_purchase(%s,%s)",
                                    (provider,payment_id)).fetchone()[0]
                assert denied.get("reason") == "legacy_payment_already_rewarded", denied
        for stamp in (None, '2025-12-31 23:59:59Z', 'disabled'):
            try:
                with db.transaction(force_rollback=True):
                    if stamp == 'disabled':
                        db.execute("DELETE FROM partner_rewards_private.cutover")
                    else:
                        db.execute(f"UPDATE public.{table} SET applied_at=%s WHERE {key}=%s", (stamp,payment_id))
                    db.execute("SELECT public.nabex_prepare_partner_token_purchase(%s,%s)", (provider,payment_id))
            except psycopg.errors.RaiseException as exc:
                assert str(exc).startswith(("Payment outside reward epoch","Token cutover inactive")), exc
            else:
                raise AssertionError("Ineligible source accepted")
        for legacy_id in legacy_ids:
            try:
                with db.transaction(force_rollback=True):
                    db.execute("""INSERT INTO public.partner_commissions
                        (id,partner_user_id,referred_user_id,payment_provider,source_payment_id)
                        VALUES (%s,%s,%s,%s,%s)""", (uuid4(),partner,buyer,provider,legacy_id))
            except psycopg.errors.RaiseException as exc:
                assert "Payment outside reward epoch" in str(exc), exc
            else:
                raise AssertionError("Post-cutover RUB accepted")
        prepared = db.execute(
            "SELECT public.nabex_prepare_partner_token_purchase(%s,%s)",
            (provider,payment_id)
        ).fetchone()[0]
        assert prepared["status"] == "prepared", prepared
        replay = db.execute(
            "SELECT public.nabex_prepare_partner_token_purchase(%s,%s)",
            (provider,payment_id)
        ).fetchone()[0]
        assert replay["status"] == "already_prepared", replay
        for field in ("state", "user_id", amount, "tokens"):
            try:
                with db.transaction(force_rollback=True):
                    db.execute(f"UPDATE public.{table} SET {field}=NULL WHERE {key}=%s", (payment_id,))
                    db.execute("SELECT public.nabex_credit_verified_partner_purchase(%s,%s)",
                               (provider,payment_id))
            except psycopg.errors.RaiseException as exc:
                assert "Payment source changed" in str(exc), exc
            else:
                raise AssertionError((provider, field, "missing source field accepted"))
        for legacy_id in legacy_ids:
            try:
                with db.transaction(force_rollback=True):
                    db.execute("DELETE FROM partner_rewards_private.cutover")
                    db.execute("""
                        INSERT INTO public.partner_commissions
                            (id,partner_user_id,referred_user_id,payment_provider,source_payment_id)
                        VALUES (%s,%s,%s,%s,%s)
                    """, (uuid4(),partner,buyer,provider,legacy_id))
                    db.execute("SELECT public.nabex_credit_verified_partner_purchase(%s,%s)",
                               (provider,payment_id))
            except psycopg.errors.RaiseException as exc:
                assert "legacy cash commission" in str(exc), exc
            else:
                raise AssertionError("Legacy cash commission accepted for token credit")
        credited = db.execute(
            "SELECT public.nabex_credit_verified_partner_purchase(%s,%s)",
            (provider,payment_id)
        ).fetchone()[0]
        assert credited["ok"] is True and credited["credited_tokens"] == 6, credited
        replay_credit = db.execute(
            "SELECT public.nabex_credit_verified_partner_purchase(%s,%s)",
            (provider,payment_id)
        ).fetchone()[0]
        assert replay_credit == credited, replay_credit
        assert db.execute("""
            SELECT count(*) FROM partner_rewards_private.token_purchase_events
            WHERE provider=%s AND payment_id=%s
        """, (provider,payment_id)).fetchone()[0] == 1
        assert db.execute("""
            SELECT count(*) FROM partner_rewards_private.receipts
            WHERE commission_id=%s
        """, (credited["event_id"],)).fetchone()[0] == 1
        assert db.execute("""
            SELECT count(*) FROM public.partner_commissions WHERE partner_user_id=%s
        """, (partner,)).fetchone()[0] == 0
        assert db.execute("""
            SELECT count(*) FROM public.partner_balances WHERE partner_user_id=%s
        """, (partner,)).fetchone()[0] == 0
        assert db.execute("""
            SELECT count(*) FROM public.partner_payouts WHERE partner_user_id=%s
        """, (partner,)).fetchone()[0] == 0
        return payment_id, credited

    tbank_pid, tbank_credit = stage("tbank",141,142,161)
    yk_pid, yk_credit = stage("yookassa",143,144,163)

    assert db.execute(
        "SELECT count(*) FROM public.nabex_list_partner_token_payments_for_refund_audit(10)"
    ).fetchone()[0] == 0
    db.execute("""
        UPDATE partner_rewards_private.provider_refund_evidence
           SET verified_at=now()-interval '3 minutes'
         WHERE provider='tbank' AND payment_id=%s
    """, (tbank_pid,))
    due = db.execute(
        "SELECT provider,payment_id,order_id FROM public.nabex_list_partner_token_payments_for_refund_audit(10)"
    ).fetchall()
    assert due == [("tbank",tbank_pid,db.execute(
        "SELECT order_id FROM partner_rewards_private.token_purchase_events WHERE payment_id=%s",
        (tbank_pid,)
    ).fetchone()[0])], due
    db.execute("""
        UPDATE partner_rewards_private.provider_refund_evidence
           SET verified_at=now()
         WHERE provider='tbank' AND payment_id=%s
    """, (tbank_pid,))
    assert db.execute(
        "SELECT count(*) FROM public.nabex_list_partner_token_payments_for_refund_audit(10)"
    ).fetchone()[0] == 0

    db.execute("""
        INSERT INTO public.workspace_accounts VALUES (141,181),(143,183);

    """)
    assert db.execute("""SELECT expected_count,expected_tenths FROM partner_rewards_private.reviewed_accounts
                         WHERE partner_id IN (141,143)""").fetchall() == [(1,60),(1,60)]
    expected_summary = {"status":"ready","earned_tokens":6,"credited_tokens":6,"carry_tenths":0}
    assert db.execute("SELECT public.nabex_partner_reward_summary('workspace',141)").fetchone()[0] == expected_summary
    assert db.execute("SELECT public.nabex_partner_reward_summary('telegram',181)").fetchone()[0] == expected_summary
    assert db.execute("SELECT public.nabex_partner_reward_summary('telegram',141)").fetchone()[0] == {"status":"review"}

    db.execute(Path(__file__).with_name("partner_telegram_summary.sql").read_text())
    with db.transaction(force_rollback=True):
        db.execute("""
            CREATE TABLE public.bot_user_balance(telegram_user_id bigint PRIMARY KEY);
            INSERT INTO partner_rewards_private.reviewed_accounts
              (partner_id,account_id,telegram_id,expected_count,expected_tenths,reviewed_at)
              VALUES (641,641,641,0,0,now());
            INSERT INTO partner_rewards_private.cash_exclusion_reviews_by_partner
              VALUES (641,999,'offline-review-641',now());
        """)
        def telegram():
            return db.execute("SELECT public.nabex_partner_reward_summary('telegram',641)").fetchone()[0]
        assert telegram() == {"status":"review"}
        db.execute("INSERT INTO public.bot_user_balance VALUES (641)")
        assert telegram() == {"status":"ready","earned_tokens":0,"credited_tokens":0,"carry_tenths":0}
        db.execute("INSERT INTO public.workspace_accounts VALUES (642,641)")
        assert telegram() == {"status":"review"}
        db.execute("UPDATE public.workspace_accounts SET id=641,telegram_user_id=642 WHERE id=642")
        assert telegram() == {"status":"review"}
    db.execute("CREATE TABLE public.bot_user_balance(telegram_user_id bigint PRIMARY KEY)")
    assert db.execute("SELECT public.nabex_partner_reward_summary('telegram',181)").fetchone()[0] == expected_summary

    def review_rows(expected_gaps=(), expected_sources=()):
        report = Path(__file__).with_name("partner_token_refund_review.sql").read_text()
        cursor = db.execute(report)
        assert cursor.statusmessage == "BEGIN"
        assert cursor.nextset()
        review_results = cursor.fetchall()
        assert all(row[5] == "manual_review" and row[6] is False for row in review_results)
        rows = [(provider, partner, paid, credited, kind, amount, ledger)
                for provider, _, partner, paid, credited, _, _, kind, amount, ledger, _
                in review_results]
        assert cursor.nextset()
        gaps = [(provider, partner, missing_receipt, missing_proof, refund)
                for provider, _, partner, missing_receipt, missing_proof, refund, _
                in cursor.fetchall()]
        assert sorted(gaps) == sorted(expected_gaps), gaps
        assert cursor.nextset()
        sources = [row for row in cursor.fetchall() if row[1] in (141,143,145)]
        assert sources == list(expected_sources), sources
        assert cursor.nextset() and cursor.statusmessage == "ROLLBACK"
        assert not cursor.nextset()
        return rows

    assert review_rows() == []
    db.execute("""
        SELECT public.nabex_record_provider_refund_evidence(
            'tbank',%s,'PARTIAL_REFUNDED','RUB',58000,0,now(),now(),false
        )
    """, (tbank_pid,))
    assert db.execute("""
        SELECT refund_detected FROM partner_rewards_private.provider_refund_evidence
         WHERE provider='tbank' AND payment_id=%s
    """, (tbank_pid,)).fetchone() == (True,)

    assert review_rows() == [("tbank",141,60,6,"amount_unknown",None,"matched")]

    # Refund observations are monotonic: a later-arriving stale clean response
    # must not erase a partial refund already observed from the provider.
    db.execute("""
        SELECT public.nabex_record_provider_refund_evidence(
            'tbank',%s,'PARTIAL_REFUNDED','RUB',58000,100,now(),now()
        )
    """, (tbank_pid,))
    db.execute("""
        SELECT public.nabex_record_provider_refund_evidence(
            'tbank',%s,'CONFIRMED','RUB',58000,0,now(),now()
        )
    """, (tbank_pid,))
    retained = db.execute("""
        SELECT provider_status,refunded_amount_kop,refund_detected
          FROM partner_rewards_private.provider_refund_evidence
         WHERE provider='tbank' AND payment_id=%s
    """, (tbank_pid,)).fetchone()
    db.execute("""
        UPDATE partner_rewards_private.provider_refund_evidence
           SET verified_at=now()-interval '3 minutes'
         WHERE provider='tbank' AND payment_id=%s
    """, (tbank_pid,))
    assert retained == ("PARTIAL_REFUNDED",100,True), retained
    assert review_rows() == [("tbank",141,60,6,"partial",100,"matched")]
    assert db.execute(
        "SELECT count(*) FROM public.nabex_list_partner_token_payments_for_refund_audit(10) WHERE payment_id=%s",
        (tbank_pid,)
    ).fetchone()[0] == 0
    assert db.execute("SELECT public.nabex_partner_reward_summary('workspace',141)").fetchone()[0] == {"status":"review"}
    try:
        db.execute("SELECT public.nabex_credit_verified_partner_purchase('tbank',%s)", (tbank_pid,))
    except psycopg.errors.RaiseException:
        pass
    else:
        raise AssertionError("post-credit refund evidence was ignored")
    assert db.execute("""
        SELECT count(*) FROM public.bot_balance_ledger
         WHERE telegram_user_id IN (161,163) AND reason='partner_token_reward'
    """).fetchone()[0] == 2

    # Stale evidence must also hide a previously credited reward from the UI.
    db.execute("""
        UPDATE partner_rewards_private.provider_refund_evidence
           SET refunded_amount_kop=0, refund_detected=false, provider_status='CONFIRMED', verified_at=now()-interval '6 minutes'
         WHERE provider='tbank' AND payment_id=%s
    """, (tbank_pid,))
    assert db.execute("SELECT public.nabex_partner_reward_summary('workspace',141)").fetchone()[0] == {"status":"review"}

    # YooKassa keeps status succeeded even when refunded. Simulate spending
    # the six credited tokens before partial, full and out-of-order notices.
    for channel, uid in (("workspace",143), ("telegram",183)):
        assert db.execute("SELECT public.nabex_partner_reward_summary(%s,%s)",
                          (channel,uid)).fetchone()[0] == expected_summary
    assert db.execute("SELECT balance FROM wallet WHERE uid=163").fetchone() == (6,)
    db.execute("SELECT public.nabex_balance_change(163,-6,'fixture_spend',%s,'{}'::jsonb,%s)",
               (uuid4(),uuid4()))
    for observed, retained_kop in ((100,100),(0,100),(58000,58000),(100,58000),(0,58000)):
        db.execute("""
            SELECT public.nabex_record_provider_refund_evidence(
                'yookassa',%s,'succeeded','RUB',58000,%s,now(),now(),false)
        """, (yk_pid,observed))
        assert db.execute("""
            SELECT refunded_amount_kop,refund_detected
              FROM partner_rewards_private.provider_refund_evidence
             WHERE provider='yookassa' AND payment_id=%s
        """, (yk_pid,)).fetchone() == (retained_kop,True)
        kind = "full" if retained_kop == 58000 else "partial"
        assert review_rows() == [("yookassa",143,60,6,kind,retained_kop,"matched")]
        for channel, uid in (("workspace",143), ("telegram",183)):
            assert db.execute("SELECT public.nabex_partner_reward_summary(%s,%s)",
                              (channel,uid)).fetchone()[0] == {"status":"review"}
        try:
            db.execute("SELECT public.nabex_credit_verified_partner_purchase('yookassa',%s)",
                       (yk_pid,))
        except psycopg.errors.RaiseException as exc:
            assert "Provider payment/refund evidence" in str(exc), exc
        else:
            raise AssertionError("YooKassa replay after spending was accepted")
        assert db.execute("SELECT balance FROM wallet WHERE uid=163").fetchone() == (0,)
        assert db.execute("""
            SELECT count(*),sum(delta_tokens) FROM public.bot_balance_ledger
             WHERE telegram_user_id=163
        """).fetchone() == (2,0)

    # Existing unpaid RUB liabilities block token-mode settlement.
    db.execute("""
        INSERT INTO public.partner_balances
            (partner_user_id,available_balance_rub,pending_payout_balance_rub,earned_total_rub,paid_total_rub)
        VALUES (145,10,0,100,90)
    """)
    pid = "yk-token-145"
    db.execute("""
        INSERT INTO public.yookassa_payment_intents
            (payment_id,user_id,state,provider_status,payment_type,plan_code,amount_rub,tokens)
        VALUES (%s,146,'applied','succeeded','topup',NULL,580,60)
    """, (pid,))
    db.execute("""
        INSERT INTO partner_rewards_private.provider_refund_evidence
            (provider,payment_id,provider_status,currency,gross_amount_kop,
             refunded_amount_kop,verified_at,provider_updated_at)
        VALUES ('yookassa',%s,'succeeded','RUB',58000,0,now(),now())
    """, (pid,))
    blocked = db.execute(
        "SELECT public.nabex_prepare_partner_token_purchase('yookassa',%s)", (pid,)
    ).fetchone()[0]
    assert blocked == {"status":"review_required","reason":"cash_liability_not_cleared"}, blocked

    with db.transaction(force_rollback=True):
        db.execute("ALTER TABLE public.partner_payouts ADD COLUMN amount_rub numeric")
        db.execute(Path(__file__).with_name("partner_legacy_reserve.sql").read_text())
        db.execute("""INSERT INTO partner_rewards_private.legacy_reserve
            VALUES (145,100,90,10,0,'2025-12-31 23:59Z')""")
        db.execute("UPDATE public.partner_balances SET available_balance_rub=6,pending_payout_balance_rub=4 WHERE partner_user_id=145")
        db.execute("INSERT INTO public.partner_payouts VALUES (145,'pending',4)")
        assert db.execute("SELECT partner_rewards_private.reserve_matches(145)").fetchone()==(True,)
        prepared = db.execute("SELECT public.nabex_prepare_partner_token_purchase('yookassa',%s)", (pid,)).fetchone()[0]
        assert prepared["status"]=="prepared", prepared
        try:
            with db.transaction(force_rollback=True):
                db.execute("UPDATE public.partner_payouts SET amount_rub=5 WHERE partner_user_id=145")
                db.execute("SELECT public.nabex_credit_verified_partner_purchase('yookassa',%s)", (pid,))
        except psycopg.errors.RaiseException as exc:
            assert "reserve reconciliation" in str(exc), exc
        else:
            raise AssertionError("Mismatched pending amount accepted")
        for _ in range(2):
            receipt = db.execute("SELECT public.nabex_credit_verified_partner_purchase('yookassa',%s)", (pid,)).fetchone()[0]
            assert receipt["credited_tokens"]==6
        assert db.execute("SELECT available_balance_rub,pending_payout_balance_rub,paid_total_rub FROM public.partner_balances WHERE partner_user_id=145").fetchone()==(6,4,90)
        assert db.execute("SELECT public.nabex_partner_reward_summary('workspace',145)").fetchone()[0]==expected_summary
        db.execute("UPDATE public.partner_payouts SET status='paid' WHERE partner_user_id=145")
        db.execute("UPDATE public.partner_balances SET pending_payout_balance_rub=0,paid_total_rub=94 WHERE partner_user_id=145")
        assert db.execute("SELECT partner_rewards_private.reserve_matches(145)").fetchone()==(True,)
        db.execute("UPDATE public.partner_balances SET earned_total_rub=101,available_balance_rub=7 WHERE partner_user_id=145")
        assert db.execute("SELECT partner_rewards_private.reserve_matches(145)").fetchone()==(False,)

    # Synthetic orphan records below deliberately have no payment source.
    db.execute("DROP TRIGGER reward_event_epoch ON partner_rewards_private.token_purchase_events")
    # Disposable fixture only. Exercise each missing-record combination
    # after the balance and replay assertions, without changing real payments.
    db.execute("""
        DELETE FROM partner_rewards_private.provider_refund_evidence
         WHERE provider='tbank' AND payment_id=%s
    """, (tbank_pid,))
    db.execute("""
        INSERT INTO partner_rewards_private.token_purchase_events
            (provider,payment_id,partner_id,buyer_id,account_id,amount_kop,paid_tokens,purchase_type)
        VALUES ('yookassa','fixture-no-records',147,148,167,58000,60,'topup'),
               ('yookassa','fixture-no-receipt',149,150,169,58000,60,'topup')
    """)
    db.execute("""
        SELECT public.nabex_record_provider_refund_evidence(
            'yookassa','fixture-no-receipt','succeeded','RUB',58000,100,now(),now(),true)
    """)
    db.execute("""
        INSERT INTO public.nabex_tbank_orders
            (id,user_id,bank_payment_id,state,plan_code,amount_kopecks,tokens)
        VALUES (%s,142,'fixture-missing-event','applied',NULL,58000,60),
               (%s,142,'fixture-pending','pending',NULL,58000,60),
               (%s,142,'fixture-plan','applied','plan',58000,60)
    """, (uuid4(),uuid4(),uuid4()))
    assert review_rows([
        ("tbank",141,False,True,False),
        ("yookassa",147,True,True,False),
        ("yookassa",149,True,False,True),
    ], [("tbank",141,1), ("yookassa",145,1)]) == [("yookassa",143,60,6,"full",58000,"matched")]

    print("PASS isolated token purchase events: both providers, no RUB ledger writes, replay, post-credit refund and cash-liability gate")


def check_schema_audit(db, *, installed):
    """Exercise the actual staging report on the isolated fixture only."""
    sql = Path(__file__).with_name("partner_commission_schema_audit.sql").read_text()
    cursor = db.execute(sql)
    read_only = None
    inventory = None
    while True:
        columns = [c.name for c in cursor.description or ()]
        if "audit_read_only" in columns:
            read_only = cursor.fetchone()[0]
        if "table_present" in columns:
            inventory = dict(cursor.fetchall())
        if not cursor.nextset():
            break
    assert cursor.statusmessage == "ROLLBACK", cursor.statusmessage
    assert db.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert read_only == "on", read_only
    assert inventory == {"provider_refund_evidence": installed,
                         "token_purchase_events": installed}, inventory


def check_atomic_migration(db):
    from build_partner_token_migration import build

    # Exercise the actual generated migration before the incremental fixtures.
    sql = build(Path(__file__).resolve().parent)
    assert sql.endswith("COMMIT;\n")
    body = sql[len("BEGIN;"): -len("COMMIT;\n")]
    try:
        with db.transaction():
            db.execute("""
                CREATE TABLE partner_referrals(partner_user_id bigint,referred_user_id bigint);
                CREATE TABLE partner_commissions(id uuid,partner_user_id bigint,referred_user_id bigint,
                    payment_provider text,source_payment_id text,payment_amount_rub numeric,
                    purchased_tokens integer,status text,commission_amount_rub numeric);
                CREATE TABLE nabex_tbank_orders(id uuid,user_id bigint,bank_payment_id text,state text,
                    plan_code text,amount_kopecks bigint,tokens integer);
                CREATE TABLE yookassa_payment_intents(payment_id text,user_id bigint,state text,
                    provider_status text,payment_type text,plan_code text,amount_rub numeric,tokens integer);
                CREATE TABLE partner_payouts(partner_user_id bigint,status text);
                CREATE TABLE workspace_accounts(id bigint,telegram_user_id bigint);
                CREATE TABLE partner_balances(partner_user_id bigint,available_balance_rub numeric,
                    pending_payout_balance_rub numeric,earned_total_rub numeric,paid_total_rub numeric);
                CREATE TABLE partner_profiles(user_id bigint PRIMARY KEY,status text);
                DO $roles$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN
                        CREATE ROLE anon;
                    END IF;
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN
                        CREATE ROLE authenticated;
                    END IF;
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='service_role') THEN
                        CREATE ROLE service_role;
                    END IF;
                END
                $roles$;
            """)
            db.execute(body)
            assert db.execute("SELECT to_regclass('partner_rewards_private.token_purchase_events') IS NOT NULL").fetchone() == (True,)
            db.execute("SELECT 1/0")
    except psycopg.errors.DivisionByZero:
        pass
    else:
        raise AssertionError("injected migration failure not raised")
    assert db.execute("SELECT to_regnamespace('partner_rewards_private') IS NULL").fetchone() == (True,)
    assert db.execute("SELECT to_regclass('public.partner_referrals') IS NULL").fetchone() == (True,)
    print("PASS complete candidate migration and injected DDL rollback")


def run(dsn):
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(FIXTURE)
        check_atomic_migration(db)
        check_schema_audit(db, installed=False)
        db.execute(Path(__file__).with_name("partner_credit_candidate.sql").read_text())

        def stage(qty, uid=1, payment=None):
            cid = uuid4()
            db.execute("INSERT INTO partner_rewards_private.approved "
                       "VALUES (%s,'tbank',%s,%s,999,%s,default)",
                       (cid, payment or uuid4(), uid, qty))
            return cid

        def credit(cid):
            with psycopg.connect(dsn, options="-c statement_timeout=10000") as client:
                return client.execute("SELECT * FROM partner_rewards_private.credit(%s)", (cid,)).fetchone()

        def totals():
            return db.execute("""SELECT (SELECT sum(balance) FROM wallet),
                (SELECT count(*) FROM public.bot_balance_ledger),
                (SELECT count(*) FROM partner_rewards_private.receipts),
                (SELECT sum(tenths) FROM partner_rewards_private.carry)""").fetchone()

        payment = uuid4()
        first = stage(107, payment=payment)
        with ThreadPoolExecutor(12) as pool:
            receipts = list(pool.map(credit, [first] * 24))
            assert len(set(receipts)) == 1 and totals() == (10, 1, 1, 7)
            assert credit(first) == receipts[0]  # lost response after commit
            purchases = [stage(1) for _ in range(13)]
            list(pool.map(credit, purchases))
            assert totals() == (12, 3, 14, 0), totals()
        print("PASS concurrent retries, replay and fractional carry")

        for qty, uid, pid, error in [(100, 2, payment, psycopg.errors.UniqueViolation),
                                     (100, 999, None, psycopg.errors.CheckViolation),
                                     (0, 1, None, psycopg.errors.CheckViolation)]:
            try:
                stage(qty, uid, pid)
            except error:
                continue
            raise AssertionError("invalid input accepted")
        try:
            credit(uuid4())
        except psycopg.errors.NoDataFound:
            pass
        else:
            raise AssertionError("unknown approval accepted")
        print("PASS payment uniqueness, self-referral, zero and missing approval")

        next_id = stage(39, 2)
        for failure in ("reject", "missing"):
            db.execute("SELECT set_config('fixture.fail', %s, false)", (failure,))
            try:
                db.execute("SELECT * FROM partner_rewards_private.credit(%s)", (next_id,))
            except psycopg.errors.RaiseException as exc:
                assert 'confirmation missing' in str(exc)
            else:
                raise AssertionError("invalid ledger accepted")
            assert totals() == (12, 3, 14, 0)
        credit(next_id)
        assert totals() == (15, 4, 15, 9)
        print("PASS atomic rollback and retry")
        db.execute("RESET fixture.fail")
        check_verified(db)
        check_summary(db)
        check_settlement_prepare(db)
        check_token_purchase_events(db)
        with db.transaction(force_rollback=True):
            db.execute("""
                SET LOCAL partner.available_rub='12.50';
                SET LOCAL partner.pending_rub='30';
                TRUNCATE partner_rewards_private.reviewed_accounts,
                  partner_rewards_private.cash_exclusion_reviews_by_partner,
                  partner_rewards_private.token_purchase_events,partner_rewards_private.approved,
                  public.partner_profiles,public.partner_balances,public.workspace_accounts,
                  public.bot_user_balance CASCADE;
                INSERT INTO public.partner_profiles SELECT i,'active' FROM generate_series(1,271) i;
                INSERT INTO public.workspace_accounts SELECT i,CASE WHEN i<=55 THEN i+900 END
                  FROM generate_series(1,113) i;
                INSERT INTO public.bot_user_balance SELECT generate_series(1,271);
                INSERT INTO public.partner_balances SELECT i,CASE WHEN i=1 THEN 12.50 ELSE 0 END,
                  CASE WHEN i=2 THEN 30 ELSE 0 END,0,0 FROM generate_series(1,271) i;
            """)
            mapping = Path(__file__).with_name("partner_initial_mapping.sql").read_text()
            for change in ("DELETE FROM public.bot_user_balance WHERE telegram_user_id=200",
                           "INSERT INTO public.workspace_accounts VALUES (9999,200)",
                           "UPDATE public.partner_balances SET available_balance_rub=0"):
                try:
                    with db.transaction(force_rollback=True):
                        db.execute(change)
                        db.execute(mapping)
                except psycopg.errors.RaiseException:
                    continue
                raise AssertionError(change)
            db.execute(mapping)
            assert db.execute("SELECT count(*),count(telegram_id) FROM partner_rewards_private.reviewed_accounts").fetchone()==(271,213)
            assert db.execute("SELECT count(*) FROM partner_rewards_private.cash_exclusion_reviews_by_partner").fetchone()==(0,)
            assert db.execute("SELECT sum(available_balance_rub+pending_payout_balance_rub) FROM public.partner_balances").fetchone()==(42.5,)
            db.execute("""
                SET LOCAL partner.reviewer='999';
                SET LOCAL partner.available_rub='11';
                DELETE FROM partner_rewards_private.cutover;
                ALTER TABLE public.partner_payouts ADD COLUMN amount_rub numeric;
                DELETE FROM public.partner_payouts;
                INSERT INTO public.partner_payouts VALUES (12,'pending',30);
                UPDATE public.partner_balances SET
                  available_balance_rub=CASE WHEN partner_user_id<=11 THEN 1 ELSE 0 END,
                  pending_payout_balance_rub=CASE WHEN partner_user_id=12 THEN 30 ELSE 0 END,
                  earned_total_rub=CASE WHEN partner_user_id<=11 THEN 1 WHEN partner_user_id=12 THEN 30 ELSE 0 END;
            """)
            db.execute(Path(__file__).with_name("partner_legacy_reserve.sql").read_text())
            capture=Path(__file__).with_name("partner_reserve_capture.sql").read_text()
            def denied_capture(change):
                try:
                    with db.transaction(force_rollback=True):
                        db.execute(change)
                        db.execute(capture)
                except psycopg.errors.RaiseException:
                    return
                raise AssertionError(change)
            for change in ("UPDATE public.partner_payouts SET partner_user_id=1",
                           "UPDATE public.partner_payouts SET amount_rub=31",
                           "UPDATE public.partner_balances SET paid_total_rub=1",
                           "UPDATE public.workspace_accounts SET telegram_user_id=NULL WHERE id=1",
                           "SET LOCAL partner.reviewer='0'"):
                denied_capture(change)
            db.execute(capture)
            denied_capture("SELECT 1")
            assert db.execute("SELECT count(*),sum(available),sum(pending) FROM partner_rewards_private.legacy_reserve").fetchone()==(12,11,30)
            assert db.execute("SELECT count(*) FROM partner_rewards_private.cash_exclusion_reviews_by_partner WHERE reviewed_by=999").fetchone()==(271,)
            assert db.execute("SELECT count(*) FROM partner_rewards_private.cutover").fetchone()==(0,)
            assert db.execute("SELECT status,amount_rub FROM public.partner_payouts").fetchall()==[("pending",30)]
            assert db.execute("SELECT sum(available_balance_rub),sum(pending_payout_balance_rub) FROM public.partner_balances").fetchone()==(11,30)

        check_schema_audit(db, installed=True)
        from check_partner_payout_race_pg import check_payout_races
        check_payout_races(db, dsn)


if __name__ == "__main__":
    test_dsn = os.getenv("NABEX_PARTNER_CREDIT_TEST_DSN", "").strip()
    if test_dsn:
        settings = conninfo_to_dict(test_dsn)
        host = str(settings.get("host") or "").strip().lower()
        database = str(settings.get("dbname") or "").strip().lower()
        if host not in {"127.0.0.1", "localhost"} or "test" not in database:
            raise RuntimeError("NABEX_PARTNER_CREDIT_TEST_DSN must target a local disposable test database")
        run(test_dsn)
    else:
        import pgserver

        with TemporaryDirectory() as tmp:
            pg = Path(pgserver.__file__).parent / "pginstall" / "bin"
            data = Path(tmp) / "data"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            subprocess.run([pg / "initdb", "-D", data, "-U", "postgres", "-A", "trust",
                            "--no-locale", "-E", "UTF8"], check=True, stdout=subprocess.DEVNULL)
            ctl = [pg / "pg_ctl", "-D", data]
            subprocess.run(ctl + ["-l", Path(tmp) / "pg.log", "-o",
                                  f"-k '' -h 127.0.0.1 -p {port}", "start"], check=True)
            try:
                dsn = f"host=127.0.0.1 port={port} user=postgres dbname=postgres"
                with psycopg.connect(dsn) as db:
                    if Path(db.execute("SHOW data_directory").fetchone()[0]).resolve() != data.resolve():
                        raise RuntimeError("unexpected database")
                run(dsn)
            finally:
                subprocess.run(ctl + ["stop"], check=True)
