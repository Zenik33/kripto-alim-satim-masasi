import unittest

import auxiliary_bots
import tjk_auxiliary_bots


class TelegramMessageChunkTests(unittest.TestCase):
    def test_emoji_heavy_messages_respect_utf16_limit_and_preserve_text(self):
        message = ("🏇📈🙂" * 1700) + "\n" + ("Türkçe rapor: " * 700)
        for splitter in (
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
        self.assertEqual(auxiliary_bots.split_telegram_message(""), [])
        self.assertEqual(tjk_auxiliary_bots.split_telegram_message(""), [])

    def test_invalid_limit_is_rejected(self):
        for splitter in (
            auxiliary_bots.split_telegram_message,
            tjk_auxiliary_bots.split_telegram_message,
        ):
            for limit in (0, -1, True, 1.5):
                with self.subTest(splitter=splitter.__module__, limit=limit):
                    with self.assertRaises(ValueError):
                        splitter("message", limit)


if __name__ == "__main__":
    unittest.main()
