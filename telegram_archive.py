# -*- coding: utf-8 -*-
"""Telegram bot outgoing-message archive; stores message text, never credentials."""
import json
import os
from datetime import datetime, timedelta, timezone

ARCHIVE_LIMIT = 1000
ARCHIVE_MAX_AGE_DAYS = 30


def append_sent_message(path, bot_name, message, message_id=None, sent_at=None,
                        chunk_index=1, chunk_count=1, now=None):
    """Append one confirmed Telegram send; retain bounded, recent JSONL records."""
    if not isinstance(bot_name, str) or not bot_name.strip():
        raise ValueError("Bot adi zorunludur.")
    if not isinstance(message, str) or not message:
        raise ValueError("Arsivlenecek mesaj bos olamaz.")
    if not isinstance(chunk_index, int) or isinstance(chunk_index, bool) or chunk_index < 1:
        raise ValueError("Parca numarasi gecersiz.")
    if not isinstance(chunk_count, int) or isinstance(chunk_count, bool) or chunk_count < chunk_index:
        raise ValueError("Parca sayisi gecersiz.")

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Arsiv zamani saat dilimli olmali.")
    timestamp = sent_at or current.astimezone(timezone.utc).isoformat()
    record = {
        "sent_at": timestamp,
        "bot": bot_name.strip(),
        "message_id": message_id if isinstance(message_id, int) else None,
        "chunk_index": chunk_index,
        "chunk_count": chunk_count,
        "text": message,
    }
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    records = []
    cutoff = current.astimezone(timezone.utc) - timedelta(days=ARCHIVE_MAX_AGE_DAYS)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as source:
            for line in source:
                try:
                    item = json.loads(line)
                    stamp = datetime.fromisoformat(item.get("sent_at", ""))
                    if stamp.tzinfo is not None and stamp.astimezone(timezone.utc) >= cutoff:
                        records.append(item)
                except (ValueError, TypeError, json.JSONDecodeError, AttributeError):
                    continue
    records.append(record)
    records = records[-ARCHIVE_LIMIT:]
    temporary = path + ".tmp"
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
