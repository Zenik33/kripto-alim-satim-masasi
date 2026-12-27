import os
import unittest
from unittest.mock import Mock, patch

import tjk_analiz


class TJKMainTelegramArchiveTests(unittest.TestCase):
    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_ID": "123"})
    @patch("tjk_analiz.archive_sent_message_safely")
    @patch("tjk_analiz.session.post")
    def test_confirmed_message_is_archived_with_telegram_metadata(self, post, archive):
        response = Mock()
        response.json.return_value = {
            "ok": True,
            "result": {"message_id": 456, "date": 1798401600},
        }
        post.return_value = response

        tjk_analiz.telegram_send("TJK raporu")

        archive.assert_called_once()
        args = archive.call_args.args
        self.assertEqual(args[:3], (
            "reports/tjk/telegram_messages.jsonl",
            "TJK Ana Analiz",
            "TJK raporu",
        ))
        self.assertEqual(args[3], 456)
        self.assertTrue(args[4].endswith("+00:00"))
        self.assertEqual(args[5:], (1, 1))

    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_ID": "123"})
    @patch("tjk_analiz.archive_sent_message_safely", return_value=False)
    @patch("tjk_analiz.session.post")
    def test_archive_failure_does_not_fail_confirmed_telegram_delivery(self, post, archive):
        response = Mock()
        response.json.return_value = {
            "ok": True,
            "result": {"message_id": 457, "date": 1798401600},
        }
        post.return_value = response

        self.assertIsNone(tjk_analiz.telegram_send("TJK raporu"))
        archive.assert_called_once()
        post.assert_called_once()

    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_ID": "123"})
    @patch("tjk_analiz.archive_sent_message_safely")
    @patch("tjk_analiz.time.sleep")
    @patch("tjk_analiz.session.post")
    def test_rejected_message_is_not_archived(self, post, sleep, archive):
        response = Mock()
        response.json.return_value = {"ok": False, "description": "rejected"}
        post.return_value = response

        with self.assertRaisesRegex(RuntimeError, "Telegram gönderimi başarısız"):
            tjk_analiz.telegram_send("TJK raporu")

        self.assertEqual(post.call_count, 3)
        archive.assert_not_called()


if __name__ == "__main__":
    unittest.main()
