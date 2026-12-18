import os
import unittest
from unittest.mock import Mock, patch

from telegram_seo_attribution import SEO_SOURCES, seo_start_source, record_seo_start


class TestSeoAttribution(unittest.TestCase):
    def test_all_sources(self):
        for source in SEO_SOURCES:
            with self.subTest(source=source):
                self.assertEqual(seo_start_source("/start seo_" + source), source)

    def test_reject_other_payloads(self):
        for text in (None, "/start", "/start ref_ABC", "/start ref-ABC",
                     "/start seo_unknown", "/start seo_home extra",
                     "/startx seo_home", "/start seo_home\n",
                     "/start seo_" + "a" * 100, "/start@other seo_home"):
            with self.subTest(text=text):
                self.assertIsNone(seo_start_source(text))

    def test_disabled_default(self):
        logger = Mock()
        with patch.dict(os.environ, {"NABEX_SEO_START_LOGGING": ""}):
            self.assertFalse(record_seo_start("/start seo_home", chat_type="private",
                                              is_edited=False, logger=logger))
        logger.info.assert_not_called()

    @patch.dict(os.environ, {"NABEX_SEO_START_LOGGING": "1"})
    def test_only_allowlisted_event(self):
        logger = Mock()
        self.assertTrue(record_seo_start("/start seo_models", chat_type="private",
                                         is_edited=False, logger=logger))
        logger.info.assert_called_once_with("nabex_seo_start source=%s", "models")

    @patch.dict(os.environ, {"NABEX_SEO_START_LOGGING": "1"})
    def test_reject_group_edit_and_referral(self):
        logger = Mock()
        for text, chat_type, edited in (("/start seo_home", "group", False),
                                         ("/start seo_home", "private", True),
                                         ("/start ref_ABC", "private", False)):
            self.assertFalse(record_seo_start(text, chat_type=chat_type,
                                              is_edited=edited, logger=logger))
        logger.info.assert_not_called()

    @patch.dict(os.environ, {"NABEX_SEO_START_LOGGING": "1"})
    def test_logging_failure_does_not_break_start(self):
        logger = Mock()
        logger.info.side_effect = RuntimeError("unavailable")
        self.assertFalse(record_seo_start("/start seo_home", chat_type="private",
                                          is_edited=False, logger=logger))



class TestSeoStartIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_real_start_branch_isolation(self):
        import ast
        from pathlib import Path
        from unittest.mock import AsyncMock

        main_path = Path(__file__).resolve().parents[1] / "main.py"
        tree = ast.parse(main_path.read_text(encoding="utf-8"))
        branches = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.If)
            and ast.unparse(node.test) == "incoming_text.startswith('/start')"
            and any(isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Name)
                    and n.func.id == "record_seo_start"
                    for n in ast.walk(node))
        ]
        self.assertEqual(len(branches), 1)
        wrapper = ast.parse("async def invoke():\n    pass\n")
        wrapper.body[0].body = [branches[0]]
        for payload, enabled, expected, partner, bonus in (
            ("/start seo_home", "1", True, False, False),
            ("/start seo_home", "", False, False, True),
            ("/start ref_ABC", "1", False, True, True),
            ("/start seo_unknown", "1", False, False, False),
            ("/start", "1", False, False, False),
            ("/start", "1", False, False, True),
            ("/start", "1", False, False, RuntimeError("unavailable")),
        ):
            with self.subTest(payload=payload, enabled=enabled, bonus=bonus):
                logger = Mock()
                bind = AsyncMock()
                welcome = Mock(side_effect=bonus) if isinstance(bonus, Exception) else Mock(return_value=bonus)
                send = AsyncMock()
                ns = {
                    "incoming_text": payload, "chat": {"type": "private"},
                    "update": {}, "chat_id": 1, "user_id": 1,
                    "UVICORN_LOGGER": logger, "record_seo_start": record_seo_start,
                    "seo_start_source": seo_start_source, "count_seo_start": AsyncMock(),
                    "_set_mode": Mock(), "_help_menu_for": Mock(),
                    "_extract_partner_ref_from_start": Mock(
                        return_value="ABC" if partner else ""),
                    "_enqueue_partner_bind_referral": bind,
                    "grant_welcome_bonus_once": welcome,
                    "tg_send_message": send,
                }
                exec(compile(ast.fix_missing_locations(wrapper), "<start branch>", "exec"), ns)
                with patch.dict(os.environ, {"NABEX_SEO_START_LOGGING": enabled}):
                    self.assertEqual(await ns["invoke"](), {"ok": True})
                self.assertEqual(logger.info.call_count, int(expected))
                self.assertEqual(ns["count_seo_start"].await_count, int(expected))
                self.assertEqual(bind.await_count, int(partner))
                welcome.assert_called_once_with(1)
                send.assert_awaited_once()
                message = send.await_args.args[1]
                self.assertIn("Добро пожаловать в NABEX AI", message)
                self.assertIn("Как начать", message)
                self.assertIn("Баланс", message)
                self.assertEqual("Приветственный бонус начислен!" in message, bonus is True)
                self.assertEqual(send.await_args.kwargs["reply_markup"], ns["_help_menu_for"].return_value)



if __name__ == "__main__":
    unittest.main()
