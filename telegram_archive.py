# -*- coding: utf-8 -*-
"""Telegram bot outgoing-message archive; stores message text, never credentials."""
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

ARCHIVE_LIMIT = 1000
ARCHIVE_MAX_AGE_DAYS = 30
ARCHIVE_MAX_MESSAGE_BYTES = 64 * 1024
ARCHIVE_MAX_BOT_NAME_LENGTH = 128


@contextmanager
def _archive_lock(path):
    """Serialize read/modify/replace cycles across threads and processes."""
    lock_key = hashlib.sha256(os.path.abspath(path).encode("utf-8")).hexdigest()
    lock_path = os.path.join(tempfile.gettempdir(), "telegram-archive-" + lock_key + ".lock")
    with open(lock_path, "a+b") as lock_file:
        if os.name == "nt":
            import msvcrt
            lock_file.seek(0)
            if not lock_file.read(1):
                lock_file.seek(0)
                lock_file.write(b"0")
                lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def append_sent_message(path, bot_name, message, message_id=None, sent_at=None,
                        chunk_index=1, chunk_count=1, now=None):
    """Append one confirmed Telegram send; retain bounded, recent JSONL records."""
    if not isinstance(bot_name, str) or not bot_name.strip():
        raise ValueError("Bot adi zorunludur.")
    if len(bot_name.strip()) > ARCHIVE_MAX_BOT_NAME_LENGTH:
        raise ValueError("Bot adi cok uzun.")
    if not isinstance(message, str) or not message:
        raise ValueError("Arsivlenecek mesaj bos olamaz.")
    if len(message.encode("utf-8")) > ARCHIVE_MAX_MESSAGE_BYTES:
        raise ValueError("Arsivlenecek mesaj boyutu siniri asiyor.")
    if not isinstance(chunk_index, int) or isinstance(chunk_index, bool) or chunk_index < 1:
        raise ValueError("Parca numarasi gecersiz.")
    if not isinstance(chunk_count, int) or isinstance(chunk_count, bool) or chunk_count < chunk_index:
        raise ValueError("Parca sayisi gecersiz.")
    if message_id is not None and (
        not isinstance(message_id, int) or isinstance(message_id, bool) or message_id < 1
    ):
        raise ValueError("Telegram mesaj kimligi gecersiz.")

    current = now or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Arsiv zamani saat dilimli olmali.")
    if sent_at is None:
        timestamp = current.astimezone(timezone.utc).isoformat()
    else:
        if not isinstance(sent_at, str):
            raise ValueError("Gonderim zamani metin olmali.")
        try:
            parsed_sent_at = datetime.fromisoformat(sent_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("Gonderim zamani ISO-8601 olmali.") from exc
        if parsed_sent_at.tzinfo is None or parsed_sent_at.utcoffset() is None:
            raise ValueError("Gonderim zamani saat dilimli olmali.")
        timestamp = parsed_sent_at.astimezone(timezone.utc).isoformat()

    record = {
        "sent_at": timestamp,
        "bot": bot_name.strip(),
        "message_id": message_id,
        "chunk_index": chunk_index,
        "chunk_count": chunk_count,
        "text": message,
    }
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    cutoff = current.astimezone(timezone.utc) - timedelta(days=ARCHIVE_MAX_AGE_DAYS)
    temporary = path + ".tmp"
    with _archive_lock(path):
        records = []
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as source:
                for line in source:
                    try:
                        item = json.loads(line)
                        if not isinstance(item, dict):
                            continue
                        stamp = datetime.fromisoformat(item.get("sent_at", "").replace("Z", "+00:00"))
                        if stamp.tzinfo is not None and stamp.astimezone(timezone.utc) >= cutoff:
                            records.append(item)
                    except (ValueError, TypeError, json.JSONDecodeError, AttributeError):
                        continue
        records.append(record)
        records = records[-ARCHIVE_LIMIT:]
        with open(temporary, "w", encoding="utf-8") as target:
            for item in records:
                target.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
        os.replace(temporary, path)
    return record


def archive_sent_message_safely(*args, **kwargs):
    """Best-effort archive after Telegram confirms delivery; never turn delivery into failure."""
    try:
        append_sent_message(*args, **kwargs)
        return True
    except Exception as exc:
        # Telegram has already accepted the message. Raising here could trigger
        # a duplicate send on retry, so preserve delivery success and warn loudly.
        print(f"TELEGRAM ARSIV UYARISI: mesaj gonderildi ancak arsivlenemedi ({type(exc).__name__}: {exc})")
        return False



def telegram_message_metadata(api_response):
    """Return safe message ID and UTC timestamp from a Telegram send response."""
    if not isinstance(api_response, dict):
        return None, None
    result = api_response.get("result")
    if not isinstance(result, dict):
        return None, None

    message_id = result.get("message_id")
    if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id < 1:
        message_id = None

    sent_at = None
    raw_date = result.get("date")
    if isinstance(raw_date, (int, float)) and not isinstance(raw_date, bool):
        try:
            sent_at = datetime.fromtimestamp(raw_date, timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            sent_at = None
    return message_id, sent_at
