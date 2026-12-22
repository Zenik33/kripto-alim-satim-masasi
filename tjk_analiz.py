# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZI v7.4
# STANDART PYTHON - EK PAKET GEREKTIRMEZ
#
# SON 5 YIL GECMIS YARIS TARAMASI
# AYNI HIPODROM + KOSU NO + SART + GRUP + MESAFE + PIST + YAS
# DISI / ERKEK AYRI DEGERLENDIRME
# AT KIMLIGI DOGRULANMADAN GECMIS BONUS YOK
# SON 30 GUN GALOP ANALIZI
# AYNI PIST + AYNI MESAFE GALOP KARSILASTIRMASI
# TJK BULTEN SAYFASINDAN RESMI ALTILI BASLANGIC TESPITI
# 1. VE 2. ALTILI AYRI AYRI ANALIZ
# 100 TL ORNEK KUPON
# SIRALI IKILI TAHMINI
# TELEGRAM RAPORU
# GERCEK BAHIS OYNANMAZ
# ============================================================

import os
import re
import json
import time
import hashlib
import urllib.request
import urllib.parse

from html.parser import HTMLParser
from datetime import datetime, timedelta, timezone


VERSION = "7.4"

BASE_URL = "https://tjkbulten.com"
STATE_FILE = "tjk_state.json"

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

ISTANBUL_TZ = timezone(timedelta(hours=3))

TRACKS = {
    "Adana": "adana",
    "Ankara": "ankara",
    "Antalya": "antalya",
    "Bursa": "bursa",
    "İstanbul": "istanbul",
    "İzmir": "izmir",
    "Kocaeli": "kocaeli",
}

YEARS_BACK = 5
HISTORY_DATE_WINDOW = 3
MAX_HISTORY_REQUESTS = 350

REQUEST_TIMEOUT = 25
REQUEST_DELAY = 0.25

MAX_RACE_NUMBER = 15
TELEGRAM_LIMIT = 3900

ALTILI_BUDGET = 100.0

# Ornek hesaplama icin varsayilan birim fiyat.
# Gercek resmi fiyat degisebilir.
ALTILI_UNIT_PRICE = 1.25

ALTILI_MAX_HORSES_PER_LEG = 5
ALTILI_MAX_SCORE_GAP = 12.0

GALOP_DAYS = 30
GALOP_WEIGHT = 0.20
BASE_WEIGHT = 0.80

# Gecmis kosu verisi puan bonusu olarak kullanilmaz.
# Kimlik numarasi olmadan ayni isimli atlar ayni at kabul edilmez.


# ============================================================
# GENEL YARDIMCILAR
# ============================================================

def now_tr():
    return datetime.now(ISTANBUL_TZ)


def normalize_text(value):
    value = str(value or "")
    value = value.replace("\xa0", " ")
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize_key(value):
    value = normalize_text(value)

    replacements = {
        "İ": "i", "I": "i", "ı": "i",
        "Ş": "s", "ş": "s",
        "Ğ": "g", "ğ": "g",
        "Ü": "u", "ü": "u",
        "Ö": "o", "ö": "o",
        "Ç": "c", "ç": "c",
        "Â": "a", "â": "a",
        "Î": "i", "î": "i",
        "Û": "u", "û": "u",
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    value = value.lower().replace("\u0307", "")
    return re.sub(r"\s+", " ", value).strip()


def clean_number(value):
    value = normalize_text(value)
    value = value.replace(",", ".")

    match = re.search(r"-?\d+(?:\.\d+)?", value)

    if not match:
        return None

    try:
        return float(match.group(0))
    except ValueError:
        return None


def parse_date(value):
    value = normalize_text(value)

    formats = (
        "%d.%m.%Y",
        "%d/%m/%Y",
        "%Y-%m-%d",
        "%d-%m-%Y",
    )

    for fmt in formats:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass

    return None


def date_slug(value):
    months = {
        1: "ocak",
        2: "subat",
        3: "mart",
        4: "nisan",
        5: "mayis",
        6: "haziran",
        7: "temmuz",
        8: "agustos",
        9: "eylul",
        10: "ekim",
        11: "kasim",
        12: "aralik",
    }

    return (
        f"{value.day}-"
        f"{months[value.month]}-"
        f"{value.year}"
    )


def request_url(url):
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": (
            "text/html,application/xhtml+xml,"
            "application/xml;q=0.9,*/*;q=0.8"
        ),
        "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Referer": BASE_URL + "/",
        "Connection": "close",
    }

    request = urllib.request.Request(
        url,
        headers=headers,
    )

    try:
        with urllib.request.urlopen(
            request,
            timeout=REQUEST_TIMEOUT,
        ) as response:

            raw = response.read()

            charset = (
                response.headers.get_content_charset()
                or "utf-8"
            )

            try:
                result = raw.decode(
                    charset,
                    errors="replace",
                )
            except LookupError:
                result = raw.decode(
                    "utf-8",
                    errors="replace",
                )

            if len(result) < 100:
                return ""

            return result

    except Exception as exc:
        print(f"Baglanti hatasi: {url} | {exc}")
        return ""


def unique_list(values):
    result = []
    seen = set()

    for value in values:
        key = normalize_key(value)

        if key and key not in seen:
            seen.add(key)
            result.append(value)

    return result


# ============================================================
# HTML TABLO OKUYUCU
# ============================================================

class TableParser(HTMLParser):

    def __init__(self):
        super().__init__(convert_charrefs=True)

        self.tables = []

        self.current_table = None
        self.current_row = None
        self.current_cell = None

        self.current_link = None

        self.outside_text = []
        self.page_text = []
        self.headings = []

        self.current_heading = None

        self.table_depth = 0

    def handle_starttag(self, tag, attrs):

        if tag in ("h1", "h2", "h3", "h4"):
            self.current_heading = ""

        if tag == "table":

            if self.current_table is None:

                if self.tables:
                    previous = self.tables[-1]

                    if previous.get("after") is None:
                        previous["after"] = normalize_text(
                            " ".join(self.outside_text)
                        )

                self.current_table = {
                    "rows": [],
                    "context_before": normalize_text(
                        " ".join(self.outside_text)
                    ),
                    "after": None,
                }

                self.outside_text = []

            self.table_depth += 1

        elif tag == "tr" and self.current_table is not None:
            self.current_row = []

        elif tag in ("td", "th") and self.current_row is not None:
            self.current_cell = {
                "text": "",
                "tag": tag,
                "links": [],
            }

        elif tag == "a" and self.current_cell is not None:
            self.current_link = ""

    def handle_data(self, data):

        value = normalize_text(data)

        if not value:
            return

        self.page_text.append(value)

        if self.current_table is None:
            self.outside_text.append(value)

        if self.current_heading is not None:
            self.current_heading += " " + value

        if self.current_cell is not None:
            self.current_cell["text"] += " " + value

        if self.current_link is not None:
            self.current_link += " " + value

    def handle_endtag(self, tag):

        if tag == "a" and self.current_link is not None:

            link_text = normalize_text(self.current_link)

            if self.current_cell is not None and link_text:
                self.current_cell["links"].append(link_text)

            self.current_link = None

        elif tag in ("td", "th") and self.current_cell is not None:

            self.current_cell["text"] = normalize_text(
                self.current_cell["text"]
            )

            self.current_row.append(self.current_cell)
            self.current_cell = None

        elif tag == "tr" and self.current_row is not None:

            if self.current_table is not None and self.current_row:
                self.current_table["rows"].append(
                    self.current_row
                )

            self.current_row = None

        elif tag == "table" and self.current_table is not None:

            self.table_depth = max(
                0,
                self.table_depth - 1,
            )

            if self.table_depth == 0:

                if self.current_table["rows"]:
                    self.tables.append(self.current_table)

                self.current_table = None

        elif tag in ("h1", "h2", "h3", "h4"):

            if self.current_heading:
                self.headings.append(
                    normalize_text(self.current_heading)
                )

            self.current_heading = ""

    def close(self):
        super().close()

        if self.tables:
            last = self.tables[-1]

            if last.get("after") is None:
                last["after"] = normalize_text(
                    " ".join(self.outside_text)
                )


def parse_html(html):

    parser = TableParser()

    try:
        parser.feed(html)
        parser.close()

    except Exception as exc:
        print(f"HTML okuma uyarisi: {exc}")

    return {
        "tables": parser.tables,
        "headings": parser.headings,
        "text": normalize_text(
            " ".join(parser.page_text)
        ),
    }


# ============================================================
# YARIS BILGISI
# ============================================================

def detect_race_number(text, fallback=None):

    text = normalize_key(text)

    patterns = [
        r"(\d+)\s*\.?\s*kosu",
        r"kosu\s*(\d+)",
        r"race\s*(\d+)",
        r"(\d+)\s*\.?\s*ayak",
    ]

    for pattern in patterns:

        match = re.search(pattern, text)

        if match:
            number = int(match.group(1))

            if 1 <= number <= MAX_RACE_NUMBER:
                return number

    return fallback


def detect_distance(text):

    text = normalize_key(text)

    match = re.search(
        r"\b(\d{3,4})\s*(?:m|metre)\b",
        text,
    )

    if match:

        value = int(match.group(1))

        if 800 <= value <= 4000:
            return value

    return None


def detect_surface(text):

    text = normalize_key(text)

    if "sentetik" in text or "synthetic" in text:
        return "sentetik"

    if re.search(r"\bcim\b|\bgrass\b", text):
        return "cim"

    if re.search(r"\bkum\b|\bdirt\b", text):
        return "kum"

    return "bilinmiyor"


def detect_condition(text):

    text = normalize_key(text)

    patterns = [
        (r"\bhandikap\s*[-/]?\s*(\d+)", "handikap"),
        (r"\bsatis\s*[-/]?\s*(\d+)", "satis"),
        (r"\bmaiden\b", "maiden"),
        (r"\bkv\s*[-/]?\s*(\d+)", "kv"),
        (r"\bsartli\s*[-/]?\s*(\d+)", "sartli"),
        (r"\bacik\s*[-/]?\s*(\d+)", "acik"),
    ]

    for pattern, kind in patterns:

        match = re.search(pattern, text)

        if match:
            return f"{kind} {match.group(1)}"

    if re.search(r"\bmaiden\b", text):
        return "maiden"

    return "belirtilmedi"


def detect_race_grade(text):

    text = normalize_key(text)

    match = re.search(
        r"\b(?:grup\s*|g\s*)([1-3])\b",
        text,
    )

    if match:
        return "G" + match.group(1)

    return "belirtilmedi"


def detect_age_category(text):

    text = normalize_key(text)

    if re.search(
        r"\b4\s*(?:ve\s*yukari|\+)\s*yas",
        text,
    ):
        return "4+ yas"

    if re.search(
        r"\b3\s*(?:ve\s*yukari|\+)\s*yas",
        text,
    ):
        return "3+ yas"

    match = re.search(
        r"\b([2-9])\s*yasli\b",
        text,
    )

    if match:
        return match.group(1) + " yas"

    match = re.search(
        r"\b([2-9])\s*yas\b",
        text,
    )

    if match:
        return match.group(1) + " yas"

    return "belirtilmedi"


def detect_race_gender(text):

    text = normalize_key(text)

    if re.search(r"\bdisi\b|\bdisiler\b", text):
        return "disi"

    if re.search(r"\berkek\b|\berkekler\b", text):
        return "erkek"

    return "karisik veya belirtilmedi"


def detect_horse_gender(age_text):

    value = normalize_key(age_text)

    # TJK yas kodlarinda y sonrasindaki d/k harfi
    # cinsiyet bilgisini tasir.
    #
    # Ornek:
    # 3yda -> disi
    # 3yka -> erkek
    # 3yde -> disi
    # 3yke -> erkek

    match = re.search(
        r"\d+y([dk])",
        value,
    )

    if match:
        return (
            "disi"
            if match.group(1) == "d"
            else "erkek"
        )

    words = value.split()

    if words:

        if "disi" in words:
            return "disi"

        if "erkek" in words:
            return "erkek"

    return "belirtilmedi"


def race_metadata_from_text(text):

    return {
        "condition": detect_condition(text),
        "grade": detect_race_grade(text),
        "distance": detect_distance(text),
        "surface": detect_surface(text),
        "age_category": detect_age_category(text),
        "race_gender": detect_race_gender(text),
    }


# ============================================================
# TABLO BASLIKLARI VE AT SATIRLARI
# ============================================================

def get_cell_texts(row):

    return [
        normalize_text(cell.get("text", ""))
        for cell in row
    ]


def find_header_map(rows):

    aliases = {
        "horse": [
            "at ismi",
            "at adi",
            "horse name",
        ],
        "number": [
            "no",
            "numara",
        ],
        "jockey": [
            "jokey",
            "jockey",
            "binici",
        ],
        "weight": [
            "kilo",
            "kg",
            "weight",
        ],
        "hp": [
            "hnd",
            "hp",
            "handikap puani",
        ],
        "age": [
            "yas",
            "age",
        ],
        "odds": [
            "ganyan",
            "oran",
            "odds",
        ],
        "form": [
            "son 6",
            "son6",
            "form",
            "son kosular",
        ],
    }

    for row_index, row in enumerate(rows[:15]):

        cells = [
            normalize_key(x)
            for x in get_cell_texts(row)
        ]

        mapping = {}

        for field, names in aliases.items():

            for index, cell in enumerate(cells):

                if any(
                    cell == name or name in cell
                    for name in names
                ):
                    mapping[field] = index
                    break

        if "horse" in mapping:
            return row_index, mapping

    return None, {}


def looks_like_horse_name(value):

    value = normalize_text(value)
    key = normalize_key(value)

    if len(value) < 2 or len(value) > 100:
        return False

    if re.fullmatch(r"[\d.,:/\-]+", value):
        return False

    excluded = {
        "at ismi",
        "at adi",
        "at",
        "jokey",
        "kilo",
        "handikap",
        "ganyan",
        "program",
        "kosu",
        "yas",
        "son 6",
        "hp",
        "no",
        "puan",
        "agf",
    }

    if key in excluded:
        return False

    return True


def parse_horse_row(row, mapping):

    cells = get_cell_texts(row)

    horse_index = mapping.get("horse")

    if horse_index is None or horse_index >= len(cells):
        return None

    horse_cell = row[horse_index]

    links = horse_cell.get("links", [])

    horse_name = normalize_text(
        links[0] if links else cells[horse_index]
    )

    if not looks_like_horse_name(horse_name):
        return None

    def value(field):

        index = mapping.get(field)

        if index is None or index >= len(cells):
            return ""

        return cells[index]

    age = value("age")

    return {
        "name": horse_name,
        "number": value("number"),
        "age": age,
        "gender": detect_horse_gender(age),
        "weight": clean_number(value("weight")),
        "hp": clean_number(value("hp")),
        "odds": clean_number(value("odds")),
        "form": value("form"),
        "jockey": value("jockey") or "-",
        "base_score": 0.0,
        "galop_score": None,
        "score": 0.0,
        "galop": None,
        "historical_match": False,
    }


# ============================================================
# RESMI ALTILI BASLANGICLARI
# ============================================================

def detect_official_alt6_markers(text):

    text = normalize_key(text)

    markers = []

    patterns = [
        (
            r"\b1\s*\.?\s*6'?li\s*ganyan\s*"
            r"bu\s*kosudan\s*baslar",
            1,
        ),
        (
            r"\b2\s*\.?\s*6'?li\s*ganyan\s*"
            r"bu\s*kosudan\s*baslar",
            2,
        ),
    ]

    for pattern, alt_no in patterns:

        if re.search(pattern, text):
            markers.append(alt_no)

    return markers


def parse_races_from_page(
    html,
    track,
    date_value,
):

    parsed = parse_html(html)

    races = []
    official_alt6 = []

    race_table_index = 0

    for table in parsed["tables"]:

        rows = table.get("rows", [])

        if len(rows) < 3:
            continue

        header_index, mapping = find_header_map(rows)

        if header_index is None:
            continue

        horses = []

        for row in rows[header_index + 1:]:

            horse = parse_horse_row(
                row,
                mapping,
            )

            if horse:
                horses.append(horse)

        if len(horses) < 2:
            continue

        race_table_index += 1

        context = normalize_text(
            table.get("context_before", "")
        )

        race_number = detect_race_number(
            context,
            fallback=race_table_index,
        )

        if race_number is None:
            continue

        metadata = race_metadata_from_text(context)

        race = {
            "track": track,
            "date": date_value.isoformat(),
            "race_no": race_number,
            "condition": metadata["condition"],
            "grade": metadata["grade"],
            "distance": metadata["distance"],
            "surface": metadata["surface"],
            "age_category": metadata["age_category"],
            "race_gender": metadata["race_gender"],
            "horses": horses,
        }

        races.append(race)

        # Altılı baslangic bilgisi, ilgili kosu tablosundan
        # sonraki metin bolumunde yer alir.
        after_text = table.get("after", "")

        markers = detect_official_alt6_markers(
            after_text
        )

        for alt_no in markers:

            official_alt6.append({
                "track": track,
                "date": date_value.isoformat(),
                "alt_no": alt_no,
                "start_race": race_number,
            })

    unique_races = {}

    for race in races:

        key = (
            race["track"],
            race["race_no"],
        )

        old = unique_races.get(key)

        if old is None:
            unique_races[key] = race

        elif len(race["horses"]) > len(old["horses"]):
            unique_races[key] = race

    result = list(unique_races.values())

    result.sort(
        key=lambda item: item["race_no"]
    )

    unique_markers = {}

    for marker in official_alt6:

        key = (
            marker["track"],
            marker["alt_no"],
            marker["start_race"],
        )

        unique_markers[key] = marker

    return result, list(unique_markers.values())


# ============================================================
# GUNLUK PROGRAM
# ============================================================

def merge_races(existing, incoming):

    merged = {}

    for race in list(existing) + list(incoming):

        key = (
            race.get("track"),
            int(race.get("race_no", 0)),
        )

        old = merged.get(key)

        if old is None:
            merged[key] = race
            continue

        old_count = len(old.get("horses", []))
        new_count = len(race.get("horses", []))

        if new_count > old_count:
            merged[key] = race

    result = list(merged.values())

    result.sort(
        key=lambda item: item["race_no"]
    )

    return result


def merge_alt6_markers(existing, incoming):

    merged = {}

    for marker in list(existing) + list(incoming):

        key = (
            marker["track"],
            marker["alt_no"],
            marker["start_race"],
        )

        merged[key] = marker

    return list(merged.values())


def fetch_track_program(track, slug, date_value):

    url = (
        f"{BASE_URL}/"
        f"{urllib.parse.quote(slug)}/"
        f"{date_slug(date_value)}"
    )

    print(f"Program taraniyor: {track} | {url}")

    html = request_url(url)

    if not html:
        print(f"{track}: Program sayfasi okunamadi.")
        return [], []

    races, markers = parse_races_from_page(
        html,
        track,
        date_value,
    )

    print(
        f"{track}: {len(races)} kosu, "
        f"{len(markers)} resmi Altılı baslangic isareti."
    )

    time.sleep(REQUEST_DELAY)

    return races, markers


def fetch_today_program(date_value):

    all_races = []
    all_markers = []

    for track, slug in TRACKS.items():

        try:

            races, markers = fetch_track_program(
                track,
                slug,
                date_value,
            )

            all_races.extend(races)
            all_markers.extend(markers)

        except Exception as exc:

            print(
                f"{track} program hatasi: {exc}"
            )

    return (
        merge_races([], all_races),
        merge_alt6_markers([], all_markers),
    )


# ============================================================
# GALOP ANALIZI
# ============================================================

def galop_surface(value):

    value = normalize_key(value)

    if "sentetik" in value or "synthetic" in value:
        return "sentetik"

    if "cim" in value or "grass" in value:
        return "cim"

    if "kum" in value or "dirt" in value:
        return "kum"

    return "bilinmiyor"


def parse_galop_time(value):

    value = normalize_text(value)

    if not value or value in ("-", "—", "–"):
        return None

    value = value.replace(",", ".")

    # 0.28.40 veya 28.40 gibi olasi yazimlar.
    match = re.search(
        r"(?:(\d+)\.)?(\d{1,2})\.(\d{1,2})$",
        value,
    )

    if match:

        minutes = int(match.group(1) or 0)
        seconds = int(match.group(2))
        hundredths = int(match.group(3))

        return (
            minutes * 60
            + seconds
            + hundredths / 100
        )

    match = re.search(
        r"(\d{1,2})\s*:\s*(\d{1,2})",
        value,
    )

    if match:

        return (
            int(match.group(1)) * 60
            + int(match.group(2))
        )

    numbers = re.findall(r"\d+", value)

    try:

        if len(numbers) >= 3:

            return (
                int(numbers[-3]) * 60
                + int(numbers[-2])
                + int(numbers[-1]) / 100
            )

        if len(numbers) == 2:

            return (
                int(numbers[0])
                + int(numbers[1]) / 100
            )

        if len(numbers) == 1:
            return float(numbers[0])

    except (ValueError, TypeError):
        return None

    return None


def find_galop_header(rows):

    aliases = {
        "horse": [
            "at adi",
            "at ismi",
            "at",
            "horse",
        ],
        "date": [
            "galop tarihi",
            "tarih",
        ],
        "jockey": [
            "galop jokeyi",
            "jokey",
        ],
        "surface": [
            "pist",
            "zemin",
        ],
        "400": [
            "400 m",
            "400m",
            "400",
        ],
        "600": [
            "600 m",
            "600m",
            "600",
        ],
        "800": [
            "800 m",
            "800m",
            "800",
        ],
        "1000": [
            "1000 m",
            "1000m",
            "1000",
        ],
    }

    for row_index, row in enumerate(rows[:15]):

        cells = [
            normalize_key(x)
            for x in get_cell_texts(row)
        ]

        mapping = {}

        for field, names in aliases.items():

            for index, cell in enumerate(cells):

                if any(
                    cell == name
                    for name in names
                ):
                    mapping[field] = index
                    break

        if "horse" in mapping and "date" in mapping:
            return row_index, mapping

    return None, {}


def parse_galop_row(
    row,
    mapping,
    track,
    today,
):

    cells = get_cell_texts(row)

    def get(field):

        index = mapping.get(field)

        if index is None or index >= len(cells):
            return ""

        return cells[index]

    horse_name = get("horse")

    if not looks_like_horse_name(horse_name):
        return None

    galop_date = parse_date(get("date"))

    if not galop_date:
        return None

    days_old = (
        today - galop_date
    ).days

    if days_old < 0 or days_old > GALOP_DAYS:
        return None

    surface = galop_surface(
        get("surface")
    )

    distances = {}

    for distance in (400, 600, 800, 1000):

        seconds = parse_galop_time(
            get(str(distance))
        )

        if seconds is not None and seconds > 0:
            distances[distance] = seconds

    if not distances:
        return None

    return {
        "name": horse_name,
        "date": galop_date.isoformat(),
        "days_old": days_old,
        "track": track,
        "surface": surface,
        "jockey": get("jockey") or "-",
        "distances": distances,
    }


def fetch_track_galops(track, slug, today):

    urls = [
        f"{BASE_URL}/galoplar/{slug}",
        f"{BASE_URL}/{slug}/galoplar",
    ]

    html = ""

    for url in urls:

        print(
            f"Galop taraniyor: {track} | {url}"
        )

        html = request_url(url)

        if html:
            break

        time.sleep(REQUEST_DELAY)

    if not html:
        print(f"{track}: Galop sayfasi okunamadi.")
        return []

    parsed = parse_html(html)

    records = []

    for table in parsed["tables"]:

        rows = table.get("rows", [])

        if len(rows) < 2:
            continue

        header_index, mapping = find_galop_header(rows)

        if header_index is None:
            continue

        for row in rows[header_index + 1:]:

            item = parse_galop_row(
                row,
                mapping,
                track,
                today,
            )

            if item:
                records.append(item)

    unique = {}

    for item in records:

        key = (
            normalize_key(item["name"]),
            item["date"],
            item["surface"],
            tuple(
                sorted(item["distances"].items())
            ),
        )

        unique[key] = item

    result = list(unique.values())

    print(
        f"{track}: {len(result)} galop kaydi okundu."
    )

    time.sleep(REQUEST_DELAY)

    return result


def fetch_all_galops(today):

    all_records = []

    for track, slug in TRACKS.items():

        try:

            records = fetch_track_galops(
                track,
                slug,
                today,
            )

            all_records.extend(records)

        except Exception as exc:

            print(
                f"{track} galop hatasi: {exc}"
            )

    return all_records


def attach_galops_to_races(races, galop_records):

    index = {}

    for record in galop_records:

        key = (
            record["track"],
            normalize_key(record["name"]),
        )

        index.setdefault(key, []).append(record)

    for race in races:

        for horse in race["horses"]:

            key = (
                race["track"],
                normalize_key(horse["name"]),
            )

            candidates = index.get(key, [])

            if not candidates:
                continue

            candidates = sorted(
                candidates,
                key=lambda item: (
                    item["date"],
                    -item.get("days_old", 999),
                ),
                reverse=True,
            )

            # Ayni isimli birden fazla galop kaydi varsa
            # en yakin tarihli kayit kullanilir.
            # Kimlik numarasi bulunmadigi icin bu eslesme
            # kesin kimlik dogrulamasi sayilmaz.
            horse["galop"] = candidates[0]


def galop_distance_comparison(races):

    for race in races:

        horses = race["horses"]

        for horse in horses:

            horse["galop_score"] = None
            horse["_galop_scores"] = []

        for distance in (400, 600, 800, 1000):

            eligible = []

            for horse in horses:

                galop = horse.get("galop")

                if not galop:
                    continue

                race_surface = race.get(
                    "surface",
                    "bilinmiyor",
                )

                workout_surface = galop.get(
                    "surface",
                    "bilinmiyor",
                )

                if race_surface == "bilinmiyor":
                    continue

                if workout_surface != race_surface:
                    continue

                seconds = galop.get(
                    "distances",
                    {},
                ).get(distance)

                if seconds is not None:
                    eligible.append(
                        (horse, seconds)
                    )

            if len(eligible) < 2:
                continue

            eligible.sort(
                key=lambda item: item[1]
            )

            total = len(eligible)

            for rank, (horse, seconds) in enumerate(eligible):

                score = (
                    100.0
                    * (total - rank - 1)
                    / (total - 1)
                )

                horse["_galop_scores"].append(
                    score
                )

        for horse in horses:

            values = horse.get(
                "_galop_scores",
                [],
            )

            if values:

                horse["galop_score"] = round(
                    sum(values) / len(values),
                    1,
                )

            horse.pop(
                "_galop_scores",
                None,
            )


def combine_base_and_galop_scores(races):

    for race in races:

        for horse in race["horses"]:

            base = horse.get(
                "base_score",
                0.0,
            )

            galop = horse.get(
                "galop_score"
            )

            if galop is None:
                final_score = base

            else:

                final_score = (
                    base * BASE_WEIGHT
                    + galop * GALOP_WEIGHT
                )

            horse["score"] = round(
                min(max(final_score, 0), 100),
                1,
            )

        race["horses"].sort(
            key=lambda item: item["score"],
            reverse=True,
        )


def apply_galop_analysis(races, today):

    print("\nGalop verileri indiriliyor...")

    galop_records = fetch_all_galops(today)

    print(
        f"Toplam galop kaydi: {len(galop_records)}"
    )

    attach_galops_to_races(
        races,
        galop_records,
    )

    galop_distance_comparison(races)

    combine_base_and_galop_scores(races)

    available = sum(
        1
        for race in races
        for horse in race["horses"]
        if horse.get("galop")
    )

    total = sum(
        len(race["horses"])
        for race in races
    )

    scored = sum(
        1
        for race in races
        for horse in race["horses"]
        if horse.get("galop_score") is not None
    )

    print(
        f"Galop verisi bulunan at: {available}/{total}"
    )

    print(
        f"Galop puani hesaplanan at: {scored}/{total}"
    )

    return galop_records


# ============================================================
# FORM VE TEMEL PUANLAMA
# ============================================================

def parse_form_score(form):

    values = re.findall(
        r"[1-9]",
        normalize_text(form),
    )

    if not values:
        return None

    points = {
        "1": 10.0,
        "2": 8.0,
        "3": 6.5,
        "4": 5.0,
        "5": 4.0,
        "6": 3.0,
        "7": 2.0,
        "8": 1.0,
        "9": 0.5,
    }

    scores = [
        points[value]
        for value in values[-6:]
    ]

    weights = list(
        range(1, len(scores) + 1)
    )

    return sum(
        score * weight
        for score, weight in zip(
            scores,
            weights,
        )
    ) / sum(weights)


def calculate_base_score(horse):

    components = []

    hp = horse.get("hp")

    if hp is not None:

        components.append(
            (
                min(max(hp, 0), 100),
                0.45,
            )
        )

    form_score = parse_form_score(
        horse.get("form", "")
    )

    if form_score is not None:

        components.append(
            (
                min(
                    max(form_score * 10, 0),
                    100,
                ),
                0.55,
            )
        )

    if not components:
        return 35.0

    total_weight = sum(
        weight
        for _, weight in components
    )

    return sum(
        value * weight
        for value, weight in components
    ) / total_weight


def initialize_base_scores(races):

    for race in races:

        for horse in race["horses"]:

            horse["base_score"] = round(
                min(
                    max(
                        calculate_base_score(horse),
                        0,
                    ),
                    100,
                ),
                1,
            )

            horse["score"] = horse["base_score"]


# ============================================================
# GECMIS YARIS SAYFALARI
# ============================================================

def history_url(track_slug, date_value, race_no):

    return (
        f"{BASE_URL}/sonuclar/"
        f"{date_slug(date_value)}/"
        f"{track_slug}/"
        f"{race_no}-kosu"
    )


def extract_result_rows(html):

    parsed = parse_html(html)

    results = []

    for table in parsed["tables"]:

        for row in table.get("rows", []):

            cells = get_cell_texts(row)

            if len(cells) < 3:
                continue

            rank_text = cells[0].strip().upper()

            if not re.fullmatch(r"\d+", rank_text):
                continue

            horse_index = 1

            if horse_index >= len(row):
                continue

            links = row[horse_index].get(
                "links",
                [],
            )

            horse_name = normalize_text(
                links[0]
                if links
                else cells[horse_index]
            )

            if not looks_like_horse_name(horse_name):
                continue

            age = cells[2] if len(cells) > 2 else ""

            results.append({
                "rank": int(rank_text),
                "name": horse_name,
                "age": age,
                "gender": detect_horse_gender(age),
            })

    unique = {}

    for item in results:

        identity = (
            item["rank"],
            normalize_key(item["name"]),
        )

        unique[identity] = item

    return list(unique.values())


def condition_matches(
    current_condition,
    historical_condition,
):

    current = normalize_key(current_condition)
    historical = normalize_key(historical_condition)

    if current == "belirtilmedi":
        return False

    if historical == "belirtilmedi":
        return False

    return current == historical


def grade_matches(current_grade, historical_grade):

    current = normalize_key(current_grade)
    historical = normalize_key(historical_grade)

    if current == "belirtilmedi":
        return False

    if historical == "belirtilmedi":
        return False

    return current == historical


def age_category_matches(current_age, historical_age):

    current = normalize_key(current_age)
    historical = normalize_key(historical_age)

    if current == "belirtilmedi":
        return False

    if historical == "belirtilmedi":
        return False

    if current == historical:
        return True

    if current == "4+ yas":

        return bool(
            re.search(
                r"\b4\b|\b5\b|\b6\b|\b7\b|\b8\b|\b9\b",
                historical,
            )
        )

    if current == "3+ yas":

        return bool(
            re.search(
                r"\b3\b|\b4\b|\b5\b|\b6\b|\b7\b|\b8\b|\b9\b",
                historical,
            )
        )

    return False


def history_race_matches(race, html):

    parsed = parse_html(html)

    text = normalize_key(
        parsed["text"]
        + " "
        + " ".join(parsed["headings"])
    )

    current_distance = race.get("distance")
    current_surface = race.get("surface")
    current_condition = race.get("condition")
    current_grade = race.get("grade")
    current_age = race.get("age_category")
    current_gender = race.get("race_gender")

    historical_distance = detect_distance(text)
    historical_surface = detect_surface(text)
    historical_condition = detect_condition(text)
    historical_grade = detect_race_grade(text)
    historical_age = detect_age_category(text)
    historical_gender = detect_race_gender(text)

    # Bilinmeyen veriyle eslesme kabul edilmez.
    if current_distance is None or historical_distance is None:
        return False

    if int(current_distance) != int(historical_distance):
        return False

    if current_surface == "bilinmiyor":
        return False

    if historical_surface == "bilinmiyor":
        return False

    if current_surface != historical_surface:
        return False

    if not condition_matches(
        current_condition,
        historical_condition,
    ):
        return False

    if not grade_matches(
        current_grade,
        historical_grade,
    ):
        return False

    if not age_category_matches(
        current_age,
        historical_age,
    ):
        return False

    if current_gender in ("disi", "erkek"):

        if historical_gender != current_gender:
            return False

    return True


def get_historical_dates(today):

    dates = []
    seen = set()

    for offset in range(1, YEARS_BACK + 1):

        try:

            anniversary = today.replace(
                year=today.year - offset
            )

        except ValueError:

            anniversary = today.replace(
                year=today.year - offset,
                day=28,
            )

        for day_offset in range(
            -HISTORY_DATE_WINDOW,
            HISTORY_DATE_WINDOW + 1,
        ):

            candidate = (
                anniversary
                + timedelta(days=day_offset)
            )

            if candidate >= today:
                continue

            key = candidate.isoformat()

            if key not in seen:
                seen.add(key)
                dates.append(candidate)

    dates.sort()

    return dates


def race_history_key(race):

    return "|".join([
        normalize_key(race["track"]),
        str(race["race_no"]),
        normalize_key(race.get("condition", "")),
        normalize_key(race.get("grade", "")),
        str(race.get("distance") or ""),
        normalize_key(race.get("surface", "")),
        normalize_key(race.get("age_category", "")),
        normalize_key(race.get("race_gender", "")),
    ])


def collect_historical_results(races, today):

    history = {}

    request_count = 0

    historical_dates = get_historical_dates(today)

    for race in races:

        slug = TRACKS.get(race["track"])

        if not slug:
            continue

        key = race_history_key(race)

        history[key] = {
            "checked": 0,
            "matched_years": 0,
            "winners": [],
            "winner_records": [],
            "result_count": 0,
            "attempted": 0,
        }

        matched_year_set = set()

        for past_date in historical_dates:

            if request_count >= MAX_HISTORY_REQUESTS:

                print(
                    "Gecmis veri istek sinirina ulasildi."
                )

                history[key]["matched_years"] = len(
                    matched_year_set
                )

                return history

            url = history_url(
                slug,
                past_date,
                race["race_no"],
            )

            request_count += 1

            history[key]["attempted"] += 1

            html = request_url(url)

            history[key]["checked"] += 1

            if not html:
                time.sleep(REQUEST_DELAY)
                continue

            if not history_race_matches(race, html):
                time.sleep(REQUEST_DELAY)
                continue

            results = extract_result_rows(html)

            if not results:
                time.sleep(REQUEST_DELAY)
                continue

            history[key]["result_count"] += 1

            winners = [
                item
                for item in results
                if item["rank"] == 1
            ]

            if winners:

                matched_year_set.add(
                    past_date.year
                )

                for winner in winners:

                    record = {
                        "date": past_date.isoformat(),
                        "name": winner["name"],
                        "gender": winner["gender"],
                    }

                    history[key]["winner_records"].append(
                        record
                    )

                    normalized = normalize_key(
                        winner["name"]
                    )

                    existing = {
                        normalize_key(name)
                        for name in history[key]["winners"]
                    }

                    if normalized not in existing:

                        history[key]["winners"].append(
                            winner["name"]
                        )

            time.sleep(REQUEST_DELAY)

        history[key]["matched_years"] = len(
            matched_year_set
        )

    print(
        f"Gecmis sonuc istegi: {request_count}"
    )

    return history


# ============================================================
# GECMIS SONUC RAPORU
# ============================================================

def apply_historical_score(race, history_data):

    # Gecmis kazanan isimleri kimlik numarasi olmadan
    # bugunku atlarla eslestirilmez.
    #
    # Bu nedenle yanlis bonus verilmez.

    for horse in race["horses"]:
        horse["historical_match"] = False

    race["horses"].sort(
        key=lambda item: item["score"],
        reverse=True,
    )


# ============================================================
# CINSIYET GRUPLARI
# ============================================================

def get_gender_group_horses(horses, group):

    return [
        horse
        for horse in horses
        if horse.get("gender") == group
    ]


# ============================================================
# TAHMINLER
# ============================================================

def race_top_horses(race, count=5):

    return sorted(
        race.get("horses", []),
        key=lambda item: item.get("score", 0),
        reverse=True,
    )[:count]


def make_ordered_double(race):

    horses = race_top_horses(
        race,
        3,
    )

    if len(horses) < 2:
        return None

    return {
        "first": horses[0]["name"],
        "second": horses[1]["name"],
        "alternative": (
            horses[2]["name"]
            if len(horses) > 2
            else None
        ),
    }


# ============================================================
# RESMI ALTILI KUPON
# ============================================================

def calculate_combinations(counts):

    total = 1

    for count in counts:
        total *= count

    return total


def calculate_cost(counts):

    return (
        calculate_combinations(counts)
        * ALTILI_UNIT_PRICE
    )


def build_one_official_coupon(
    races,
    marker,
):

    track = marker["track"]
    start_race = int(marker["start_race"])
    alt_no = int(marker["alt_no"])

    race_index = {}

    for race in races:

        if race["track"] != track:
            continue

        race_index[int(race["race_no"])] = race

    required_numbers = list(
        range(
            start_race,
            start_race + 6,
        )
    )

    selected_races = []

    missing = []

    for race_no in required_numbers:

        race = race_index.get(race_no)

        if race is None:
            missing.append(race_no)
        else:
            selected_races.append(race)

    if missing:

        return {
            "available": False,
            "alt_no": alt_no,
            "track": track,
            "reason": (
                f"{alt_no}. Altılı resmen "
                f"{start_race}. kosudan basliyor. "
                "Ancak su kosular okunamadi: "
                + ", ".join(
                    str(number)
                    for number in missing
                )
            ),
        }

    candidate_lists = []

    for race in selected_races:

        horses = race_top_horses(
            race,
            ALTILI_MAX_HORSES_PER_LEG,
        )

        if not horses:

            return {
                "available": False,
                "alt_no": alt_no,
                "track": track,
                "reason": (
                    f"{race['race_no']}. kosuda "
                    "at verisi bulunamadi."
                ),
            }

        leader_score = float(
            horses[0].get("score", 0)
        )

        eligible = []

        for horse in horses:

            score = float(
                horse.get("score", 0)
            )

            gap = max(
                0.0,
                leader_score - score,
            )

            if gap <= ALTILI_MAX_SCORE_GAP:

                eligible.append({
                    "name": horse["name"],
                    "score": score,
                    "gap": round(gap, 2),
                })

        if not eligible:

            eligible = [{
                "name": horses[0]["name"],
                "score": leader_score,
                "gap": 0.0,
            }]

        candidate_lists.append(eligible)

    selected_counts = [
        1, 1, 1, 1, 1, 1
    ]

    if ALTILI_UNIT_PRICE <= 0:

        return {
            "available": False,
            "alt_no": alt_no,
            "track": track,
            "reason": "Kolon fiyati gecersiz.",
        }

    if ALTILI_BUDGET < ALTILI_UNIT_PRICE:

        return {
            "available": False,
            "alt_no": alt_no,
            "track": track,
            "reason": "Butce bir kolon fiyatindan dusuk.",
        }

    additions = []

    # Butce elverdikce puan farki en dusuk at eklenir.
    while True:

        best_choice = None

        for leg_index in range(6):

            available = candidate_lists[leg_index]

            if selected_counts[leg_index] >= len(available):
                continue

            next_horse = available[
                selected_counts[leg_index]
            ]

            proposed_counts = selected_counts.copy()

            proposed_counts[leg_index] += 1

            proposed_cost = calculate_cost(
                proposed_counts
            )

            if proposed_cost > ALTILI_BUDGET + 0.000001:
                continue

            choice = {
                "leg_index": leg_index,
                "horse": next_horse,
                "counts": proposed_counts,
                "cost": proposed_cost,
            }

            if best_choice is None:

                best_choice = choice

            elif (
                next_horse["gap"]
                < best_choice["horse"]["gap"]
            ):

                best_choice = choice

        if best_choice is None:
            break

        selected_counts = best_choice["counts"]

        additions.append({
            "leg": best_choice["leg_index"] + 1,
            "horse": best_choice["horse"]["name"],
            "score_gap": best_choice["horse"]["gap"],
        })

    combinations = calculate_combinations(
        selected_counts
    )

    estimated_cost = calculate_cost(
        selected_counts
    )

    if estimated_cost > ALTILI_BUDGET + 0.000001:

        return {
            "available": False,
            "alt_no": alt_no,
            "track": track,
            "reason": "Butce siniri asildi.",
        }

    selections = []

    for index, race in enumerate(selected_races):

        selected_horses = candidate_lists[index][
            :selected_counts[index]
        ]

        selections.append({
            "leg": index + 1,
            "race_no": race["race_no"],
            "horses": [
                item["name"]
                for item in selected_horses
            ],
            "scores": [
                item["score"]
                for item in selected_horses
            ],
        })

    return {
        "available": True,
        "alt_no": alt_no,
        "track": track,
        "start_race": start_race,
        "races": selections,
        "combinations": combinations,
        "estimated_cost": round(
            estimated_cost,
            2,
        ),
        "budget": ALTILI_BUDGET,
        "remaining": round(
            max(
                0.0,
                ALTILI_BUDGET - estimated_cost,
            ),
            2,
        ),
        "unit_price": ALTILI_UNIT_PRICE,
        "additions": additions,
    }


def build_official_coupons(races, markers):

    coupons = []

    for marker in markers:

        coupon = build_one_official_coupon(
            races,
            marker,
        )

        coupons.append(coupon)

    return coupons


# ============================================================
# RAPOR YARDIMCILARI
# ============================================================

def format_galop(horse):

    galop = horse.get("galop")

    if not galop:
        return "Galop: Veri yok"

    distances = galop.get(
        "distances",
        {},
    )

    parts = []

    for distance in (400, 600, 800, 1000):

        value = distances.get(distance)

        if value is not None:

            parts.append(
                f"{distance}m {value:.2f}"
            )

    if not parts:
        return "Galop: Derece yok"

    date_text = galop.get("date", "-")
    surface_text = galop.get("surface", "-")
    jockey_text = galop.get("jockey", "-")

    score = horse.get("galop_score")

    if score is not None:
        score_text = f"{score:.1f}/100"
    else:
        score_text = "Karsilastirma yetersiz"

    return (
        f"Galop: {date_text} | {surface_text} | "
        + " / ".join(parts)
        + f" | Galop puani: {score_text}"
        + f" | Jokey: {jockey_text}"
    )


def format_race(race, history_data):

    lines = []

    lines.append(
        f"\n{race['track']} - "
        f"{race['race_no']}. KOSU"
    )

    lines.append(
        f"Sart: {race['condition']} | "
        f"Grup: {race.get('grade', 'belirtilmedi')} | "
        f"Mesafe: {race['distance'] or '?'} m | "
        f"Pist: {race['surface']}"
    )

    lines.append(
        f"Yas grubu: {race['age_category']} | "
        f"Kosunun cinsiyet sarti: {race['race_gender']}"
    )

    lines.append(
        "Gecmis yillarda eslesen yil: "
        f"{history_data.get('matched_years', 0)}"
    )

    lines.append(
        "Kontrol edilen gecmis sayfa: "
        f"{history_data.get('checked', 0)}"
    )

    lines.append(
        "Eslesen gecmis sonuc tablosu: "
        f"{history_data.get('result_count', 0)}"
    )

    lines.append(
        "Puanlama: HP/Form temel puani %80 + Galop %20 "
        "(karsilastirilabilir galop puani yoksa temel puan korunur)"
    )

    lines.append("ILK 5 AT:")

    for index, horse in enumerate(
        race_top_horses(race, 5),
        start=1,
    ):

        lines.append(
            f"{index}. {horse['name']} "
            f"| Genel puan: {horse['score']:.1f} "
            f"| Temel: {horse.get('base_score', 0):.1f} "
            f"| Cinsiyet: {horse.get('gender', '-')} "
            f"| HP: {horse.get('hp') if horse.get('hp') is not None else '-'} "
            f"| Kilo: {horse.get('weight') if horse.get('weight') is not None else '-'} "
            f"| Jokey: {horse.get('jockey', '-')}"
        )

        lines.append(
            format_galop(horse)
        )

    for group in ("disi", "erkek"):

        group_horses = get_gender_group_horses(
            race["horses"],
            group,
        )

        if group_horses:

            group_horses.sort(
                key=lambda item: item["score"],
                reverse=True,
            )

            lines.append(
                f"{group.upper()} AYRI SIRALAMA:"
            )

            for horse in group_horses[:3]:

                lines.append(
                    f"- {horse['name']} "
                    f"({horse['score']:.1f})"
                )

    unknown_gender = [
        horse
        for horse in race["horses"]
        if horse.get("gender") == "belirtilmedi"
    ]

    if unknown_gender:

        lines.append(
            "Not: Cinsiyet kodu okunamayan atlar "
            "disi/erkek grubuna zorla eklenmedi."
        )

    double = make_ordered_double(race)

    if double:

        lines.append(
            "SIRALI IKILI TAHMINI: "
            f"{double['first']} / {double['second']}"
        )

        if double["alternative"]:

            lines.append(
                "Alternatif at: "
                + double["alternative"]
            )

    return "\n".join(lines)


def format_coupon(coupon):

    lines = []

    lines.append(
        f"\n{coupon['alt_no']}. ALTILI GANYAN"
    )

    lines.append(
        f"Hipodrom: {coupon['track']}"
    )

    lines.append(
        f"Resmi baslangic: {coupon['start_race']}. kosu"
    )

    lines.append(
        "Resmi Altılı başlangıç işareti program sayfasından okundu."
    )

    for item in coupon["races"]:

        horse_text = " - ".join(
            item["horses"]
        )

        lines.append(
            f"{item['leg']}. ayak "
            f"({item['race_no']}. kosu): "
            f"{horse_text}"
        )

    lines.append(
        f"Kolon sayisi: {coupon['combinations']}"
    )

    lines.append(
        f"Ornek tutar: "
        f"{coupon['estimated_cost']:.2f} TL"
    )

    lines.append(
        f"Butce: {coupon['budget']:.2f} TL"
    )

    lines.append(
        f"Kalan: {coupon['remaining']:.2f} TL"
    )

    lines.append(
        f"Birim fiyat varsayimi: "
        f"{coupon['unit_price']:.2f} TL"
    )

    lines.append(
        "Kolonlar, 100 TL siniri asilmadan "
        "puan farki dusuk atlarla genisletildi."
    )

    return "\n".join(lines)


# ============================================================
# RAPOR
# ============================================================

def build_report(
    races,
    history,
    galop_count,
    markers,
):

    total_horses = sum(
        len(race["horses"])
        for race in races
    )

    horses_with_galop = sum(
        1
        for race in races
        for horse in race["horses"]
        if horse.get("galop")
    )

    horses_with_galop_score = sum(
        1
        for race in races
        for horse in race["horses"]
        if horse.get("galop_score") is not None
    )

    lines = [
        f"TJK AT YARISI ANALIZI v{VERSION}",
        f"Tarih: {now_tr().strftime('%d.%m.%Y')}",
        "Veri kaynagi: tjkbulten.com",
        "Gecmis karsilastirma: Son 5 yil",
        f"Gecmis tarih araligi: Yil donumu +/- {HISTORY_DATE_WINDOW} gun",
        "Galop kaynagi: Hipodrom galop sayfalari",
        f"Galop donemi: Son {GALOP_DAYS} gun",
        "Galop mesafeleri: 400 / 600 / 800 / 1000 metre",
        "Galop karsilastirmasi: Ayni pist ve ayni mesafe",
        "Eslesme: Hipodrom + kosu no + sart + grup + mesafe + pist + yas",
        "Cinsiyet gruplari: Disi / erkek ayri",
        "At kimligi: Kimlik dogrulanmadan gecmis bonus verilmez",
        "Altılı: Programdaki resmi baslangic isaretinden belirlenir",
        "",
        f"Analiz edilen kosu: {len(races)}",
        f"Okunan galop kaydi: {galop_count}",
        f"Galop verisi bulunan at: {horses_with_galop}/{total_horses}",
        f"Galop puani hesaplanan at: {horses_with_galop_score}/{total_horses}",
        f"Okunan resmi Altılı baslangic isareti: {len(markers)}",
        "",
    ]

    if not races:

        lines.extend([
            "PROGRAM VERISI OKUNAMADI.",
            "At veya kosu bilgisi uydurulmadi.",
            "Sayfalar kontrol edildi ancak dogrulanabilir "
            "at tablosu elde edilemedi.",
        ])

    for race in races:

        key = race_history_key(race)

        history_data = history.get(
            key,
            {
                "matched_years": 0,
                "winners": [],
                "checked": 0,
                "result_count": 0,
            },
        )

        lines.append(
            format_race(
                race,
                history_data,
            )
        )

    lines.append("\n" + "=" * 35)
    lines.append("RESMI ALTILI GANYAN KUPONLARI")
    lines.append("=" * 35)

    coupons = build_official_coupons(
        races,
        markers,
    )

    if not markers:

        lines.append(
            "Program sayfasinda resmi Altılı baslangic "
            "isareti okunamadi."
        )

        lines.append(
            "Bu nedenle Altılı kuponu olusturulmadi."
        )

    elif not coupons:

        lines.append(
            "Resmi Altılı kuponu olusturulamadi."
        )

    for coupon in coupons:

        if coupon["available"]:

            lines.append(
                format_coupon(coupon)
            )

        else:

            lines.append(
                f"\n{coupon.get('alt_no', '?')}. ALTILI"
            )

            lines.append(
                f"Hipodrom: {coupon.get('track', '-')}"
            )

            lines.append(
                coupon.get(
                    "reason",
                    "Kupon olusturulamadi.",
                )
            )

            lines.append(
                "Eksik kosular icin at veya tahmin uydurulmadi."
            )

    lines.append("\n" + "=" * 35)
    lines.append("GENEL NOTLAR")
    lines.append("=" * 35)

    lines.append(
        "Puanlar kazanma olasiligi degildir."
    )

    lines.append(
        "Gecmis yaris verisi gelecek sonucu garanti etmez."
    )

    lines.append(
        "Galop dereceleri farkli pist turlerinde "
        "dogrudan karsilastirilmaz."
    )

    lines.append(
        "Galop verisi bulunmayan atlara galop nedeniyle "
        "puan kesintisi uygulanmaz."
    )

    lines.append(
        "Galop puani ayni kosuda ayni pist ve mesafede "
        "en az iki at karsilastirilabiliyorsa hesaplanir."
    )

    lines.append(
        "Ayni isimli atlar kimlik numarasi olmadan "
        "ayni at kabul edilmez."
    )

    lines.append(
        "Gecmis kosu eslesmesi sayfada okunabilen "
        "bilgilerle sinirlidir."
    )

    lines.append(
        "Grup bilgisi okunamayan gecmis kosular "
        "eslesme kabul edilmez."
    )

    lines.append(
        "Cinsiyet bilgisi okunamayan atlar ayri gruba "
        "zorla dahil edilmez."
    )

    lines.append(
        "Resmi Altılı baslangici bulunamazsa "
        "rastgele alti kosudan kupon uretilmez."
    )

    lines.append(
        "Kolon fiyati 1.25 TL varsayilmistir; "
        "guncel resmi birim fiyat degisebilir."
    )

    lines.append(
        "Gercek bahis oynanmaz."
    )

    return "\n".join(lines)


# ============================================================
# TELEGRAM
# ============================================================

def telegram_send(message):

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:

        print(
            "Telegram bilgileri bulunamadi."
        )

        return False

    url = (
        "https://api.telegram.org/"
        f"bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    )

    chunks = []

    while len(message) > TELEGRAM_LIMIT:

        split_at = message.rfind(
            "\n",
            0,
            TELEGRAM_LIMIT,
        )

        if split_at < 1000:
            split_at = TELEGRAM_LIMIT

        chunks.append(
            message[:split_at]
        )

        message = message[split_at:].lstrip()

    if message:
        chunks.append(message)

    success = True

    for chunk in chunks:

        payload = urllib.parse.urlencode({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": chunk,
            "disable_web_page_preview": "true",
        }).encode("utf-8")

        request = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": (
                    "application/x-www-form-urlencoded"
                )
            },
        )

        try:

            with urllib.request.urlopen(
                request,
                timeout=REQUEST_TIMEOUT,
            ) as response:

                result = response.read().decode(
                    "utf-8",
                    errors="replace",
                )

                if '"ok":true' not in result:

                    success = False

                    print(
                        "Telegram API hatasi:",
                        result[:500],
                    )

        except Exception as exc:

            success = False

            print(
                f"Telegram gonderim hatasi: {exc}"
            )

        time.sleep(0.4)

    return success


# ============================================================
# DURUM DOSYASI
# ============================================================

def load_state():

    if not os.path.exists(STATE_FILE):
        return {}

    try:

        with open(
            STATE_FILE,
            "r",
            encoding="utf-8",
        ) as file:

            state = json.load(file)

        return (
            state
            if isinstance(state, dict)
            else {}
        )

    except Exception as exc:

        print(
            f"Durum dosyasi okunamadi: {exc}"
        )

        return {}


def save_state(state):

    temporary = STATE_FILE + ".tmp"

    with open(
        temporary,
        "w",
        encoding="utf-8",
    ) as file:

        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2,
        )

    os.replace(
        temporary,
        STATE_FILE,
    )


# ============================================================
# ANA PROGRAM
# ============================================================

def main():

    print("=" * 55)
    print(f"TJK AT YARISI ANALIZI v{VERSION}")
    print("=" * 55)

    today = now_tr().date()

    print(
        "Analiz tarihi:",
        today.strftime("%d.%m.%Y"),
    )

    print("\nHipodromlar:")

    for track in TRACKS:
        print("-", track)

    print("\nGunluk program indiriliyor...")

    races, official_markers = fetch_today_program(
        today
    )

    print(
        f"\nToplam bulunan kosu: {len(races)}"
    )

    print(
        f"Resmi Altılı baslangic isareti: "
        f"{len(official_markers)}"
    )

    for track in TRACKS:

        track_count = sum(
            1
            for race in races
            if race["track"] == track
        )

        marker_count = sum(
            1
            for marker in official_markers
            if marker["track"] == track
        )

        print(
            f"{track}: {track_count} kosu | "
            f"{marker_count} Altılı isareti"
        )

    history = {}
    galop_records = []

    if races:

        print(
            "\nTemel puanlar hesap ediliyor..."
        )

        initialize_base_scores(races)

        print(
            "\nGecmis yaris verileri kontrol ediliyor..."
        )

        history = collect_historical_results(
            races,
            today,
        )

        print(
            "\nGalop analizi yapiliyor..."
        )

        galop_records = apply_galop_analysis(
            races,
            today,
        )

        for race in races:

            key = race_history_key(race)

            apply_historical_score(
                race,
                history.get(
                    key,
                    {
                        "matched_years": 0,
                        "winners": [],
                    },
                ),
            )

    report = build_report(
        races,
        history,
        galop_count=len(galop_records),
        markers=official_markers,
    )

    print("\n" + report)

    report_hash = hashlib.sha256(
        report.encode("utf-8")
    ).hexdigest()

    state = load_state()

    state["version"] = VERSION
    state["last_run"] = now_tr().isoformat()
    state["last_report_hash"] = report_hash
    state["last_race_count"] = len(races)
    state["last_official_alt6_marker_count"] = len(
        official_markers
    )
    state["last_history_request_limit"] = (
        MAX_HISTORY_REQUESTS
    )
    state["history_date_window_days"] = (
        HISTORY_DATE_WINDOW
    )
    state["galop_days"] = GALOP_DAYS
    state["galop_weight"] = GALOP_WEIGHT
    state["last_galop_record_count"] = len(
        galop_records
    )
    state["altılı_budget"] = ALTILI_BUDGET
    state["altılı_unit_price"] = ALTILI_UNIT_PRICE
    state["altılı_max_score_gap"] = (
        ALTILI_MAX_SCORE_GAP
    )

    save_state(state)

    print(
        "\nTelegram raporu gonderiliyor..."
    )

    sent = telegram_send(report)

    if sent:

        print(
            "Telegram gonderimi tamamlandi."
        )

    else:

        print(
            "Telegram gonderilemedi veya bilgiler tanimli degil."
        )

    print(
        "\nAnaliz tamamlandi."
    )


if __name__ == "__main__":
    main()
