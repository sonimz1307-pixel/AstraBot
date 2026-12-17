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


if __name__ == "__main__":
    unittest.main()
