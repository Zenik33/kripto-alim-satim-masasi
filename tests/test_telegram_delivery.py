import unittest

from datetime import datetime, timezone, timedelta

import auxiliary_bots
import scanner
import tjk_auxiliary_bots


class TelegramMessageChunkTests(unittest.TestCase):
    def test_emoji_heavy_messages_respect_utf16_limit_and_preserve_text(self):
        message = ("🏇📈🙂" * 1700) + "\n" + ("Türkçe rapor: " * 700)
        for splitter in (
            scanner.split_telegram_message,
            scanner.split_telegram_message,
            auxiliary_bots.split_telegram_message,
            tjk_auxiliary_bots.split_telegram_message,
        ):
            with self.subTest(splitter=splitter.__module__):
                chunks = splitter(message)
                self.assertGreater(len(chunks), 1)
                self.assertEqual("".join(chunks), message)
                for chunk in chunks:
                    units = len(chunk.encode("utf-16-le")) // 2
                    self.assertLessEqual(units, 3900)

    def test_long_single_line_is_split_without_losing_characters(self):
        message = "🚀" * 5000
        for splitter in (
            scanner.split_telegram_message,
            auxiliary_bots.split_telegram_message,
            tjk_auxiliary_bots.split_telegram_message,
        ):
            chunks = splitter(message)
            self.assertEqual("".join(chunks), message)
            self.assertTrue(all(
                len(chunk.encode("utf-16-le")) // 2 <= 3900
                for chunk in chunks
            ))

    def test_empty_message_returns_no_chunks(self):
        self.assertEqual(scanner.split_telegram_message(""), [])
        self.assertEqual(scanner.split_telegram_message(""), [])
        self.assertEqual(auxiliary_bots.split_telegram_message(""), [])
        self.assertEqual(tjk_auxiliary_bots.split_telegram_message(""), [])

    def test_invalid_limit_is_rejected(self):
        for splitter in (
            scanner.split_telegram_message,
            auxiliary_bots.split_telegram_message,
            tjk_auxiliary_bots.split_telegram_message,
        ):
            for limit in (0, -1, True, 1.5):
                with self.subTest(splitter=splitter.__module__, limit=limit):
                    with self.assertRaises(ValueError):
                        splitter("message", limit)

    def test_crypto_snapshot_freshness_accepts_current_data(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        data = {
            "generated_at": (now - timedelta(minutes=10)).isoformat(),
            "approved_candidates": [],
            "portfolio": {},
        }
        self.assertIs(auxiliary_bots.validate_scan_freshness(data, now), data)

    def test_crypto_snapshot_freshness_rejects_stale_data(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        data = {
            "generated_at": (now - timedelta(minutes=46)).isoformat(),
            "approved_candidates": [],
            "portfolio": {},
        }
        with self.assertRaisesRegex(RuntimeError, "eski"):
            auxiliary_bots.validate_scan_freshness(data, now)

    def test_crypto_snapshot_freshness_rejects_naive_or_future_timestamp(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        base = {"approved_candidates": [], "portfolio": {}}
        naive = dict(base, generated_at="2026-12-27T11:59:00")
        future = dict(
            base,
            generated_at=(now + timedelta(minutes=6)).isoformat(),
        )
        with self.assertRaisesRegex(RuntimeError, "saat dilimi"):
            auxiliary_bots.validate_scan_freshness(naive, now)
        with self.assertRaisesRegex(RuntimeError, "gelecekte"):
            auxiliary_bots.validate_scan_freshness(future, now)

    def test_crypto_snapshot_freshness_rejects_incomplete_payload(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        with self.assertRaisesRegex(RuntimeError, "aday listesi"):
            auxiliary_bots.validate_scan_freshness({
                "generated_at": now.isoformat(),
                "portfolio": {},
            }, now)


if __name__ == "__main__":
    unittest.main()
