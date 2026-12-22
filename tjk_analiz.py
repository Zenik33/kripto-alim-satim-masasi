
# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZI v6.9
# SON 5 YIL GECMIS YARIS KARSILASTIRMASI
# AYNI HIPODROM + KOSU NO + YARIS SARTI + MESAFE + PIST
# DISI / ERKEK AYRI DEGERLENDIRME
# AT BAZLI GECMIS VERI ICIN KIMLIK GUVENLIGI
# 100 TL ORNEK ALTILI + SIRALI IKILI
# STANDART PYTHON - EK PAKET GEREKTIRMEZ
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

VERSION = "6.9"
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
MAX_HISTORY_REQUESTS = 350
REQUEST_TIMEOUT = 25
REQUEST_DELAY = 0.35
MAX_RACE_NUMBER = 15
TELEGRAM_LIMIT = 3900
ALTILI_BUDGET = 100.0
ALTILI_UNIT_PRICE = 1.0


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

    value = value.lower()
    value = value.replace("\u0307", "")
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

    return f"{value.day}-{months[value.month]}-{value.year}"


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

    request = urllib.request.Request(url, headers=headers)

    try:
        with urllib.request.urlopen(
            request,
            timeout=REQUEST_TIMEOUT,
        ) as response:

            raw = response.read()
            charset = response.headers.get_content_charset() or "utf-8"

            try:
                result = raw.decode(charset, errors="replace")
            except LookupError:
                result = raw.decode("utf-8", errors="replace")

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


def safe_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ============================================================
# HTML OKUYUCU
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
                self.current_table = {
                    "rows": [],
                    "context_before": normalize_text(
                        " ".join(self.outside_text[-250:])
                    ),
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
                self.current_table["rows"].append(self.current_row)

            self.current_row = None

        elif tag == "table" and self.current_table is not None:

            self.table_depth = max(0, self.table_depth - 1)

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
        "text": normalize_text(" ".join(parser.page_text)),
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
    """
    Bir kosunun ana sartini tek bir deger olarak bulur.
    G1/G2/G3 ifadeleri ana sart metnine topluca eklenmez.
    """

    text = normalize_key(text)

    patterns = [
        (r"\bhandikap\s*[-]?\s*(\d+)\b", "handikap"),
        (r"\bsatis\s*[-]?\s*(\d+)\b", "satis"),
        (r"\bmaiden\b", "maiden"),
        (r"\bkv\s*[-]?\s*(\d+)\b", "kv"),
        (r"\bsartli\s*[-]?\s*(\d+)\b", "sartli"),
        (r"\bacik\s*[-]?\s*(\d+)\b", "acik"),
        (r"\bgrup\s*([1-3])\b", "grup"),
        (r"\bg\s*([1-3])\b", "grup"),
    ]

    for pattern, kind in patterns:
        match = re.search(pattern, text)

        if match:
            if kind in ("maiden",):
                return "maiden"

            return f"{kind} {match.group(1)}"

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

    if re.search(r"\b4\s*ve\s*yukari\b|\b4\+\s*yasli\b", text):
        return "4+ yas"

    if re.search(r"\b3\s*ve\s*yukari\b|\b3\+\s*yasli\b", text):
        return "3+ yas"

    patterns = [
        r"\b([2-9])\s*yasli\b",
        r"\b([2-9])\s*yas\b",
    ]

    for pattern in patterns:
        match = re.search(pattern, text)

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
    """
    Yas kodunun son harfi cinsiyet kodu olarak kullanilir.
    d = disi, e = erkek.
    Kod taninamazsa cinsiyet belirtilmedi kabul edilir.
    """

    value = normalize_key(age_text)
    compact = re.sub(r"\s+", "", value)

    match = re.search(
        r"\d+y[a-z]*([de])$",
        compact,
    )

    if match:
        return "disi" if match.group(1) == "d" else "erkek"

    match = re.search(
        r"\b[2-9]y[a-z]*\s+([de])\b",
        value,
    )

    if match:
        return "disi" if match.group(1) == "d" else "erkek"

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
            "at ismi", "at adi", "at", "horse name",
        ],
        "number": [
            "no", "numara",
        ],
        "jockey": [
            "jokey", "jockey", "binici",
        ],
        "weight": [
            "kilo", "kg", "weight",
        ],
        "hp": [
            "hnd", "hp", "handikap puani", "handikap",
        ],
        "age": [
            "yas", "age",
        ],
        "odds": [
            "ganyan", "oran", "odds",
        ],
        "form": [
            "son 6", "son6", "form", "son kosular",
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

    if len(value) < 3 or len(value) > 100:
        return False

    if re.fullmatch(r"[\d.,:/\-]+", value):
        return False

    excluded = {
        "at ismi", "at adi", "at", "jokey",
        "kilo", "handikap", "ganyan", "program",
        "kosu", "yas", "son 6", "hp", "no",
        "puan", "agf",
    }

    if key in excluded:
        return False

    if "sahip" in key and len(key) < 15:
        return False

    return True


def parse_horse_row(row, mapping):
    cells = get_cell_texts(row)

    if not cells:
        return None

    horse_index = mapping.get("horse")

    if horse_index is None or horse_index >= len(cells):
        return None

    horse_cell = row[horse_index]
    links = horse_cell.get("links", [])

    horse_name = links[0] if links else cells[horse_index]
    horse_name = normalize_text(horse_name)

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
        "score": 0.0,
        "historical_match": False,
    }


# ============================================================
# PROGRAM SAYFASINI COZUMLE
# ============================================================

def parse_races_from_page(
    html,
    track,
    date_value,
    expected_race_no=None,
):
    parsed = parse_html(html)
    races = []

    for table in parsed["tables"]:

        rows = table.get("rows", [])

        if len(rows) < 3:
            continue

        header_index, mapping = find_header_map(rows)

        if header_index is None:
            continue

        horses = []

        for row in rows[header_index + 1:]:
            horse = parse_horse_row(row, mapping)

            if horse:
                horses.append(horse)

        if len(horses) < 2:
            continue

        table_text = " ".join(
            " ".join(get_cell_texts(row))
            for row in rows[:min(5, len(rows))]
        )

        context = normalize_text(
            table.get("context_before", "")
            + " "
            + table_text
        )

        race_number = detect_race_number(
            context,
            fallback=expected_race_no,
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

    unique = {}

    for race in races:
        identity = (
            race["track"],
            race["race_no"],
            tuple(
                normalize_key(horse["name"])
                for horse in race["horses"]
            ),
        )

        unique[identity] = race

    result = list(unique.values())
    result.sort(key=lambda item: item["race_no"])

    return result


# ============================================================
# GUNLUK PROGRAM
# ============================================================

def fetch_track_program(track, slug, date_value):

    base_path = (
        f"{BASE_URL}/"
        f"{urllib.parse.quote(slug)}/"
        f"{date_slug(date_value)}"
    )

    urls = [
        base_path,
        base_path + "/",
    ]

    all_races = []

    for url in urls:

        print(f"Kontrol ediliyor: {track} | {url}")

        html = request_url(url)

        if not html or len(html) < 500:
            continue

        races = parse_races_from_page(
            html,
            track,
            date_value,
        )

        if races:
            all_races.extend(races)
            break

    if not all_races:

        print(
            f"{track}: Ana sayfada kosu bulunamadi. "
            "Kosu sayfalari deneniyor."
        )

        for race_no in range(1, MAX_RACE_NUMBER + 1):

            race_url = (
                f"{base_path}/{race_no}-kosu"
            )

            html = request_url(race_url)

            if not html or len(html) < 500:
                continue

            races = parse_races_from_page(
                html,
                track,
                date_value,
                expected_race_no=race_no,
            )

            all_races.extend(races)
            time.sleep(REQUEST_DELAY)

    unique = {}

    for race in all_races:
        unique[race["race_no"]] = race

    result = list(unique.values())
    result.sort(key=lambda item: item["race_no"])

    if not result:
        print(
            f"{track}: Sayfa kontrol edildi fakat "
            "gecerli kosu tablosu bulunamadi."
        )

    time.sleep(REQUEST_DELAY)
    return result


def fetch_today_program(date_value):
    all_races = []

    for track, slug in TRACKS.items():

        try:
            races = fetch_track_program(
                track,
                slug,
                date_value,
            )

            all_races.extend(races)

            print(
                f"{track}: {len(races)} kosu bulundu."
            )

        except Exception as exc:
            print(f"{track} program hatasi: {exc}")

    return all_races


# ============================================================
# FORM VE PUANLAMA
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

    weights = list(range(1, len(scores) + 1))

    return sum(
        score * weight
        for score, weight in zip(scores, weights)
    ) / sum(weights)


def calculate_base_score(horse):
    components = []

    hp = horse.get("hp")

    if hp is not None:
        components.append(
            (min(max(hp, 0), 100), 0.45)
        )

    form_score = parse_form_score(
        horse.get("form", "")
    )

    if form_score is not None:
        components.append(
            (
                min(max(form_score * 10, 0), 100),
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


# ============================================================
# GECMIS SONUC SAYFALARI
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

        rows = table.get("rows", [])

        for row in rows:

            cells = get_cell_texts(row)

            if len(cells) < 3:
                continue

            rank_text = cells[0].strip().upper()

            if not re.fullmatch(r"\d+", rank_text):
                continue

            horse_index = 1

            if horse_index >= len(row):
                continue

            links = row[horse_index].get("links", [])

            horse_name = (
                links[0]
                if links
                else cells[horse_index]
            )

            horse_name = normalize_text(horse_name)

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


def condition_matches(current_condition, historical_condition):
    current = normalize_key(current_condition)
    historical = normalize_key(historical_condition)

    if current == "belirtilmedi":
        return True

    if historical == "belirtilmedi":
        return False

    return current == historical


def age_category_matches(current_age, historical_age):
    current = normalize_key(current_age)
    historical = normalize_key(historical_age)

    if current == "belirtilmedi":
        return True

    if historical == "belirtilmedi":
        return False

    if current == historical:
        return True

    if current == "4+ yas":
        return bool(
            re.search(r"\b4\b|\b5\b|\b6\b|\b7\b|\b8\b|\b9\b", historical)
        )

    if current == "3+ yas":
        return bool(
            re.search(r"\b3\b|\b4\b|\b5\b|\b6\b|\b7\b|\b8\b|\b9\b", historical)
        )

    return current == historical


def history_race_matches(race, html):
    parsed = parse_html(html)

    # Sayfa metni ve basliklar birlikte incelenir.
    text = normalize_key(
        parsed["text"]
        + " "
        + " ".join(parsed["headings"])
    )

    current_distance = race.get("distance")
    current_surface = race.get("surface")
    current_condition = race.get("condition")
    current_age = race.get("age_category")
    current_gender = race.get("race_gender")

    historical_distance = detect_distance(text)
    historical_surface = detect_surface(text)
    historical_condition = detect_condition(text)
    historical_age = detect_age_category(text)
    historical_gender = detect_race_gender(text)

    # Mesafe bilinmiyorsa eslesme guvenilir sayilmaz.
    if current_distance is not None:

        if historical_distance is None:
            return False

        if int(current_distance) != int(historical_distance):
            return False

    # Pist kontrolu.
    if current_surface and current_surface != "bilinmiyor":

        if historical_surface == "bilinmiyor":
            return False

        if current_surface != historical_surface:
            return False

    # Ana yaris sarti birebir karsilastirilir.
    if current_condition and current_condition != "belirtilmedi":

        if not condition_matches(
            current_condition,
            historical_condition,
        ):
            return False

    # Yas grubu kontrolu.
    if current_age and current_age != "belirtilmedi":

        if not age_category_matches(
            current_age,
            historical_age,
        ):
            return False

    # Yaris yalnizca disi veya yalnizca erkek sartliysa
    # gecmis sayfada da bu sart aranir.
    if current_gender in ("disi", "erkek"):

        if historical_gender != current_gender:
            return False

    return True


def get_historical_dates(today):
    dates = []

    for offset in range(1, YEARS_BACK + 1):

        try:
            past = today.replace(
                year=today.year - offset
            )

        except ValueError:
            past = today.replace(
                year=today.year - offset,
                day=28,
            )

        dates.append(past)

    return dates


def race_history_key(race):
    return "|".join([
        normalize_key(race["track"]),
        str(race["race_no"]),
        normalize_key(race.get("condition", "")),
        str(race.get("distance") or ""),
        normalize_key(race.get("surface", "")),
        normalize_key(race.get("age_category", "")),
        normalize_key(race.get("race_gender", "")),
    ])


def collect_historical_results(races, today):
    history = {}
    request_count = 0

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
        }

        for past_date in get_historical_dates(today):

            if request_count >= MAX_HISTORY_REQUESTS:
                print(
                    "Gecmis veri istek sinirina ulasildi."
                )
                return history

            url = history_url(
                slug,
                past_date,
                race["race_no"],
            )

            html = request_url(url)
            request_count += 1

            if not html:
                time.sleep(REQUEST_DELAY)
                continue

            history[key]["checked"] += 1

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

                history[key]["matched_years"] += 1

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

    print(
        f"Gecmis sonuc istegi: {request_count}"
    )

    return history


# ============================================================
# AT KIMLIGI VE GECMIS KAZANAN GUVENLIGI
# ============================================================

def apply_historical_score(race, history_data):
    """
    Sadece at adi ayni diye gecmis kazanan bonusu verilmez.
    TJK at kimligi / profil numarasi verisi alinmadigi icin
    at bazli gecmis kimlik eslesmesi dogrulanamaz.
    """

    for horse in race["horses"]:
        horse["score"] = round(
            min(max(calculate_base_score(horse), 0), 100),
            1,
        )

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
    horses = race_top_horses(race, 3)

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
# 100 TL ORNEK ALTILI
# ============================================================

def build_alt_sin(races):
    """
    Ayni hipodromda ardisik 6 kosu aranir.
    Birim kolon fiyati varsayimi 1 TL'dir.
    Toplam kolon sayisi 100 TL butcesini asamaz.
    """

    by_track = {}

    for race in races:
        by_track.setdefault(
            race["track"],
            [],
        ).append(race)

    candidate = None

    for track, track_races in by_track.items():

        track_races.sort(
            key=lambda item: item["race_no"]
        )

        for start in range(
            max(0, len(track_races) - 5)
        ):

            block = track_races[start:start + 6]

            if len(block) != 6:
                continue

            numbers = [
                item["race_no"]
                for item in block
            ]

            if numbers == list(
                range(numbers[0], numbers[0] + 6)
            ):
                candidate = block
                break

        if candidate:
            break

    if not candidate:
        return {
            "available": False,
            "reason": (
                "Ayni hipodromda ardisik 6 analiz edilmis "
                "kosu bulunamadi."
            ),
        }

    selections = []

    for race in candidate:

        horses = race_top_horses(race, 5)

        if not horses:
            return {
                "available": False,
                "reason": (
                    "Altılı icin yeterli at verisi bulunamadi."
                ),
            }

        leader = horses[0]["score"]
        picks = [horses[0]["name"]]

        for horse in horses[1:]:

            if leader - horse["score"] <= 8:
                picks.append(horse["name"])

            if len(picks) >= 3:
                break

        selections.append(picks)

    def column_count():
        total = 1

        for selection in selections:
            total *= len(selection)

        return total

    # Butceyi asan kolonlar en genis ayaktan daraltilir.
    while column_count() * ALTILI_UNIT_PRICE > ALTILI_BUDGET:

        largest = max(
            range(6),
            key=lambda index: len(selections[index]),
        )

        if len(selections[largest]) <= 1:
            break

        selections[largest].pop()

    combinations = column_count()
    estimated_cost = combinations * ALTILI_UNIT_PRICE

    if estimated_cost > ALTILI_BUDGET:
        return {
            "available": False,
            "reason": (
                "100 TL butcesine uygun kolon olusturulamadi."
            ),
        }

    return {
        "available": True,
        "track": candidate[0]["track"],
        "races": [
            {
                "race_no": candidate[index]["race_no"],
                "horses": selections[index],
            }
            for index in range(6)
        ],
        "combinations": combinations,
        "estimated_cost": estimated_cost,
        "budget": ALTILI_BUDGET,
        "remaining": ALTILI_BUDGET - estimated_cost,
    }


# ============================================================
# RAPOR
# ============================================================

def format_race(race, history_data):
    lines = []

    lines.append(
        f"\n{race['track']} - {race['race_no']}. KOSU"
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
        "Gecmis yillarda eslesen kosu: "
        f"{history_data.get('matched_years', 0)}"
    )

    lines.append(
        "Kontrol edilen gecmis sayfa: "
        f"{history_data.get('checked', 0)}"
    )

    lines.append("ILK 5 AT:")

    for index, horse in enumerate(
        race_top_horses(race, 5),
        start=1,
    ):

        lines.append(
            f"{index}. {horse['name']} "
            f"| Puan: {horse['score']:.1f} "
            f"| Cinsiyet: {horse.get('gender', '-')} "
            f"| HP: {horse.get('hp') if horse.get('hp') is not None else '-'} "
            f"| Kilo: {horse.get('weight') if horse.get('weight') is not None else '-'} "
            f"| Jokey: {horse.get('jockey', '-')}"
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
                f"{double['alternative']}"
            )

    return "\n".join(lines)


def build_report(races, history):
    lines = [
        f"TJK AT YARISI ANALIZI v{VERSION}",
        f"Tarih: {now_tr().strftime('%d.%m.%Y')}",
        "Veri kaynagi: tjkbulten.com",
        "Gecmis karsilastirma: Son 5 yil",
        "Eslesme: Hipodrom + kosu no + sart + mesafe + pist + yas",
        "Cinsiyet gruplari: Disi / erkek ayri",
        "At kimligi: Dogrulanmayan isim eslesmesine bonus verilmez",
        "",
        f"Analiz edilen kosu: {len(races)}",
        f"Kontrol edilen hipodrom: {len(TRACKS)}",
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
            },
        )

        lines.append(
            format_race(race, history_data)
        )

    lines.append("\n" + "=" * 35)
    lines.append("100 TL ORNEK ALTILI GANYAN")
    lines.append("=" * 35)

    coupon = build_alt_sin(races)

    if coupon["available"]:

        lines.append(
            f"Hipodrom: {coupon['track']}"
        )

        for item in coupon["races"]:

            lines.append(
                f"{item['race_no']}. kosu: "
                + " - ".join(item["horses"])
            )

        lines.append(
            f"Kolon sayisi: {coupon['combinations']}"
        )

        lines.append(
            f"Ornek butce: {coupon['budget']:.2f} TL"
        )

        lines.append(
            f"Hesap varsayimi: "
            f"{ALTILI_UNIT_PRICE:.2f} TL / kolon"
        )

        lines.append(
            f"Ornek tutar: "
            f"{coupon['estimated_cost']:.2f} TL"
        )

        lines.append(
            f"Kullanilmayan butce: "
            f"{coupon['remaining']:.2f} TL"
        )

    else:
        lines.append(coupon["reason"])

    lines.append("\n" + "=" * 35)
    lines.append("GENEL NOTLAR")
    lines.append("=" * 35)
    lines.append("Puanlar kazanma olasiligi degildir.")
    lines.append(
        "Gecmis yaris verisi gelecek sonucu garanti etmez."
    )
    lines.append(
        "Ayni isimli atlar kimlik numarasi olmadan "
        "ayni at kabul edilmez."
    )
    lines.append(
        "Gecmis kosu eslesmesi, kosu sartlari ve "
        "mevcut sayfada okunabilen bilgilerle sinirlidir."
    )
    lines.append(
        "Cinsiyet bilgisi okunamayan atlar ayri gruba "
        "zorla dahil edilmez."
    )
    lines.append(
        "Sirali ikili tahmini yalnizca analiz sonucudur."
    )
    lines.append("Gercek bahis oynanmaz.")

    return "\n".join(lines)


# ============================================================
# TELEGRAM
# ============================================================

def telegram_send(message):

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram bilgileri bulunamadi.")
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

        chunks.append(message[:split_at])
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

        return state if isinstance(state, dict) else {}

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

    races = fetch_today_program(today)

    print(
        f"\nToplam bulunan kosu: {len(races)}"
    )

    history = {}

    if races:

        print(
            "\nGecmis yaris verileri kontrol ediliyor..."
        )

        history = collect_historical_results(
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
    state["last_history_request_limit"] = MAX_HISTORY_REQUESTS

    save_state(state)

    print("\nTelegram raporu gonderiliyor...")

    sent = telegram_send(report)

    if sent:
        print("Telegram gonderimi tamamlandi.")
    else:
        print(
            "Telegram gonderilemedi veya bilgiler tanimli degil."
        )

    print("\nAnaliz tamamlandi.")


if __name__ == "__main__":
    main()
