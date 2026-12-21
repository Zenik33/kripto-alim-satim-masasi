
import os
import re
import json
import time
import hashlib
import requests
import pymupdf

from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urljoin, quote, unquote
from html.parser import HTMLParser

VERSION = "2.2"

TJK_URL = (
    "https://www.tjk.org/TR/YarisSever/Info/Page/"
    "GunlukYarisProgrami"
)

CDN_URL = "https://medya-cdn.tjk.org"

STATE_FILE = "tjk_state.json"
TR = ZoneInfo("Europe/Istanbul")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9"
}

# TJK resmi programlarında kullanılan hipodrom adları.
TRACKS = [
    "Adana",
    "Ankara",
    "Antalya",
    "Bursa",
    "Diyarbakır",
    "Elazığ",
    "İstanbul",
    "İzmir",
    "Kocaeli",
    "Şanlıurfa"
]

POINTS = {
    "1": 100,
    "2": 85,
    "3": 72,
    "4": 60,
    "5": 48,
    "6": 36,
    "7": 24,
    "8": 12,
    "9": 5,
    "0": 0
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return

        for key, value in attrs:
            if key.lower() == "href" and value:
                self.links.append(value)


def now():
    return datetime.now(TR)


def clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def normalize(value):
    value = clean(value).upper()

    replacements = {
        "İ": "I",
        "Ş": "S",
        "Ğ": "G",
        "Ü": "U",
        "Ö": "O",
        "Ç": "C"
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    return value


def telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram token veya chat ID eksik.")
        return False

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    try:
        response = SESSION.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=30
        )

        response.raise_for_status()
        result = response.json()

        if not result.get("ok"):
            print("Telegram API hatası:", result)
            return False

        return True

    except Exception as error:
        print("Telegram gönderim hatası:", error)
        return False


def send_long_message(message):
    limit = 3800
    parts = []

    while len(message) > limit:
        cut = message.rfind("\n", 0, limit)

        if cut < 100:
            cut = limit

        parts.append(message[:cut])
        message = message[cut:].lstrip()

    if message:
        parts.append(message)

    for part in parts:
        if not telegram(part):
            return False

    return True


def load_state():
    if not os.path.exists(STATE_FILE):
        return {
            "sent": [],
            "predictions": {}
        }

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        state.setdefault("sent", [])
        state.setdefault("predictions", {})

        return state

    except Exception as error:
        print("Durum dosyası okunamadı:", error)

        return {
            "sent": [],
            "predictions": {}
        }


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )


def get_daily_program_html():
    response = SESSION.get(TJK_URL, timeout=40)
    response.raise_for_status()
    response.encoding = response.apparent_encoding

    print("TJK günlük program sayfasına erişildi.")

    return response.text


def download_pdf(url):
    try:
        response = SESSION.get(url, timeout=45)

        if response.status_code != 200:
            print("PDF HTTP hatası:", response.status_code, url)
            return None

        content = response.content

        if not content.startswith(b"%PDF"):
            print("PDF olmayan yanıt:", url)
            return None

        print("PDF başarıyla indirildi:", url)

        return content

    except Exception as error:
        print("PDF indirme hatası:", error)
        return None


def discover_html_pdfs(html):
    parser = LinkParser()
    parser.feed(html)

    candidates = []

    for href in parser.links:
        url = urljoin(TJK_URL, href)

        if (
            "medya-cdn.tjk.org" in url.lower()
            and ".pdf" in url.lower()
        ):
            candidates.append(url)

    patterns = re.findall(
        r"""https?://[^"'<> ]+?\.pdf(?:\?[^"'<> ]*)?""",
        html,
        flags=re.IGNORECASE
    )

    for url in patterns:
        if (
            "medya-cdn.tjk.org" in url.lower()
            and ".pdf" in url.lower()
        ):
            candidates.append(url)

    return list(dict.fromkeys(candidates))


def discover_official_pdfs(race_date, html=""):
    """
    Önce günlük program sayfasındaki PDF adreslerini kontrol eder.
    Ardından TJK resmi program klasöründe tarih ve hipodrom adına
    göre olası adresleri dener.

    Her adres indirilir ve PDF imzası doğrulanır.
    """

    date_code = race_date.strftime("%Y%m%d")
    year = race_date.strftime("%Y")

    found = {}

    # 1. Günlük program sayfasındaki gerçek PDF bağlantıları.
    if html:
        html_links = discover_html_pdfs(html)

        print(
            "HTML içinden bulunan PDF bağlantısı:",
            len(html_links)
        )

        for url in html_links:
            if date_code not in unquote(url):
                continue

            content = download_pdf(url)

            if content:
                found[url] = content

    # 2. Resmi program klasöründeki tarihli PDF adresleri.
    for track in TRACKS:
        variations = [track]

        if track == "Şanlıurfa":
            variations.append("Sanliurfa")

        elif track == "Diyarbakır":
            variations.append("Diyarbakir")

        elif track == "Elazığ":
            variations
