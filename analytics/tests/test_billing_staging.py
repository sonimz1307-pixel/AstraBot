import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import NAMESPACE_URL, uuid5

import psycopg
from psycopg.conninfo import conninfo_to_dict

from analytics.model_profitability_reader import read_selected_model_profitability
from analytics.token_revenue_reconciliation import reconcile_token_revenue


@unittest.skipUnless(os.getenv("NABEX_BILLING_STAGING_DSN"), "Requires isolated billing staging")
class BillingStagingTests(unittest.TestCase):
    def test_rpc_retries_and_read_only_fifo_replay(self):
        dsn = os.environ["NABEX_BILLING_STAGING_DSN"]
        connection_settings = conninfo_to_dict(dsn)
        if (connection_settings.get("host") != "127.0.0.1"
                or connection_settings.get("dbname") != "nabex_billing_staging"):
            self.fail("Billing staging writes require the dedicated loopback database")
        merge_ref = str(uuid5(NAMESPACE_URL, "astrabot:balance-merge:10->99"))
        telegram_ref = str(uuid5(NAMESPACE_URL, "nabex:yookassa:telegram-paid"))
        workspace_ref = str(uuid5(NAMESPACE_URL, "nabex:yookassa:workspace-paid"))
        fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "billing_staging.sql"
        bonus_at = datetime(2026, 1, 2, tzinfo=timezone.utc)

        with psycopg.connect(dsn) as admin:
            admin.execute(fixtures.read_text(encoding="utf-8"))
            admin.execute("INSERT INTO public.workspace_accounts VALUES (99,10)")
            admin.execute("INSERT INTO public.bot_user_balance VALUES (10,4),(99,4)")
            admin.execute("""
                INSERT INTO public.yookassa_payment_intents VALUES
                    ('telegram-paid', 10, 5, 10, 'applied', 'succeeded', 'topup'),
                    ('workspace-paid', 99, 4, 20, 'applied', 'succeeded', 'topup')
                """)
            admin.execute("""
                INSERT INTO public.bot_balance_ledger
                    (telegram_user_id, delta_tokens, reason, ref_id, created_at, meta)
                VALUES (10, 5, 'yookassa_topup', %s, '2026-01-01T00:00:00Z', '{"payment_id":"telegram-paid"}'),
                       (99, 4, 'yookassa_topup', %s, '2026-01-03T00:00:00Z', '{"payment_id":"workspace-paid"}')
                """, (telegram_ref, workspace_ref))
            bonus_id = admin.execute("""
                INSERT INTO public.bot_balance_ledger (telegram_user_id, delta_tokens, reason, ref_id, created_at)
                VALUES (10, 2, 'welcome_bonus', 'telegram-grant', %s) RETURNING id::text
                """, (bonus_at,)).fetchone()[0]
            admin.execute("""
                INSERT INTO public.bot_balance_ledger (telegram_user_id, delta_tokens, reason, ref_id, created_at)
                VALUES (10, -1, 'suno_generation', 'telegram-failed', '2026-01-01T01:00:00Z'),
                       (10, 1, 'suno_refund', 'telegram-failed', '2026-01-01T02:00:00Z'),
                       (10, -1, 'suno_generation', 'telegram-charge', '2026-01-04T00:00:00Z'),
                       (10, -2, 'suno_generation', 'cross-owner-refund', '2026-01-05T00:00:00Z')
                """)

        start_together = Barrier(2, timeout=15)

        def merge():
            with psycopg.connect(dsn, options="-c statement_timeout=10s") as admin:
                start_together.wait()
                return admin.execute("SELECT public.nabex_balance_merge(10,99,%s::uuid)", (merge_ref,)).fetchone()[0]

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = [future.result(timeout=20) for future in (executor.submit(merge), executor.submit(merge))]
        self.assertCountEqual(outcomes, [
            {"ok": True, "merged": True, "tokens": 4},
            {"ok": True, "merged": False, "reason": "already_applied"},
        ])

        # Each delivery is a separate transaction. An already recorded refund
        # must never feed the balance update, even if delivered concurrently.
        refund_barrier = Barrier(2, timeout=15)

        def deliver_refund():
            with psycopg.connect(dsn, options="-c statement_timeout=10s") as admin:
                refund_barrier.wait()
                return admin.execute("""
                    WITH recorded AS (
                        INSERT INTO public.bot_balance_ledger
                            (telegram_user_id, delta_tokens, reason, ref_id, created_at)
                        SELECT target_user_id, 1, 'suno_refund', 'cross-owner-refund',
                               transferred_at + interval '50 milliseconds'
                          FROM billing_stage.balance_merges WHERE ref_id = %s::uuid
                        ON CONFLICT DO NOTHING
                        RETURNING telegram_user_id, delta_tokens
                    )
                    UPDATE public.bot_user_balance b SET balance_tokens = b.balance_tokens + r.delta_tokens
                      FROM recorded r WHERE b.telegram_user_id = r.telegram_user_id
                    RETURNING b.balance_tokens
                    """, (merge_ref,)).fetchone()

        with ThreadPoolExecutor(max_workers=2) as executor:
            deliveries = [result.result(timeout=20) for result in
                          (executor.submit(deliver_refund), executor.submit(deliver_refund))]
        self.assertCountEqual(deliveries, [None, (9,)])

        with psycopg.connect(dsn) as admin:
            admin.execute("UPDATE public.bot_user_balance SET balance_tokens = balance_tokens - 6 WHERE telegram_user_id = 99")
            admin.execute("""
                INSERT INTO public.bot_balance_ledger (telegram_user_id, delta_tokens, reason, ref_id, created_at)
                SELECT 99, event.delta, event.reason, 'workspace-failed', m.transferred_at + event.delay
                  FROM billing_stage.balance_merges m
                 CROSS JOIN (VALUES (-5, 'workspace_music', interval '100 milliseconds'),
                                    (5, 'workspace_music_refund', interval '200 milliseconds'))
                       AS event(delta, reason, delay)
                 WHERE m.ref_id = %s::uuid
                """, (merge_ref,))
            charge_at = admin.execute("""
                INSERT INTO public.bot_balance_ledger (telegram_user_id, delta_tokens, reason, ref_id, created_at)
                SELECT 99, -6, 'workspace_music', 'workspace-charge', transferred_at + interval '1 second'
                  FROM billing_stage.balance_merges WHERE ref_id = %s::uuid
                RETURNING created_at
                """, (merge_ref,)).fetchone()[0]

        args = dict(
            payment_ids=["telegram-paid", "workspace-paid"],
            generation_entries=[
                dict(status="failed", charge_ref="telegram-failed", charge_reason="suno_generation", model="Suno"),
                dict(status="success", charge_ref="telegram-charge", charge_reason="suno_generation", model="Suno"),
                dict(status="success", charge_ref="cross-owner-refund", charge_reason="suno_generation", model="Suno"),
                dict(status="failed", charge_ref="workspace-failed", charge_reason="workspace_music", model="Workspace"),
                dict(status="success", charge_ref="workspace-charge", charge_reason="workspace_music", model="Workspace"),
            ],
            verified_bonus_credits=[dict(ledger_id=bonus_id, user_id=10, tokens=2, reason="welcome_bonus",
                                         credited_at=bonus_at)],
            replay_full_history=True,
        )
        with psycopg.connect(dsn, autocommit=True) as reader:
            reader.execute("SET ROLE billing_stage_reader")
            with reader.transaction():
                reader.execute("SET TRANSACTION READ ONLY")
                permissions = reader.execute("""
                    SELECT current_setting('transaction_read_only'),
                           has_table_privilege(current_user, 'public.bot_balance_ledger', 'INSERT'),
                           has_function_privilege(current_user, 'public.nabex_balance_merge(bigint,bigint,uuid)', 'EXECUTE')
                    """).fetchone()
                self.assertEqual(permissions, ("on", False, False))
                movements = reader.execute("""
                    SELECT telegram_user_id, delta_tokens, reason, created_at
                      FROM public.bot_balance_ledger WHERE ref_id = %s ORDER BY delta_tokens
                    """, (merge_ref,)).fetchall()
                self.assertEqual([row[:3] for row in movements], [
                    (10, -4, "balance_merge_debit"), (99, 4, "balance_merge_credit"),
                ])
                self.assertEqual(movements[0][3], movements[1][3])
                self.assertEqual(reader.execute("SELECT COUNT(*) FROM billing_stage.balance_merges").fetchone()[0], 1)
                refund_count, refunded_tokens, refund_at = reader.execute("""
                    SELECT COUNT(*), SUM(delta_tokens), MAX(created_at) FROM public.bot_balance_ledger
                     WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_refund' AND telegram_user_id = 99
                    """).fetchone()
                self.assertEqual((refund_count, refunded_tokens), (1, 1))

            with self.assertRaisesRegex(ValueError, "alias history requires canonical FIFO"):
                reconcile_token_revenue(reader, **args)
            with self.assertRaisesRegex(ValueError, "cross-balance refund requires original charge evidence"):
                reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            confirmation = "SELECT billing_stage.confirm_cross_balance_refund('cross-owner-refund', %s)"
            with psycopg.connect(dsn) as admin:
                self.assertEqual(admin.execute(confirmation, ("cross-owner-refund",)).fetchone(), ("confirmed",))
            result = reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            with psycopg.connect(dsn) as admin:
                self.assertEqual(admin.execute(confirmation, ("cross-owner-refund",)).fetchone(), ("already_confirmed",))
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), result)
            with psycopg.connect(dsn) as admin:
                self.assertEqual(admin.execute(confirmation, ("telegram-charge",)).fetchone(), ("conflict",))
                self.assertEqual(admin.execute(confirmation, ("cross-owner-refund",)).fetchone(), ("already_confirmed",))
            try:
                with reader.transaction():
                    reader.execute("SET TRANSACTION READ ONLY")
                    self.assertEqual(reader.execute("""
                        SELECT delta_tokens, meta->>'refund_charge_ref'
                          FROM public.bot_balance_ledger
                         WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_refund'
                        """).fetchall(), [(1, "cross-owner-refund")])
                    self.assertEqual(reader.execute("""
                        SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id = 99
                        """).fetchone(), (3,))
                with self.assertRaisesRegex(ValueError, "conflicting original charge confirmations"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("""
                        UPDATE public.bot_balance_ledger SET meta = meta - 'refund_confirmation_conflict'
                         WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_refund'
                        """)
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), result)
            with psycopg.connect(dsn) as admin:
                admin.execute("""
                    UPDATE public.bot_balance_ledger SET meta = meta - 'refund_event_id' - 'refund_charge_ref'
                     WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_refund'
                    """)
            simultaneous = Barrier(2, timeout=15)

            def confirm_concurrently(charge_ref):
                with psycopg.connect(dsn, options="-c statement_timeout=10s") as admin:
                    simultaneous.wait()
                    return charge_ref, admin.execute(confirmation, (charge_ref,)).fetchone()[0]

            with ThreadPoolExecutor(max_workers=2) as executor:
                pending = [executor.submit(confirm_concurrently, ref) for ref in ("cross-owner-refund", "telegram-charge")]
                confirmations = [future.result(timeout=20) for future in pending]
            self.assertCountEqual([status for _, status in confirmations], ["confirmed", "conflict"])
            confirmed_ref = next(ref for ref, status in confirmations if status == "confirmed")
            try:
                with reader.transaction():
                    reader.execute("SET TRANSACTION READ ONLY")
                    self.assertEqual(reader.execute("""
                        SELECT delta_tokens, meta->>'refund_charge_ref', meta ? 'refund_confirmation_conflict'
                          FROM public.bot_balance_ledger
                         WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_refund'
                        """).fetchall(), [(1, confirmed_ref, True)])
                    self.assertEqual(reader.execute("""
                        SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id = 99
                        """).fetchone(), (3,))
                with self.assertRaisesRegex(ValueError, "conflicting original charge confirmations"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("""
                        UPDATE public.bot_balance_ledger
                           SET meta = '{"refund_event_id":"cross-owner-refund","refund_charge_ref":"cross-owner-refund"}'
                         WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_refund'
                        """)
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), result)
            self.assertTrue(result["full_history_verified"])
            self.assertEqual(result["bonus_tokens_used"], 2)
            self.assertEqual(result["unconsumed_paid_tokens"], 3)
            self.assertEqual([(a["charge_id"], a["payment_id"], a["tokens"]) for a in result["allocations"]], [
                ("telegram-charge", "telegram-paid", 1),
                ("cross-owner-refund", "telegram-paid", 1),
                ("workspace-charge", "telegram-paid", 3),
                ("workspace-charge", "workspace-paid", 1),
            ])
            self.assertEqual({row["model"]: row["attributed_revenue_rub"] for row in result["models"]},
                             {"Suno": Decimal("4"), "Workspace": Decimal("11")})
            before_refund = reconcile_token_revenue(
                reader, **args, replay_staging_merges=True,
                reporting_start_at=bonus_at - timedelta(days=1), reporting_end_at=refund_at,
            )
            after_refund = reconcile_token_revenue(
                reader, **args, replay_staging_merges=True,
                reporting_start_at=bonus_at - timedelta(days=1),
                reporting_end_at=refund_at + timedelta(milliseconds=1),
            )
            self.assertTrue(before_refund["period_complete"])
            self.assertTrue(after_refund["period_complete"])
            self.assertEqual(before_refund["period_revenue_rub"], Decimal("6"))
            self.assertEqual(after_refund["period_revenue_rub"], Decimal("4"))
            period = reconcile_token_revenue(
                reader, **args, replay_staging_merges=True,
                reporting_start_at=charge_at, reporting_end_at=charge_at + timedelta(seconds=1),
            )
            self.assertTrue(period["period_complete"])
            self.assertEqual(period["period_revenue_rub"], Decimal("11"))
            profitability_args = {key: value for key, value in args.items() if key != "replay_full_history"}
            profitability = read_selected_model_profitability(
                reader, reader, **profitability_args, replay_staging_merges=True,
                reporting_start_at=charge_at, reporting_end_at=charge_at + timedelta(seconds=1),
            )
            self.assertEqual([(row["model"], row["revenue_rub"]) for row in profitability["models"]],
                             [("Workspace", Decimal("11"))])
            print("Read-only billing staging: Telegram -4, Workspace +4; concurrent retry wrote one transfer; "
                  "duplicate refund deliveries credited Workspace once; Workspace FIFO 11 RUB.")

            # A second provider reference can bypass the ledger uniqueness
            # constraint. The charge tag still links both refunds to one debit.
            with psycopg.connect(dsn) as admin:
                admin.execute("""
                    UPDATE public.bot_balance_ledger SET meta = '{"ref_tag":"staged-telegram-debit"}'
                     WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_generation'
                    """)
                admin.execute("""
                    INSERT INTO public.bot_balance_ledger
                        (telegram_user_id, delta_tokens, reason, ref_id, created_at, meta)
                    SELECT telegram_user_id, delta_tokens, reason, 'different-ref-same-refund',
                           created_at + interval '1 millisecond', '{"ref_tag":"staged-telegram-debit"}'
                      FROM public.bot_balance_ledger
                     WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_refund'
                    """)
                admin.execute("UPDATE public.bot_user_balance SET balance_tokens = balance_tokens + 1 WHERE telegram_user_id = 99")
            try:
                with self.assertRaisesRegex(ValueError, "Generation token refund is ambiguous"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("DELETE FROM public.bot_balance_ledger WHERE ref_id = 'different-ref-same-refund'")
                    admin.execute("UPDATE public.bot_user_balance SET balance_tokens = balance_tokens - 1 WHERE telegram_user_id = 99")

            recovered = reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            self.assertTrue(recovered["full_history_verified"])
            self.assertEqual(recovered["allocations"], result["allocations"])
            self.assertEqual(recovered["unconsumed_paid_tokens"], 3)
            recovered_profitability = read_selected_model_profitability(
                reader, reader, **profitability_args, replay_staging_merges=True,
                reporting_start_at=charge_at, reporting_end_at=charge_at + timedelta(seconds=1),
            )
            self.assertEqual([(row["model"], row["revenue_rub"]) for row in recovered_profitability["models"]],
                             [("Workspace", Decimal("11"))])
            print("After duplicate refund removal and balance correction, read-only Workspace FIFO recovered to 11 RUB.")

            # Even a single cross-balance refund needs original charge evidence.
            # Its ledger reference still resolves to the correct Telegram debit.
            with psycopg.connect(dsn) as admin:
                admin.execute("""
                    UPDATE public.bot_balance_ledger SET meta = meta - 'refund_event_id' - 'refund_charge_ref'
                     WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_refund'
                    """)
            try:
                with self.assertRaisesRegex(ValueError, "cross-balance refund requires original charge evidence"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("""
                        UPDATE public.bot_balance_ledger
                           SET meta = '{"refund_event_id":"cross-owner-refund","refund_charge_ref":"cross-owner-refund"}'
                         WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_refund'
                        """)
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), result)

            with psycopg.connect(dsn) as admin:
                admin.execute("""
                    UPDATE public.bot_balance_ledger
                       SET meta = '{"refund_event_id":"cross-owner-refund","refund_charge_ref":"cross-owner-refund"}'
                     WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_refund'
                    """)

            def deliver_second_partial():
                with psycopg.connect(dsn) as admin:
                    return admin.execute("""
                        WITH recorded AS (
                            INSERT INTO public.bot_balance_ledger
                                (telegram_user_id, delta_tokens, reason, ref_id, created_at, meta)
                            SELECT telegram_user_id, 1, reason, 'second-partial-refund',
                                   created_at - interval '2 milliseconds',
                                   '{"ref_tag":"staged-telegram-debit","refund_event_id":"second-partial-refund",
                                     "refund_charge_ref":"cross-owner-refund"}'
                              FROM public.bot_balance_ledger
                             WHERE ref_id = 'cross-owner-refund' AND reason = 'suno_refund'
                            ON CONFLICT DO NOTHING
                            RETURNING telegram_user_id, delta_tokens
                        )
                        UPDATE public.bot_user_balance b SET balance_tokens = b.balance_tokens + r.delta_tokens
                          FROM recorded r WHERE b.telegram_user_id = r.telegram_user_id
                        RETURNING b.balance_tokens
                        """).fetchone()

            self.assertEqual(deliver_second_partial(), (4,))
            before_retry = reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            self.assertIsNone(deliver_second_partial())
            with reader.transaction():
                reader.execute("SET TRANSACTION READ ONLY")
                refunds = reader.execute("""
                    SELECT id, ref_id, delta_tokens, created_at FROM public.bot_balance_ledger
                     WHERE reason = 'suno_refund' AND ref_id IN ('cross-owner-refund', 'second-partial-refund')
                     ORDER BY ref_id
                    """).fetchall()
                self.assertEqual([row[1:3] for row in refunds], [("cross-owner-refund", 1), ("second-partial-refund", 1)])
                first_delivery, second_delivery = refunds
                self.assertLess(first_delivery[0], second_delivery[0])
                self.assertGreater(first_delivery[3], second_delivery[3])
                self.assertEqual(reader.execute("""
                    SELECT balance_tokens FROM public.bot_user_balance WHERE telegram_user_id = 99
                    """).fetchone(), (4,))
            split = reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            self.assertEqual(split, before_retry)
            self.assertEqual({row["model"]: row["attributed_revenue_rub"] for row in split["models"]},
                             {"Suno": Decimal("2"), "Workspace": Decimal("8")})
            self.assertEqual(split["unconsumed_paid_tokens"], 4)
            between_refunds = reconcile_token_revenue(
                reader, **args, replay_staging_merges=True,
                reporting_start_at=bonus_at - timedelta(days=1), reporting_end_at=first_delivery[3],
            )
            self.assertTrue(between_refunds["period_complete"])
            self.assertEqual(between_refunds["period_revenue_rub"], Decimal("4"))
            with psycopg.connect(dsn) as admin:
                admin.execute("""
                    UPDATE public.bot_balance_ledger SET created_at = %s
                     WHERE ref_id = 'second-partial-refund'
                    """, (first_delivery[3],))
            try:
                with self.assertRaisesRegex(ValueError, "ambiguous same-timestamp entries"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("""
                        UPDATE public.bot_balance_ledger SET created_at = %s
                         WHERE ref_id = 'second-partial-refund'
                        """, (second_delivery[3],))
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), split)
            with psycopg.connect(dsn) as admin:
                admin.execute("""
                    UPDATE public.bot_balance_ledger SET created_at = %s
                     WHERE ref_id = 'workspace-charge' AND reason = 'workspace_music'
                    """, (first_delivery[3],))
            try:
                with self.assertRaisesRegex(ValueError, "ambiguous same-timestamp entries"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("""
                        UPDATE public.bot_balance_ledger SET created_at = %s
                         WHERE ref_id = 'workspace-charge' AND reason = 'workspace_music'
                        """, (charge_at,))
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), split)
            with psycopg.connect(dsn) as admin:
                admin.execute("""
                    UPDATE public.bot_balance_ledger l SET created_at = m.transferred_at
                      FROM billing_stage.balance_merges m
                     WHERE l.ref_id = 'second-partial-refund' AND m.ref_id = %s::uuid
                    """, (merge_ref,))
            try:
                with self.assertRaisesRegex(ValueError, "ambiguous same-timestamp entries"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("""
                        UPDATE public.bot_balance_ledger SET created_at = %s
                         WHERE ref_id = 'second-partial-refund'
                        """, (second_delivery[3],))
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), split)
            with psycopg.connect(dsn) as admin:
                admin.execute("""
                    UPDATE public.bot_balance_ledger l SET created_at = m.transferred_at - interval '1 millisecond'
                      FROM billing_stage.balance_merges m
                     WHERE l.ref_id = 'second-partial-refund' AND m.ref_id = %s::uuid
                    """, (merge_ref,))
            try:
                with self.assertRaisesRegex(ValueError, "unless a verified transfer matches"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("""
                        UPDATE public.bot_balance_ledger SET created_at = %s
                         WHERE ref_id = 'second-partial-refund'
                        """, (second_delivery[3],))
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), split)
            with psycopg.connect(dsn) as admin:
                admin.execute("""
                    UPDATE public.bot_balance_ledger SET telegram_user_id = 10
                     WHERE ref_id = 'second-partial-refund'
                    """)
                admin.execute("""
                    UPDATE public.bot_user_balance SET balance_tokens = balance_tokens + correction.delta
                      FROM (VALUES (10, 1), (99, -1)) AS correction(owner_id, delta)
                     WHERE telegram_user_id = correction.owner_id
                    """)
            try:
                with self.assertRaisesRegex(ValueError, "complete alias-ledger verification"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("""
                        UPDATE public.bot_balance_ledger SET telegram_user_id = 99
                         WHERE ref_id = 'second-partial-refund'
                        """)
                    admin.execute("""
                        UPDATE public.bot_user_balance SET balance_tokens = balance_tokens + correction.delta
                          FROM (VALUES (10, -1), (99, 1)) AS correction(owner_id, delta)
                         WHERE telegram_user_id = correction.owner_id
                        """)
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), split)
            with psycopg.connect(dsn) as admin:
                admin.execute("INSERT INTO public.workspace_accounts (id) VALUES (199)")
                admin.execute("INSERT INTO public.bot_user_balance VALUES (199,1)")
                admin.execute("UPDATE public.bot_user_balance SET balance_tokens = balance_tokens - 1 WHERE telegram_user_id = 99")
                admin.execute("""
                    UPDATE public.bot_balance_ledger SET telegram_user_id = 199
                     WHERE ref_id = 'second-partial-refund'
                    """)
            try:
                with self.assertRaisesRegex(ValueError, "Full balance history has missing or unclassified ledger entries"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
                with psycopg.connect(dsn) as admin:
                    foreign_bonus_id = admin.execute("""
                        INSERT INTO public.bot_balance_ledger
                            (telegram_user_id, delta_tokens, reason, ref_id, created_at)
                        VALUES (199, 1, 'welcome_bonus', 'foreign-workspace-grant', %s)
                        RETURNING id::text
                        """, (bonus_at,)).fetchone()[0]
                    admin.execute("UPDATE public.bot_user_balance SET balance_tokens = 2 WHERE telegram_user_id = 199")
                foreign_bonus = dict(ledger_id=foreign_bonus_id, user_id=199, tokens=1,
                                     credited_at=bonus_at, reason="welcome_bonus")
                expanded_args = {**args, "verified_bonus_credits": [*args["verified_bonus_credits"], foreign_bonus]}
                with self.assertRaisesRegex(ValueError, "unless a verified transfer matches"):
                    reconcile_token_revenue(reader, **expanded_args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("""
                        UPDATE public.bot_balance_ledger SET telegram_user_id = 99
                         WHERE ref_id = 'second-partial-refund'
                        """)
                    admin.execute("UPDATE public.bot_user_balance SET balance_tokens = balance_tokens + 1 WHERE telegram_user_id = 99")
                    admin.execute("DELETE FROM public.bot_balance_ledger WHERE ref_id = 'foreign-workspace-grant'")
                    admin.execute("DELETE FROM public.bot_user_balance WHERE telegram_user_id = 199")
                    admin.execute("DELETE FROM public.workspace_accounts WHERE id = 199")
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), split)
            with psycopg.connect(dsn) as admin:
                admin.execute("INSERT INTO public.bot_user_balance VALUES (20,0)")
                other_bonus_id = admin.execute("""
                    INSERT INTO public.bot_balance_ledger
                        (telegram_user_id, delta_tokens, reason, ref_id, created_at)
                    VALUES (20, 2, 'welcome_bonus', 'other-telegram-grant', %s)
                    RETURNING id::text
                    """, (bonus_at,)).fetchone()[0]
                admin.execute("""
                    INSERT INTO public.bot_balance_ledger
                        (telegram_user_id, delta_tokens, reason, ref_id, created_at, meta)
                    VALUES (20, -2, 'suno_generation', 'other-telegram-charge', '2026-01-05T00:00:00Z',
                            '{"ref_tag":"other-telegram-debit"}')
                    """)
                admin.execute("""
                    UPDATE public.bot_balance_ledger SET meta = jsonb_set(meta, '{ref_tag}', %s::jsonb)
                     WHERE ref_id = 'second-partial-refund'
                    """, ('"other-telegram-debit"',))
            other_charge = dict(status="success", charge_ref="other-telegram-charge",
                                charge_reason="suno_generation", model="Suno")
            other_bonus = dict(ledger_id=other_bonus_id, user_id=20, tokens=2,
                               credited_at=bonus_at, reason="welcome_bonus")
            wrong_charge_args = {**args, "generation_entries": [*args["generation_entries"], other_charge],
                                 "verified_bonus_credits": [*args["verified_bonus_credits"], other_bonus]}
            try:
                with self.assertRaisesRegex(ValueError, "Staging refund evidence does not match the original charge reference"):
                    reconcile_token_revenue(reader, **wrong_charge_args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("""
                        UPDATE public.bot_balance_ledger SET meta = jsonb_set(meta, '{ref_tag}', %s::jsonb)
                         WHERE ref_id = 'second-partial-refund'
                        """, ('"staged-telegram-debit"',))
                    admin.execute("DELETE FROM public.bot_balance_ledger WHERE telegram_user_id = 20")
                    admin.execute("DELETE FROM public.bot_user_balance WHERE telegram_user_id = 20")
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), split)
            with psycopg.connect(dsn) as admin:
                admin.execute("""
                    UPDATE public.bot_balance_ledger SET meta = '{"ref_tag":"other-charge-same-owner"}'
                     WHERE ref_id = 'telegram-charge' AND reason = 'suno_generation'
                    """)
                admin.execute("""
                    UPDATE public.bot_balance_ledger SET meta = jsonb_set(meta, '{ref_tag}', '"other-charge-same-owner"')
                     WHERE ref_id = 'second-partial-refund'
                    """)
            try:
                with self.assertRaisesRegex(ValueError, "Staging refund evidence does not match the original charge reference"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("""
                        UPDATE public.bot_balance_ledger SET meta = jsonb_set(meta, '{ref_tag}', '"staged-telegram-debit"')
                         WHERE ref_id = 'second-partial-refund'
                        """)
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), split)
            with psycopg.connect(dsn) as admin:
                admin.execute("UPDATE public.bot_balance_ledger SET delta_tokens = -1 WHERE ref_id = 'second-partial-refund'")
                admin.execute("UPDATE public.bot_user_balance SET balance_tokens = balance_tokens - 2 WHERE telegram_user_id = 99")
            try:
                with self.assertRaisesRegex(ValueError, "Token refund must credit a positive quantity"):
                    reconcile_token_revenue(
                        reader, **args, replay_staging_merges=True,
                        reporting_start_at=bonus_at - timedelta(days=1), reporting_end_at=second_delivery[3],
                    )
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("UPDATE public.bot_balance_ledger SET delta_tokens = 1 WHERE ref_id = 'second-partial-refund'")
                    admin.execute("UPDATE public.bot_user_balance SET balance_tokens = balance_tokens + 2 WHERE telegram_user_id = 99")
            self.assertEqual(reconcile_token_revenue(reader, **args, replay_staging_merges=True), split)
            with psycopg.connect(dsn) as admin:
                admin.execute("UPDATE public.bot_balance_ledger SET delta_tokens = 2 WHERE ref_id = 'second-partial-refund'")
                admin.execute("UPDATE public.bot_user_balance SET balance_tokens = balance_tokens + 1 WHERE telegram_user_id = 99")
            try:
                with self.assertRaisesRegex(ValueError, "Total token refunds exceed the original debit"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("DELETE FROM public.bot_balance_ledger WHERE ref_id = 'second-partial-refund'")
                    admin.execute("UPDATE public.bot_user_balance SET balance_tokens = balance_tokens - 2 WHERE telegram_user_id = 99")

            with psycopg.connect(dsn) as admin:
                admin.execute("UPDATE public.bot_balance_ledger SET reason = 'wrong_credit' WHERE ref_id = %s AND delta_tokens > 0",
                              (merge_ref,))
            try:
                with self.assertRaisesRegex(ValueError, "does not match the linked ledger debit and credit"):
                    reconcile_token_revenue(reader, **args, replay_staging_merges=True)
            finally:
                with psycopg.connect(dsn) as admin:
                    admin.execute("UPDATE public.bot_balance_ledger SET reason = 'balance_merge_credit' WHERE ref_id = %s AND delta_tokens > 0",
                                  (merge_ref,))
