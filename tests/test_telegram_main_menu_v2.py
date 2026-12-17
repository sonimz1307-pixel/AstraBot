"""Offline contract checks for the optional AstraBot 2.0 menu layout."""
import os
import unittest
from unittest.mock import patch

import main as bot


class TelegramMainMenuV2Tests(unittest.TestCase):
    def menu(self, enabled, admin=False):
        with patch.dict(os.environ, {"NABEX_TG_MAIN_MENU_V2": enabled}), patch.object(
            bot, "TELEGRAM_BOT_TOKEN", "synthetic-menu-test-secret"
        ):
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
        self.assertEqual({k:v for k,v in new_buttons.items() if k != "Помощь"}, old_buttons)
        self.assertEqual([b["text"] for b in new["keyboard"][0]], ["Фото будущего", "🎬 Видео будущего"])
        self.assertEqual(new["keyboard"][4], [{"text": "Помощь"}])
        self.assertTrue(bot._is_nav_or_menu_text("Помощь"))
        self.assertFalse(bot._is_nav_or_menu_text("сгенерируй видео будущего"))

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


if __name__ == "__main__":
    unittest.main()
