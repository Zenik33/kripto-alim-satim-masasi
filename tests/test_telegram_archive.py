import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from telegram_archive import append_sent_message, archive_sent_message_safely, telegram_message_metadata


class TelegramArchiveTests(unittest.TestCase):
    def test_archives_confirmed_message_without_credentials_or_chat_id(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "messages.jsonl")
            record = append_sent_message(
                path, "Masa Risk", "Risk raporu", message_id=123,
                sent_at="2026-12-27T20:00:00+00:00",
                now=datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc),
            )
            with open(path, encoding="utf-8") as source:
                saved = json.loads(source.readline())
            self.assertEqual(saved, record)
            self.assertNotIn("token", saved)
            self.assertNotIn("chat_id", saved)

    def test_multiple_chunks_are_distinguishable(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "messages.jsonl")
            for index, chunk in enumerate(("parca 1", "parca 2"), 1):
                append_sent_message(path, "Masa Haberci", chunk, index,
                                    chunk_index=index, chunk_count=2)
            with open(path, encoding="utf-8") as source:
                records = [json.loads(line) for line in source]
            self.assertEqual([item["chunk_index"] for item in records], [1, 2])
            self.assertTrue(all(item["chunk_count"] == 2 for item in records))

    def test_old_and_malformed_records_are_discarded(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "messages.jsonl")
            with open(path, "w", encoding="utf-8") as target:
                target.write('{"sent_at":"2020-01-01T00:00:00+00:00","text":"old"}\n')
                target.write('{broken json}\n')
            now = datetime(2026, 12, 27, tzinfo=timezone.utc)
            append_sent_message(path, "Masa Risk", "new", now=now)
            with open(path, encoding="utf-8") as source:
                records = [json.loads(line) for line in source]
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["text"], "new")

    def test_invalid_metadata_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "messages.jsonl")
            with self.assertRaises(ValueError):
                append_sent_message(path, "", "message")
            with self.assertRaises(ValueError):
                append_sent_message(path, "Bot", "")
            with self.assertRaises(ValueError):
                append_sent_message(path, "Bot", "message", chunk_index=2, chunk_count=1)
            with self.assertRaises(ValueError):
                append_sent_message(path, "Bot", "message", message_id=True)
            with self.assertRaises(ValueError):
                append_sent_message(path, "Bot", "message", sent_at="2026-12-27T20:00:00")
            with self.assertRaisesRegex(ValueError, "boyutu siniri"):
                append_sent_message(path, "Bot", "x" * (64 * 1024 + 1))
            with self.assertRaisesRegex(ValueError, "Bot adi cok uzun"):
                append_sent_message(path, "B" * 129, "message")

    def test_archive_failure_does_not_turn_confirmed_delivery_into_send_failure(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "messages.jsonl")
            os.makedirs(path)
            result = archive_sent_message_safely(path, "Masa Risk", "Telegram already accepted this")
            self.assertFalse(result)
            self.assertTrue(os.path.isdir(path))

    def test_parallel_writers_do_not_lose_archive_records(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "messages.jsonl")
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(
                    lambda i: append_sent_message(path, "Masa Risk", f"message-{i}"),
                    range(40),
                ))
            with open(path, encoding="utf-8") as source:
                records = [json.loads(line) for line in source]
            self.assertEqual(len(records), 40)
            self.assertEqual(
                {item["text"] for item in records},
                {f"message-{i}" for i in range(40)},
            )


    def test_lock_file_is_not_written_into_reports_directory(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "messages.jsonl")
            append_sent_message(path, "Masa Risk", "message")
            self.assertFalse(os.path.exists(path + ".lock"))


    def test_archive_is_capped_at_1000_recent_records(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "messages.jsonl")
            stamp = "2026-12-27T20:00:00+00:00"
            with open(path, "w", encoding="utf-8") as target:
                for index in range(1001):
                    target.write(json.dumps({
                        "sent_at": stamp,
                        "bot": "Masa Risk",
                        "message_id": index + 1,
                        "chunk_index": 1,
                        "chunk_count": 1,
                        "text": f"old-{index}",
                    }) + "\n")
            append_sent_message(
                path, "Masa Risk", "latest",
                now=datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc),
            )
            with open(path, encoding="utf-8") as source:
                records = [json.loads(line) for line in source]
            self.assertEqual(len(records), 1000)
            self.assertEqual(records[0]["text"], "old-2")
            self.assertEqual(records[-1]["text"], "latest")


    def test_extracts_valid_telegram_message_metadata(self):
        message_id, sent_at = telegram_message_metadata({
            "ok": True,
            "result": {"message_id": 42, "date": 1798401600},
        })
        self.assertEqual(message_id, 42)
        self.assertTrue(sent_at.endswith("+00:00"))

    def test_malformed_telegram_metadata_never_raises(self):
        for response in (
            None,
            {},
            {"result": None},
            {"result": []},
            {"result": {"message_id": True, "date": True}},
            {"result": {"message_id": -1, "date": 10 ** 100}},
        ):
            with self.subTest(response=response):
                self.assertEqual(telegram_message_metadata(response), (None, None))


if __name__ == "__main__":
    unittest.main()
