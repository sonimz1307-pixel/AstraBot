from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from app.services import partner_program as partner


class PartnerProgramTests(unittest.TestCase):
    def test_normalize_ref_code_accepts_bot_prefix(self):
        self.assertEqual(partner.normalize_ref_code("ref_nabABC123"), "NABABC123")

    def test_bind_referral_rejects_self_referral(self):
        sb = MagicMock()
        profile = {"user_id": 41, "ref_code": "NAB41XYZ", "status": "active"}
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", return_value=profile
        ):
            result = partner.bind_referral(referred_user_id=41, ref_code="NAB41XYZ")
        self.assertFalse(result["bound"])
        self.assertEqual(result["reason"], "self_referral")
        sb.table.assert_not_called()

    def test_existing_referral_cannot_be_reassigned(self):
        sb = MagicMock()
        profile = {"user_id": 41, "ref_code": "NAB41XYZ", "status": "active"}
        existing = {"partner_user_id": 77, "referred_user_id": 99}
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", side_effect=[profile, existing]
        ):
            result = partner.bind_referral(referred_user_id=99, ref_code="NAB41XYZ")
        self.assertTrue(result["already_exists"])
        self.assertFalse(result["bound"])
        self.assertEqual(result["partner_user_id"], 77)
        sb.table.assert_not_called()

    def test_insert_race_does_not_claim_another_partners_referral(self):
        sb = MagicMock()
        sb.table.return_value.insert.return_value.execute.side_effect = RuntimeError("duplicate referral")
        profile = {"user_id": 41, "ref_code": "NAB41XYZ", "status": "active"}
        existing = {"partner_user_id": 77, "referred_user_id": 99}
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", side_effect=[profile, None, existing]
        ):
            result = partner.bind_referral(referred_user_id=99, ref_code="NAB41XYZ")
        self.assertTrue(result["already_exists"])
        self.assertFalse(result["bound"])
        self.assertEqual(result["partner_user_id"], 77)

    def test_new_referral_is_bound_to_active_partner(self):
        sb = MagicMock()
        inserted = {"id": "ref-1", "partner_user_id": 41, "referred_user_id": 99}
        sb.table.return_value.insert.return_value.execute.return_value = SimpleNamespace(data=[inserted])
        profile = {"user_id": 41, "ref_code": "NAB41XYZ", "status": "active"}
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", side_effect=[profile, None]
        ):
            result = partner.bind_referral(
                referred_user_id=99, ref_code="NAB41XYZ", source="site"
            )
        self.assertTrue(result["bound"])
        self.assertEqual(result["partner_user_id"], 41)
        payload = sb.table.return_value.insert.call_args.args[0]
        self.assertEqual(payload["referred_user_id"], 99)
        self.assertEqual(payload["partner_user_id"], 41)
        self.assertEqual(payload["source"], "site")

    def test_topup_event_passes_stable_payment_identity_to_rpc(self):
        sb = MagicMock()
        sb.rpc.return_value.execute.return_value = SimpleNamespace(
            data={"ok": True, "commission_amount_rub": 300}
        )
        with patch.object(partner, "_require_supabase", return_value=sb):
            result = partner.apply_topup_event(
                referred_user_id=99,
                source_payment_id="payment-unique-001",
                payment_amount_rub=1000,
                purchased_tokens=100,
                payment_provider="yookassa",
                meta={"event": "payment.succeeded"},
            )
        self.assertTrue(result["ok"])
        sb.rpc.assert_called_once_with(
            "partner_apply_topup_commission_guarded",
            {
                "p_referred_user_id": 99,
                "p_source_payment_id": "payment-unique-001",
                "p_payment_amount_rub": 1000.0,
                "p_purchased_tokens": 100,
                "p_payment_provider": "yookassa",
                "p_meta": {"event": "payment.succeeded"},
            },
        )

    def test_topup_retry_reuses_payment_identity_for_rpc_idempotency(self):
        sb = MagicMock()
        sb.rpc.return_value.execute.side_effect = [
            SimpleNamespace(data={"ok": True, "commission_id": "commission-001"}),
            SimpleNamespace(data={"ok": True, "duplicate": True, "commission_id": "commission-001"}),
        ]
        payment_id = "payment-retry-stable-001"
        results = []
        with patch.object(partner, "_require_supabase", return_value=sb):
            for _ in range(2):
                results.append(partner.apply_topup_event(
                    referred_user_id=99,
                    source_payment_id=payment_id,
                    payment_amount_rub=1250,
                    purchased_tokens=125,
                    payment_provider="yookassa",
                ))

        self.assertEqual(sb.rpc.call_count, 2)
        self.assertEqual(sb.rpc.call_args_list[0].args[0], "partner_apply_topup_commission_guarded")
        self.assertTrue(results[1]["duplicate"])
        rpc_params = [call.args[1] for call in sb.rpc.call_args_list]
        self.assertEqual(
            [params["p_source_payment_id"] for params in rpc_params],
            [payment_id, payment_id],
        )
        self.assertEqual(
            [params["p_payment_amount_rub"] for params in rpc_params],
            [1250.0, 1250.0],
        )

    def test_empty_partner_rpc_response_fails_closed_for_recovery(self):
        sb = MagicMock()
        sb.rpc.return_value.execute.return_value = SimpleNamespace(data=None)
        with patch.object(partner, "_require_supabase", return_value=sb):
            result = partner.apply_topup_event(
                referred_user_id=99,
                source_payment_id="payment-empty-rpc-001",
                payment_amount_rub=100,
                purchased_tokens=10,
                payment_provider="tbank",
            )
        self.assertEqual(result, {"ok": False, "reason": "invalid_partner_rpc_response"})

    def test_partner_rpc_response_without_boolean_acknowledgement_fails_closed(self):
        sb = MagicMock()
        sb.rpc.return_value.execute.return_value = SimpleNamespace(data={"commission_id": "c-1"})
        with patch.object(partner, "_require_supabase", return_value=sb):
            result = partner.apply_topup_event(
                referred_user_id=99,
                source_payment_id="payment-no-ack-001",
                payment_amount_rub=100,
                purchased_tokens=10,
                payment_provider="tbank",
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "invalid_partner_rpc_response")

    def test_topup_in_token_mode_never_calls_legacy_cash_commission_rpc(self):
        sb = MagicMock()
        for mode in ("tokens", "review"):
            with self.subTest(mode=mode), patch.object(
                partner, "_require_supabase", return_value=sb
            ), patch.object(partner, "partner_rewards_mode", return_value=mode):
                result = partner.apply_topup_event(
                    referred_user_id=99,
                    source_payment_id=f"payment-{mode}-001",
                    payment_amount_rub=100,
                    purchased_tokens=10,
                    payment_provider="tbank",
                )
            self.assertFalse(result["ok"])
            self.assertEqual(
                result["reason"],
                f"partner_rewards_mode_{mode}_requires_verified_settlement",
            )
        sb.rpc.assert_not_called()

    def test_invalid_topup_does_not_call_commission_rpc(self):
        sb = MagicMock()
        with patch.object(partner, "_require_supabase", return_value=sb):
            result = partner.apply_topup_event(
                referred_user_id=99,
                source_payment_id="payment-unique-002",
                payment_amount_rub=0,
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "bad_payment_amount")
        sb.rpc.assert_not_called()

    def test_payout_uses_idempotent_rpc_and_masks_card_for_partner(self):
        sb = MagicMock()
        sb.rpc.return_value.execute.return_value = SimpleNamespace(
            data={"payout_id": "00000000-0000-0000-0000-000000000123", "created": False}
        )
        payout_row = {
            "id": "00000000-0000-0000-0000-000000000123",
            "partner_user_id": 41,
            "amount_rub": 1500,
            "card_number": "4111111111111111",
            "card_last4": "1111",
            "card_holder_name": "Test Partner",
            "status": "pending",
        }
        with patch.object(partner, "_require_supabase", return_value=sb), patch.object(
            partner, "_select_one", return_value=payout_row
        ):
            result = partner.create_partner_payout(
                partner_user_id=41,
                amount_rub=1500,
                card_number="4111111111111111",
                card_holder_name="Test Partner",
                idempotency_key="webpayout_0123456789abcdef",
            )
        self.assertTrue(result["idempotent_replay"])
        self.assertFalse(result["created"])
        self.assertEqual(
            sb.rpc.call_args.args[0], "partner_create_payout_idempotent"
        )
        self.assertEqual(
            sb.rpc.call_args.args[1]["p_idempotency_key"],
            "webpayout_0123456789abcdef",
        )
        self.assertEqual(result["payout"]["card_mask"], "4111 **** **** 1111")
        self.assertNotIn("card_number", result["payout"])

    def test_payout_confirmation_is_scoped_and_fails_closed(self):
        pid = "00000000-0000-0000-0000-000000000123"
        row = dict(id=pid, partner_user_id=41, amount_rub=1500, status="pending", card_last4="1234")
        args = dict(partner_user_id=41, amount_rub=1500, card_number="0000000000001234",
                    card_holder_name="Test Partner")
        key = "test_request_0123456789"
        rpc = dict(payout_id=pid, created=True)
        cases = [(None, "", row), ("bad-id", "", row), (None, key, row),
                 (dict(rpc, created="false"), key, row), (dict(rpc, ok=False), key, row),
                 (dict(payout_id=pid), key, row), ([rpc, rpc], key, row)]
        for patch_row in (None, {"partner_user_id":42}, {"amount_rub":1501}, {"status":"rejected"},
                          {"id":"00000000-0000-0000-0000-000000000124"},
                          {"card_last4":"9999"}, {"card_number":"0000000000011234"}):
            for result, idem in ((pid, ""), (rpc, key)):
                cases.append((result, idem, None if patch_row is None else {**row, **patch_row}))
        for result, idem, record in cases:
            db = MagicMock()
            db.rpc.return_value.execute.return_value.data = result
            with self.subTest(result=result, record=record), patch.object(
                    partner, "_require_supabase", return_value=db), patch.object(
                    partner, "_select_one", return_value=record):
                with self.assertRaisesRegex(RuntimeError, "не подтверждён"):
                    partner.create_partner_payout(**args, idempotency_key=idem)
                db.rpc.assert_called_once()
        for result, idem in ((pid, ""), ([rpc], key)):
            db = MagicMock()
            db.rpc.return_value.execute.return_value.data = result
            with patch.object(partner, "_require_supabase", return_value=db), patch.object(
                    partner, "_select_one", return_value=row) as lookup:
                out = partner.create_partner_payout(**args, idempotency_key=idem)
                lookup.assert_called_once_with("partner_payouts", id=pid, partner_user_id=41)
                self.assertTrue(out["created"])
                self.assertFalse(out["idempotent_replay"])

    def test_missing_keyed_function_never_falls_back_to_unprotected_write(self):
        db = MagicMock()
        db.rpc.return_value.execute.side_effect = RuntimeError("PGRST202 partner_create_payout_idempotent")
        with patch.object(partner, "_require_supabase", return_value=db):
            with self.assertRaisesRegex(partner.PartnerProgramError, "временно недоступна"):
                partner.create_partner_payout(
                    partner_user_id=41, amount_rub=1500, card_number="0000000000001234",
                    card_holder_name="Test Partner", idempotency_key="webpayout_0123456789abcdef")
        db.rpc.assert_called_once()
        self.assertEqual(db.rpc.call_args.args[0], "partner_create_payout_idempotent")
        db.rpc.return_value.execute.assert_called_once()

    def test_terminal_replay_uses_confirmed_telegram_status(self):
        import ast
        from pathlib import Path
        tree = ast.parse(Path("main.py").read_text())
        tree.body = [f for f in tree.body if isinstance(f, ast.FunctionDef)
                     and f.name in {"_partner_payout_status_label", "_partner_payout_receipt_text"}]
        scope = {"Any": object}
        exec(compile(tree, "main.py", "exec"), scope)
        pid = "00000000-0000-0000-0000-000000000123"
        for status, label in (("rejected", "Отклонено"), ("cancelled", "Отменено"),
                              ("canceled", "Отменено"), ("paid", "Выплачено"),
                              ("processing", "В обработке"), ("pending", "Ожидает")):
            db = MagicMock()
            db.rpc.return_value.execute.return_value.data = dict(payout_id=pid, created=False)
            row = dict(id=pid, partner_user_id=41, amount_rub=1500, status=status, card_last4="1234")
            with patch.object(partner, "_require_supabase", return_value=db), patch.object(
                    partner, "_select_one", return_value=row):
                out = partner.create_partner_payout(
                    partner_user_id=41, amount_rub=1500, card_number="0000000000001234",
                    card_holder_name="Test Partner", idempotency_key="webpayout_0123456789abcdef")
            self.assertFalse(out["created"])
            text = scope["_partner_payout_receipt_text"](out)
            self.assertIn(label, text)
            self.assertIn("Новая заявка не создана", text)
            self.assertNotIn("0000000000001234", text)
            db.rpc.assert_called_once()

    def test_payout_errors_do_not_echo_payment_details(self):
        import ast
        import asyncio
        from pathlib import Path
        from unittest.mock import AsyncMock

        class HttpError(Exception):
            def __init__(self, status_code, detail):
                self.status_code, self.detail = status_code, detail

        def function(path, name):
            return next(f for f in ast.parse(Path(path).read_text()).body
                        if isinstance(f, ast.AsyncFunctionDef) and f.name == name)

        endpoint = function("app/routers/partner_program_api.py", "partner_create_payout")
        endpoint.decorator_list = []
        endpoint.args.defaults = []
        handler = function("main.py", "_partner_payout_handle_text_state")
        # Run the actual exception handlers without invoking Telegram or the RPC.
        block = next(t for t in ast.walk(handler) if isinstance(t, ast.Try)
                     and "create_partner_payout" in ast.unparse(t.body[0]))
        block.body = ast.parse("raise injected").body
        handler.body = [block]
        scope = dict(HTTPException=HttpError, PartnerProgramError=partner.PartnerProgramError,
                     _uid_from_user=lambda user: 41, tg_send_message=AsyncMock())
        tree = ast.Module(body=[endpoint, handler], type_ignores=[])
        exec(compile("from __future__ import annotations\n" + ast.unparse(tree), "handlers", "exec"), scope)
        payload = SimpleNamespace(amount_rub=1500, card_number="0000000000001234",
                                  card_holder_name="PrivateName", comment="PrivateMemo",
                                  idempotency_key="private_request_key")
        sensitive = "sql_debug 0000000000001234 PrivateName PrivateMemo private_request_key"
        for error, status in ((RuntimeError(sensitive), 500),
                              (partner.PartnerProgramError(sensitive), 400),
                              (RuntimeError("bad_card " + sensitive), 400)):
            scope["injected"] = error
            scope["create_partner_payout"] = MagicMock(side_effect=error)
            with self.assertRaises(HttpError) as caught:
                asyncio.run(scope[endpoint.name](payload, MagicMock(), {}))
            self.assertEqual(caught.exception.status_code, status)
            sender = scope["tg_send_message"]
            sender.reset_mock()
            asyncio.run(scope[handler.name](41, 41, ""))
            sender.assert_awaited_once()
            for word in sensitive.split():
                self.assertNotIn(word, caught.exception.detail)
                self.assertNotIn(word, str(sender.await_args))

    def test_payout_http_validation_never_echoes_request_input(self):
        import ast
        import asyncio
        from pathlib import Path
        import httpx
        from fastapi import FastAPI

        tree = ast.parse(Path("app/routers/partner_program_api.py").read_text())
        tree.body = [node for node in tree.body if (
            isinstance(node, ast.ImportFrom) and node.module in {
                "typing", "fastapi", "fastapi.routing", "fastapi.exceptions", "pydantic"}
            or isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef)) and node.name in {
                "PartnerRoute", "PayoutCreatePayload", "partner_create_payout"}
            or isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "router"
        )]
        create = MagicMock(return_value={"ok": True, "created": False, "payout": {
            "id": "p1", "amount_rub": 1500, "status": "paid", "card_last4": "1234",
            "admin_note": "internal", "comment": "private", "card_holder_name": "private",
            "card_number": "0000000000001234"}})
        scope = dict(create_partner_payout=create, get_current_workspace_user=lambda: {"id": 41},
                     _uid_from_user=lambda user: 41, PartnerProgramError=partner.PartnerProgramError)
        exec(compile(tree, "partner_api", "exec", dont_inherit=True), scope)
        @scope["router"].get("/validation-control")
        async def control(page: int):
            return page

        app = FastAPI()
        app.include_router(scope["router"])

        async def exercise():
            path = "/api/partner/payouts"
            valid = dict(amount_rub=1500, card_number="0000000000001234",
                         card_holder_name="PrivateName", comment="PrivateMemo")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://test") as client:
                for patch_data in ({"card_number": "TESTSECRET"}, {"card_holder_name": "BAD"},
                                   {"amount_rub": "PrivateValue"}, {"idempotency_key": "PrivateKey"},
                                   {"comment": "x"*501}, {"card_number": None}):
                    response = await client.post(path, json={**valid, **patch_data})
                    self.assertEqual(response.status_code, 422)
                    self.assertEqual(response.json(), {"detail": "Проверьте сумму, реквизиты и данные заявки."})
                malformed = await client.post(path, content=b'{"card_number":"TESTSECRET"',
                                              headers={"Content-Type": "application/json"})
                self.assertEqual(malformed.status_code, 422)
                self.assertEqual(malformed.json(), response.json())
                control = await client.get("/api/partner/validation-control?page=bad")
                self.assertEqual(control.status_code, 422)
                self.assertIsInstance(control.json()["detail"], list)
                create.assert_not_called()
                success = await client.post(path, json=valid)
                self.assertEqual(success.status_code, 200)
                self.assertEqual(success.json()["payout"], {
                    "id": "p1", "amount_rub": 1500, "status": "paid", "card_last4": "1234"})
                create.assert_called_once()

        asyncio.run(exercise())

    def test_history_and_queued_rejection_keep_admin_note_private(self):
        import ast
        import asyncio
        from pathlib import Path
        from unittest.mock import AsyncMock

        row = dict(id="fixture-id", partner_user_id=41, amount_rub=1500, status="rejected",
                   card_last4="0000000000001234", card_holder_name="PrivateName",
                   comment="PrivateMemo", admin_note="InternalNote")
        db = MagicMock()
        def table(name):
            query = MagicMock()
            query.select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = (
                [row] if name == "partner_payouts" else [])
            return query
        db.table.side_effect = table
        with patch.object(partner, "_require_supabase", return_value=db), patch.object(
                partner, "_count", return_value=0), patch.object(
                partner, "ensure_partner_profile", return_value={"user_id": 41}), patch.object(
                partner, "_ensure_partner_balance", return_value={}):
            history = partner.get_partner_dashboard(41)["payouts"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["card_last4"], "")
        self.assertEqual(partner.serialize_payout(row)["card_mask"], "")
        self.assertEqual(partner.serialize_payout(row, include_sensitive=True)["admin_note"], "InternalNote")

        tree = ast.parse(Path("worker_chat.py").read_text())
        tree.body = [f for f in tree.body if isinstance(f, ast.AsyncFunctionDef)
                     and f.name == "process_partner_event"]
        sender = AsyncMock()
        scope = dict(asyncio=asyncio, _job_kind=lambda job: job["kind"], tg_send_message=sender,
                     _resolve_partner_telegram_user_id=lambda uid: 81)
        exec(compile("from __future__ import annotations\n" + ast.unparse(tree), "worker", "exec"), scope)
        asyncio.run(scope["process_partner_event"]({"kind": "partner_payout_status", "payout": row}))
        sender.assert_awaited_once()
        self.assertIn("отклонена", sender.await_args.args[1])
        for private in ("PrivateName", "PrivateMemo", "InternalNote", row["card_last4"]):
            self.assertNotIn(private, str(history))
            self.assertNotIn(private, str(sender.await_args))

    def test_payout_rejects_invalid_idempotency_key_before_rpc(self):
        sb = MagicMock()
        with patch.object(partner, "_require_supabase", return_value=sb):
            with self.assertRaises(partner.PartnerProgramError):
                partner.create_partner_payout(
                    partner_user_id=41,
                    amount_rub=1500,
                    card_number="4111111111111111",
                    card_holder_name="Test Partner",
                    idempotency_key="short",
                )
        sb.rpc.assert_not_called()

    def test_payout_minimum_is_enforced_before_rpc(self):
        sb = MagicMock()
        with patch.object(partner, "_require_supabase", return_value=sb):
            with self.assertRaises(partner.PartnerProgramError):
                partner.create_partner_payout(
                    partner_user_id=41,
                    amount_rub=999,
                    card_number="4111111111111111",
                    card_holder_name="Test Partner",
                )
        sb.rpc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
