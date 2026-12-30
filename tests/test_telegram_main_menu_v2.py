"""Offline contract checks for the optional AstraBot 2.0 menu layout."""
import os
import unittest
from unittest.mock import AsyncMock, patch

import main as bot


class TelegramMainMenuV2Tests(unittest.TestCase):
    def menu(self, enabled, admin=False, center="0", dubbing=False):
        with patch.dict(os.environ, {"NABEX_TG_MAIN_MENU_V2": enabled, "NABEX_TG_GENERATION_CENTER": center}), patch.object(
            bot, "TELEGRAM_BOT_TOKEN", "synthetic-menu-test-secret"
        ), patch.object(bot, "_telegram_workshop_url", return_value=""), patch("video_dubbing.enabled", return_value=dubbing):
            return bot._main_menu_keyboard(is_admin=admin, user_id=101)

    def test_flag_disabled_preserves_legacy_layout(self):
        menu = self.menu("0")
        self.assertEqual([[b["text"] for b in row] for row in menu["keyboard"]], [
            ["ИИ (чат)", "Фото будущего"],
            ["🎬 Видео будущего", "🎵 Музыка будущего"],
            ["🔊 Озвучить текст", "📚 Промпты"],
            ["💰 Баланс", "👤 Кабинет"],
        ])
        self.assertTrue(menu["resize_keyboard"])
        self.assertFalse(menu["one_time_keyboard"])

    def test_preview_preserves_every_existing_button_and_url(self):
        old = self.menu("0")
        new = self.menu("1")
        old_buttons = {b["text"]: b for row in old["keyboard"] for b in row}
        new_buttons = {b["text"]: b for row in new["keyboard"] for b in row}
        self.assertEqual(len(new_buttons), len(old_buttons) + 1)
        canonical = {bot._tg_main_menu_button_alias(k): {**v, "text": bot._tg_main_menu_button_alias(k)}
                     for k, v in new_buttons.items() if k != "❓ Помощь"}
        self.assertEqual(canonical, old_buttons)
        self.assertEqual([b["text"] for b in new["keyboard"][0]], ["📸 Фото будущего", "🎬 Видео будущего"])
        self.assertEqual(new["keyboard"][1][0], {"text": "🧠 ИИ (чат)"})
        self.assertEqual(new["keyboard"][4], [{"text": "❓ Помощь"}])
        self.assertTrue(bot._is_nav_or_menu_text("Помощь"))
        self.assertFalse(bot._is_nav_or_menu_text("сгенерируй видео будущего"))

    def test_decorated_labels_are_exact_navigation_aliases(self):
        for label, canonical in (("📸 Фото будущего", "Фото будущего"),
                                 ("🧠 ИИ (чат)", "ИИ (чат)"),
                                 ("❓ Помощь", "Помощь")):
            for variant in (label, label[0] + "\ufe0f  " + label[1:].strip().upper()):
                with self.subTest(variant=variant):
                    self.assertEqual(bot._tg_main_menu_button_alias(variant), canonical)
                    self.assertTrue(bot._is_nav_or_menu_text(variant))
            prompt = label + " — придумай новый дизайн"
            self.assertEqual(bot._tg_main_menu_button_alias(prompt), prompt)
            self.assertFalse(bot._is_nav_or_menu_text(prompt))

    def test_generation_center_remains_available_with_either_layout(self):
        for enabled in ("0", "1"):
            for admin in (False, True):
                with self.subTest(enabled=enabled, admin=admin):
                    menu = self.menu(enabled, admin=admin, center="1")
                    labels = [button["text"] for row in menu["keyboard"] for button in row]
                    self.assertEqual(labels.count("📂 Мои генерации"), 1)
                    self.assertEqual(labels.count("❓ Помощь"), int(enabled == "1"))
                    self.assertEqual(menu["keyboard"][-3 if admin else -1], [{"text": "📂 Мои генерации"}])

    def test_dubbing_button_is_available_in_both_layouts_when_enabled(self):
        for enabled in ("0", "1"):
            with self.subTest(enabled=enabled):
                rows = self.menu(enabled, dubbing=True)["keyboard"]
                self.assertEqual(rows[2], [{"text": "🌐 Перевести видео"}])
                self.assertEqual(rows[:2] + rows[3:], self.menu(enabled)["keyboard"])
        self.assertTrue(bot._is_nav_or_menu_text("Перевести видео"))
        self.assertTrue(bot._is_nav_or_menu_text("🌐 Перевести видео"))

    def test_admin_only_controls_remain_separate(self):
        public = self.menu("1", admin=False)
        admin = self.menu("1", admin=True)
        self.assertEqual(admin["keyboard"][:-2], public["keyboard"])
        self.assertEqual(admin["keyboard"][-2], [{"text": "📊 Статистика"}, {"text": "📣 Рассылка"}])
        self.assertEqual(admin["keyboard"][-1], [{"text": bot.ADMIN_STARS_200_BUTTON_TEXT}, {"text": "Для Pro"}])

    def test_help_menu_retains_single_emergency_reset(self):
        with patch.dict(os.environ, {"NABEX_TG_MAIN_MENU_V2": "1"}), patch.object(
            bot, "_is_admin", return_value=False
        ), patch.object(bot, "TELEGRAM_BOT_TOKEN", "synthetic-menu-test-secret"):
            main = bot._main_menu_for(101)
            help_menu = bot._help_menu_for(101)
        self.assertEqual(help_menu["keyboard"][:-1], main["keyboard"])
        self.assertEqual(help_menu["keyboard"][-1], [{"text": "🔄 Сбросить генерацию"}])
        self.assertNotIn("🔄 Сбросить генерацию", [b["text"] for row in main["keyboard"] for b in row])


class TelegramMainMenuV2HelpTests(unittest.IsolatedAsyncioTestCase):
    async def test_help_preserves_active_modes_and_never_charges_or_broadcasts(self):
        for index, mode in enumerate(("chat", "seedance_omni", "partner_payout", "admin_broadcast_wait_text", "tts_wait_text"), 1):
            with (
                self.subTest(mode=mode),
                patch.dict(os.environ, {"NABEX_TG_MAIN_MENU_V2": "1"}),
                patch.object(bot, "STATE", {}),
                patch.object(bot, "PROCESSED_MESSAGES", {}),
                patch.object(bot, "_schedule_track_user_activity"),
                patch.object(bot, "_is_admin", return_value=(mode == "admin_broadcast_wait_text")),
                patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
                patch.object(bot, "_partner_payout_handle_text_state", new_callable=AsyncMock) as payout,
                patch.object(bot, "sb_get_user_state") as db,
                patch.object(bot, "sb_clear_user_state") as clear,
                patch.object(bot, "add_tokens") as charge,
                patch.object(bot, "enqueue_job", new_callable=AsyncMock) as enqueue,
                patch.object(bot, "_busy_end") as busy_end,
            ):
                st = bot._ensure_state(101, 101)
                st["mode"] = mode
                st["seedance_omni"] = {"prompt": "keep draft", "image_file_ids": ["ref"]}
                st["seedance_settings"] = {"provider_kind": "seedance25"}
                before = dict(st)
                result = await bot._process_telegram_update_impl({"message": {
                    "message_id": index, "chat": {"id": 101, "type": "private"},
                    "from": {"id": 101}, "text": "❓ Помощь",
                }})
                self.assertEqual(result, {"ok": True})
                self.assertEqual({k: v for k, v in st.items() if k != "ts"},
                                 {k: v for k, v in before.items() if k != "ts"})
                self.assertGreaterEqual(st["ts"], before["ts"])
                send.assert_awaited_once()
                self.assertIn("Текущий режим не сброшен", send.await_args.args[1])
                payout.assert_not_awaited()
                db.assert_not_called()
                clear.assert_not_called()
                charge.assert_not_called()
                enqueue.assert_not_awaited()
                busy_end.assert_not_called()

    async def test_decorated_help_from_stale_keyboard_after_flag_rollback(self):
        with (
            patch.dict(os.environ, {"NABEX_TG_MAIN_MENU_V2": "0"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_is_admin", return_value=False),
            patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
            patch.object(bot, "add_tokens") as charge,
            patch.object(bot, "enqueue_job", new_callable=AsyncMock) as enqueue,
        ):
            await bot._process_telegram_update_impl({"message": {
                "message_id": 1, "chat": {"id": 101, "type": "private"},
                "from": {"id": 101}, "text": "❓ Помощь",
            }})
            send.assert_awaited_once()
            self.assertIn("AstraBot • Помощь", send.await_args.args[1])
            charge.assert_not_called()
            enqueue.assert_not_awaited()

    async def test_help_command_is_supported_without_resetting_state(self):
        with (
            patch.dict(os.environ, {"NABEX_TG_MAIN_MENU_V2": "1"}),
            patch.object(bot, "STATE", {}),
            patch.object(bot, "PROCESSED_MESSAGES", {}),
            patch.object(bot, "_schedule_track_user_activity"),
            patch.object(bot, "_is_admin", return_value=False),
            patch.object(bot, "tg_send_message", new_callable=AsyncMock) as send,
            patch.object(bot, "_partner_payout_handle_text_state", new_callable=AsyncMock) as payout,
        ):
            await bot._process_telegram_update_impl({"message": {
                "message_id": 1, "chat": {"id": 101, "type": "private"},
                "from": {"id": 101}, "text": "/help",
            }})
            send.assert_awaited_once()
            self.assertIn("AstraBot • Помощь", send.await_args.args[1])
            payout.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
