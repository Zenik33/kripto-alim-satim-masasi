# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZI v7.3
# SON 5 YIL GECMIS YARIS KARSILASTIRMASI
# GALOP: SON 30 GUN / 400-600-800-1000 METRE
# AYNI HIPODROM + KOSU NO + SART + MESAFE + PIST + YAS
# GECMIS TARIH ARALIGI: YIL DONUMU +/- 3 GUN
# DISI / ERKEK AYRI DEGERLENDIRME
# AT KIMLIGI GUVENLIGI
# 100 TL ORNEK ALTILI + SIRALI IKILI
# ALTILI: AYNI HIPODROMDAN 6 FARKLI ANALIZ EDILMIS KOSU
# PROGRAM SAYFASI + EKSIK KOSU SAYFALARI TARAMASI
# KOLONLAR BUTCEYE GORE KADEMELI GENISLETILIR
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

VERSION = "7.3"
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
REQUEST_DELAY = 0.35
MAX_RACE_NUMBER = 15
TELEGRAM_LIMIT = 3900

ALTILI_BUDGET = 100.0
ALTILI_UNIT_PRICE = 1.0
ALTILI_MAX_HORSES_PER_LEG = 5
ALTILI_MAX_SCORE_GAP = 12.0

GALOP_DAYS = 30
GALOP_WEIGHT = 0.20
BASE_WEIGHT = 0.80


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
    value = normalize_text(value).replace(",", ".")
    match = re.search(r"-?\d+(?:\.\d+)?", value)

    if not match:
        return None

    try:
        return float(match.group(0))
    except ValueError:
        return None


def parse_date(value):
    value = normalize_text(value)

    for fmt in (
        "%d.%m.%Y",
        "%d/%m/%Y",
        "%Y-%m-%d",
        "%d-%m-%Y",
    ):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass

    return None


def date_slug(value):
    months = {
        1: "ocak", 2: "subat", 3: "mart",
        4: "nisan", 5: "mayis", 6: "haziran",
        7: "temmuz", 8: "agustos", 9: "eylul",
        10: "ekim", 11: "kasim", 12: "aralik",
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

            return result if len(result) >= 100 else ""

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
            if kind == "maiden":
                return "maiden"

            return f"{kind} {match.group(1)}"

    return "belirtilmedi"


def detect_race_grade(text):
    text = normalize_key(text)

    match = re.search(
        r"\b(?:grup\s*|g\s*)([1-3])\b",
        text,
    )

    return "G" + match.group(1) if match else "belirtilmedi"


def detect_age_category(text):
    text = normalize_key(text)

    if re.search(r"\b4\s*ve\s*yukari\b|\b4\+\s*yasli\b", text):
        return "4+ yas"

    if re.search(r"\b3\s*ve\s*yukari\b|\b3\+\s*yasli\b", text):
        return "3+ yas"

    for pattern in (
        r"\b([2-9])\s*yasli\b",
        r"\b([2-9])\s*yas\b",
    ):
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
    value = normalize_key(age_text)
    compact = re.sub(r"[\s./_-]+", "", value)

    match = re.search(r"\d+y(?:asli)?([da])$", compact)

    if match:
        return "disi" if match.group(1) == "d" else "erkek"

    match = re.search(r"\d+yasli([da])$", compact)

    if match:
        return "disi" if match.group(1) == "d" else "erkek"

    words = value.split()

    if words:
        last = words[-1]

        if last in ("disi", "female"):
            return "disi"

        if last in ("erkek", "male"):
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
        "horse": ["at ismi", "at adi", "at", "horse name"],
        "number": ["no", "numara"],
        "jockey": ["jokey", "jockey", "binici"],
        "weight": ["kilo", "kg", "weight"],
        "hp": ["hnd", "hp", "handikap puani", "handikap"],
        "age": ["yas", "age"],
        "odds": ["ganyan", "oran", "odds"],
        "form": ["son 6", "son6", "form", "son kosular"],
    }

    for row_index, row in enumerate(rows[:15]):
        cells = [normalize_key(x) for x in get_cell_texts(row)]
        mapping = {}

        for field, names in aliases.items():
            for index, cell in enumerate(cells):
                if any(cell == name or name in cell for name in names):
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
            table.get("context_before", "") + " " + table_text
        )

        race_number = detect_race_number(
            context,
            fallback=expected_race_no,
        )

        if race_number is None:
            continue

        metadata = race_metadata_from_text(context)

        races.append({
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
        })

    unique = {}

    for race in races:
        identity = (
            race["track"],
            race["race_no"],
            tuple(normalize_key(h["name"]) for h in race["horses"]),
        )
        unique[identity] = race

    result = list(unique.values())
    result.sort(key=lambda item: item["race_no"])
    return result


# ============================================================
# GUNLUK PROGRAM
# ============================================================

def merge_races(existing, incoming):
    """
    Kosulari hipodrom + kosu numarasina gore birlestirir.
    Ayni kosu tekrar geldiyse daha fazla at verisi olan kaydi tutar.
    """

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
    result.sort(key=lambda item: item["race_no"])
    return result


def fetch_track_program(track, slug, date_value):
    base_path = (
        f"{BASE_URL}/"
        f"{urllib.parse.quote(slug)}/"
        f"{date_slug(date_value)}"
    )

    all_races = []

    # Once ana sayfa ve sonundaki slash bulunan adres denenir.
    urls = [base_path, base_path + "/"]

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
            all_races = merge_races(all_races, races)
            print(
                f"{track}: Ana sayfadan {len(races)} kosu okundu."
            )

        time.sleep(REQUEST_DELAY)

    # Ana sayfada kosu bulunmus olsa bile eksik kosular taranir.
    existing_numbers = {
        int(race["race_no"])
        for race in all_races
    }

    missing_numbers = [
        number
        for number in range(1, MAX_RACE_NUMBER + 1)
        if number not in existing_numbers
    ]

    if missing_numbers:
        print(
            f"{track}: Eksik kosular tek tek kontrol ediliyor: "
            + ", ".join(map(str, missing_numbers))
        )

    for race_no in missing_numbers:
        race_url = f"{base_path}/{race_no}-kosu"

        html = request_url(race_url)

        if html and len(html) >= 500:
            races = parse_races_from_page(
                html,
                track,
                date_value,
                expected_race_no=race_no,
            )

            if races:
                all_races = merge_races(all_races, races)
                print(
                    f"{track}: {race_no}. kosu sayfasindan "
                    f"{len(races)} kosu okundu."
                )

        time.sleep(REQUEST_DELAY)

    result = merge_races([], all_races)

    if not result:
        print(f"{track}: Gecerli kosu tablosu bulunamadi.")
    else:
        print(
            f"{track}: Toplam {len(result)} farkli kosu "
            "analiz icin hazir."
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

            print(f"{track}: {len(races)} kosu bulundu.")

        except Exception as exc:
            print(f"{track} program hatasi: {exc}")

    return merge_races([], all_races)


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
    parts = re.findall(r"\d+", value)

    try:
        if len(parts) >= 3:
            return (
                int(parts[-3]) * 60
                + int(parts[-2])
                + int(parts[-1]) / 100
            )

        if len(parts) == 2:
            return int(parts[0]) + int(parts[1]) / 100

        if len(parts) == 1:
            return float(parts[0])

    except (ValueError, TypeError):
        return None

    return None


def find_galop_header(rows):
    aliases = {
        "race_no": ["kosu no", "kosu"],
        "horse": ["at adi", "at ismi", "at", "horse"],
        "date": ["galop tarihi", "tarih"],
        "jockey": ["galop jokeyi", "jokey"],
        "surface": ["pist", "zemin"],
        "400": ["400 m", "400m", "400"],
        "600": ["600 m", "600m", "600"],
        "800": ["800 m", "800m", "800"],
        "1000": ["1000 m", "1000m", "1000"],
    }

    for row_index, row in enumerate(rows[:15]):
        cells = [normalize_key(x) for x in get_cell_texts(row)]
        mapping = {}

        for field, names in aliases.items():
            for index, cell in enumerate(cells):
                if any(cell == name for name in names):
                    mapping[field] = index
                    break

        if "horse" in mapping and "date" in mapping:
            return row_index, mapping

    return None, {}


def parse_galop_row(row, mapping, track, today):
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

    days_old = (today - galop_date).days

    if days_old < 0 or days_old > GALOP_DAYS:
        return None

    surface = galop_surface(get("surface"))
    distances = {}

    for distance in (400, 600, 800, 1000):
        seconds = parse_galop_time(get(str(distance)))

        if seconds is not None and seconds > 0:
            distances[distance] = seconds

    if not distances:
        return None

    return {
        "name": horse_name,
        "race_no": detect_race_number(get("race_no")),
        "date": galop_date.isoformat(),
        "days_old": days_old,
        "track": track,
        "surface": surface,
        "jockey": get("jockey") or "-",
        "distances": distances,
    }


def fetch_track_galops(track, slug, today):
    url = f"{BASE_URL}/galoplar/{slug}"
    print(f"Galop taraniyor: {track} | {url}")

    html = request_url(url)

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
            tuple(sorted(item["distances"].items())),
        )

        unique[key] = item

    result = list(unique.values())

    print(f"{track}: {len(result)} galop kaydi okundu.")
    time.sleep(REQUEST_DELAY)
    return result


def fetch_all_galops(today):
    all_records = []

    for track, slug in TRACKS.items():
        try:
            records = fetch_track_galops(track, slug, today)
            all_records.extend(records)
        except Exception as exc:
            print(f"{track} galop hatasi: {exc}")

    return all_records


def attach_galops_to_races(races, galop_records):
    index = {}
    track_name_index = {}

    for record in galop_records:
        key = (
            record["track"],
            normalize_key(record["name"]),
            record.get("race_no"),
        )
        index.setdefault(key, []).append(record)

        name_key = (
            record["track"],
            normalize_key(record["name"]),
        )
        track_name_index.setdefault(name_key, []).append(record)

    for race in races:
        for horse in race["horses"]:
            exact_key = (
                race["track"],
                normalize_key(horse["name"]),
                race["race_no"],
            )

            candidates = index.get(exact_key, [])

            if not candidates:
                fallback_key = (
                    race["track"],
                    normalize_key(horse["name"]),
                )
                candidates = track_name_index.get(fallback_key, [])

            if candidates:
                candidates = sorted(
                    candidates,
                    key=lambda item: (
                        item["date"],
                        -item.get("days_old", 999),
                    ),
                    reverse=True,
                )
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

                race_surface = race.get("surface", "bilinmiyor")
                workout_surface = galop.get(
                    "surface",
                    "bilinmiyor",
                )

                if race_surface == "bilinmiyor":
                    continue

                if workout_surface != race_surface:
                    continue

                seconds = galop.get("distances", {}).get(distance)

                if seconds is not None:
                    eligible.append((horse, seconds))

            if len(eligible) < 2:
                continue

            eligible.sort(key=lambda item: item[1])
            total = len(eligible)

            for rank, (horse, seconds) in enumerate(eligible):
                score = (
                    100.0 * (total - rank - 1) / (total - 1)
                )
                horse["_galop_scores"].append(score)

        for horse in horses:
            values = horse.get("_galop_scores", [])

            if values:
                horse["galop_score"] = round(
                    sum(values) / len(values),
                    1,
                )

            horse.pop("_galop_scores", None)


def combine_base_and_galop_scores(races):
    for race in races:
        for horse in race["horses"]:
            base = horse.get("base_score", 0.0)
            galop = horse.get("galop_score")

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

    print(f"Toplam galop kaydi: {len(galop_records)}")

    attach_galops_to_races(races, galop_records)
    galop_distance_comparison(races)
    combine_base_and_galop_scores(races)

    available = sum(
        1
        for race in races
        for horse in race["horses"]
        if horse.get("galop")
    )

    total = sum(len(race["horses"]) for race in races)

    scored = sum(
        1
        for race in races
        for horse in race["horses"]
        if horse.get("galop_score") is not None
    )

    print(f"Galop verisi bulunan at: {available}/{total}")
    print(f"Galop puani hesaplanan at: {scored}/{total}")

    return galop_records


# ============================================================
# FORM VE PUANLAMA
# ============================================================

def parse_form_score(form):
    values = re.findall(r"[1-9]", normalize_text(form))

    if not values:
        return None

    points = {
        "1": 10.0, "2": 8.0, "3": 6.5,
        "4": 5.0, "5": 4.0, "6": 3.0,
        "7": 2.0, "8": 1.0, "9": 0.5,
    }

    scores = [points[value] for value in values[-6:]]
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

    total_weight = sum(weight for _, weight in components)

    return sum(
        value * weight
        for value, weight in components
    ) / total_weight


def initialize_base_scores(races):
    for race in races:
        for horse in race["horses"]:
            horse["base_score"] = round(
                min(max(calculate_base_score(horse), 0), 100),
                1,
            )
            horse["score"] = horse["base_score"]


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

            links = row[horse_index].get("links", [])

            horse_name = normalize_text(
                links[0] if links else cells[horse_index]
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

    return current == historical


def history_race_matches(race, html):
    parsed = parse_html(html)

    text = normalize_key(
        parsed["text"] + " " + " ".join(parsed["headings"])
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

    if current_distance is not None:
        if historical_distance is None:
            return False

        if int(current_distance) != int(historical_distance):
            return False

    if current_surface and current_surface != "bilinmiyor":
        if historical_surface == "bilinmiyor":
            return False

        if current_surface != historical_surface:
            return False

    if current_condition and current_condition != "belirtilmedi":
        if not condition_matches(
            current_condition,
            historical_condition,
        ):
            return False

    if current_age and current_age != "belirtilmedi":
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
            anniversary = today.replace(year=today.year - offset)
        except ValueError:
            anniversary = today.replace(
                year=today.year - offset,
                day=28,
            )

        for day_offset in range(
            -HISTORY_DATE_WINDOW,
            HISTORY_DATE_WINDOW + 1,
        ):
            candidate = anniversary + timedelta(days=day_offset)

            if candidate >= today:
                continue

            if candidate.isoformat() not in seen:
                seen.add(candidate.isoformat())
                dates.append(candidate)

    dates.sort(
        key=lambda item: (
            abs((item.replace(year=today.year) - today).days)
            if item.month == today.month
            else 999,
            item,
        )
    )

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
                print("Gecmis veri istek sinirina ulasildi.")
                history[key]["matched_years"] = len(matched_year_set)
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
                item for item in results
                if item["rank"] == 1
            ]

            if winners:
                matched_year_set.add(past_date.year)

                for winner in winners:
                    record = {
                        "date": past_date.isoformat(),
                        "name": winner["name"],
                        "gender": winner["gender"],
                    }

                    history[key]["winner_records"].append(record)

                    normalized = normalize_key(winner["name"])

                    existing = {
                        normalize_key(name)
                        for name in history[key]["winners"]
                    }

                    if normalized not in existing:
                        history[key]["winners"].append(
                            winner["name"]
                        )

            time.sleep(REQUEST_DELAY)

        history[key]["matched_years"] = len(matched_year_set)

    print(f"Gecmis sonuc istegi: {request_count}")
    return history


# ============================================================
# AT KIMLIGI VE GECMIS KAZANAN GUVENLIGI
# ============================================================

def apply_historical_score(race, history_data):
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
# ALTILI KUPON - DUZELTILMIS
# ============================================================

def build_alt_sin(races):
    """
    Ayni hipodromdaki 6 farkli analiz edilmis kosuyu secer.

    Kosularin ardışık olmasi gerekmez.
    Farkli hipodromlar birbirine karistirilmaz.
    Her ayakta en az bir at bulunur.
    Butce 100 TL'yi gecmez.

    Resmi Altılı ayak bilgisi kaynakta bulunmadigi icin
    bu kupon ornek hesaplamadir.
    """

    if ALTILI_UNIT_PRICE <= 0:
        return {
            "available": False,
            "reason": "Kolon birim fiyati sifirdan buyuk olmali.",
        }

    if ALTILI_BUDGET < ALTILI_UNIT_PRICE:
        return {
            "available": False,
            "reason": "Butce bir kolon fiyatindan dusuk.",
        }

    by_track = {}

    for race in races:
        if not race.get("horses"):
            continue

        track = race.get("track")

        if not track:
            continue

        by_track.setdefault(track, []).append(race)

    # En az 6 analiz edilmis kosusu olan hipodromu bul.
    eligible_tracks = []

    for track, track_races in by_track.items():
        unique_races = {}

        for race in track_races:
            try:
                race_no = int(race["race_no"])
            except (ValueError, TypeError, KeyError):
                continue

            if race_no < 1 or race_no > MAX_RACE_NUMBER:
                continue

            # Aynı koşu numarası iki kere kullanılmasın.
            old = unique_races.get(race_no)

            if old is None:
                unique_races[race_no] = race
            elif len(race.get("horses", [])) > len(
                old.get("horses", [])
            ):
                unique_races[race_no] = race

        valid_races = sorted(
            unique_races.values(),
            key=lambda item: int(item["race_no"]),
        )

        if len(valid_races) >= 6:
            eligible_tracks.append({
                "track": track,
                "races": valid_races,
            })

    if not eligible_tracks:
        track_counts = []

        for track in TRACKS:
            count = len({
                int(race["race_no"])
                for race in by_track.get(track, [])
                if race.get("horses")
            })

            track_counts.append(f"{track}: {count}/6")

        best_track = max(
            TRACKS,
            key=lambda track: len({
                int(race["race_no"])
                for race in by_track.get(track, [])
                if race.get("horses")
            }),
            default=None,
        )

        best_count = 0

        if best_track:
            best_count = len({
                int(race["race_no"])
                for race in by_track.get(best_track, [])
                if race.get("horses")
            })

        return {
            "available": False,
            "reason": (
                "Altılı kuponu olusturulamadi. Ayni hipodromda "
                "6 farkli analiz edilmis kosu gerekiyor. "
                f"En fazla kosu bulunan hipodrom: "
                f"{best_track or '-'} ({best_count}/6). "
                "Hipodromlar birbirine karistirilmadi. "
                "Eksik kosular icin at uydurulmadi."
            ),
            "track_counts": track_counts,
            "best_track": best_track,
            "best_count": best_count,
        }

    # Birden fazla hipodromda 6 veya daha fazla kosu varsa
    # en cok kosusu analiz edilmis olan secilir.
    eligible_tracks.sort(
        key=lambda item: (
            len(item["races"]),
            item["track"],
        ),
        reverse=True,
    )

    selected_track = eligible_tracks[0]["track"]
    available_races = eligible_tracks[0]["races"]

    # Ayni hipodromdan ilk 6 farkli kosu secilir.
    candidate = available_races[:6]

    candidate_lists = []

    for race in candidate:
        horses = race_top_horses(
            race,
            ALTILI_MAX_HORSES_PER_LEG,
        )

        if not horses:
            return {
                "available": False,
                "reason": (
                    f"{race['race_no']}. kosuda kupon icin "
                    "at verisi bulunamadi."
                ),
            }

        leader_score = float(
            horses[0].get("score", 0)
        )

        eligible = []

        for horse in horses:
            score = float(horse.get("score", 0))
            gap = max(0.0, leader_score - score)

            if gap <= ALTILI_MAX_SCORE_GAP:
                eligible.append({
                    "name": horse["name"],
                    "score": score,
                    "gap": round(gap, 2),
                })

        # Lider her durumda kuponda bulunur.
        if not eligible:
            eligible = [{
                "name": horses[0]["name"],
                "score": leader_score,
                "gap": 0.0,
            }]

        candidate_lists.append(eligible)

    # Her ayakta başlangıçta birinci sıradaki at seçilir.
    selected_counts = [1, 1, 1, 1, 1, 1]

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

    additions = []

    # Butce elverdikce en yakin puanli atlar eklenir.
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

            proposed_combinations = calculate_combinations(
                proposed_counts
            )

            proposed_cost = (
                proposed_combinations * ALTILI_UNIT_PRICE
            )

            if proposed_cost > ALTILI_BUDGET + 0.000001:
                continue

            choice = {
                "leg_index": leg_index,
                "horse": next_horse,
                "counts": proposed_counts,
                "combinations": proposed_combinations,
                "cost": proposed_cost,
            }

            if best_choice is None:
                best_choice = choice
            else:
                current_gap = next_horse["gap"]
                best_gap = best_choice["horse"]["gap"]

                if current_gap < best_gap:
                    best_choice = choice

                elif (
                    current_gap == best_gap
                    and proposed_combinations
                    < best_choice["combinations"]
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

    combinations = calculate_combinations(selected_counts)
    estimated_cost = calculate_cost(selected_counts)

    if estimated_cost > ALTILI_BUDGET + 0.000001:
        return {
            "available": False,
            "reason": "Butce siniri asildigi icin kupon olusturulamadi.",
        }

    selections = []

    for index, race in enumerate(candidate):
        selected_horses = candidate_lists[index][
            :selected_counts[index]
        ]

        selections.append({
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
        "track": selected_track,
        "races": selections,
        "combinations": combinations,
        "estimated_cost": round(estimated_cost, 2),
        "budget": ALTILI_BUDGET,
        "remaining": round(
            max(0.0, ALTILI_BUDGET - estimated_cost),
            2,
        ),
        "unit_price": ALTILI_UNIT_PRICE,
        "additions": additions,
        "is_official_leg_mapping": False,
        "max_score_gap": ALTILI_MAX_SCORE_GAP,
        "available_race_count": len(available_races),
    }


# ============================================================
# RAPOR YARDIMCILARI
# ============================================================

def format_galop(horse):
    galop = horse.get("galop")

    if not galop:
        return "Galop: Veri yok"

    distances = galop.get("distances", {})
    parts = []

    for distance in (400, 600, 800, 1000):
        value = distances.get(distance)

        if value is not None:
            parts.append(f"{distance}m {value:.2f}")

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
        + f" | Galop puani: {score_text} | Jokey: {jockey_text}"
    )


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

        lines.append(format_galop(horse))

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

            lines.append(f"{group.upper()} AYRI SIRALAMA:")

            for horse in group_horses[:3]:
                lines.append(
                    f"- {horse['name']} ({horse['score']:.1f})"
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
                "Alternatif at: " + double["alternative"]
            )

    return "\n".join(lines)


def build_report(races, history, galop_count=0):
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
        "Eslesme: Hipodrom + kosu no + sart + mesafe + pist + yas",
        "Cinsiyet gruplari: Disi / erkek ayri",
        "At kimligi: Dogrulanmayan isim eslesmesine bonus verilmez",
        "Altılı: Ayni hipodromdan 6 farkli analiz edilmis kosu",
        "",
        f"Analiz edilen kosu: {len(races)}",
        f"Kontrol edilen hipodrom: {len(TRACKS)}",
        f"Okunan galop kaydi: {galop_count}",
        f"Galop verisi bulunan at: {horses_with_galop}/{total_horses}",
        f"Galop puani hesaplanan at: {horses_with_galop_score}/{total_horses}",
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

        lines.append(format_race(race, history_data))

    lines.append("\n" + "=" * 35)
    lines.append("100 TL ORNEK ALTILI GANYAN")
    lines.append("=" * 35)

    coupon = build_alt_sin(races)

    if coupon["available"]:
        lines.append(f"Hipodrom: {coupon['track']}")

        lines.append(
            "Not: Resmi Altılı ayak bilgisi degil; "
            "ayni hipodromdaki 6 farkli analiz edilmis "
            "kosudan olusturulmus ornek kupondur."
        )

        lines.append(
            f"Bu hipodromda analiz edilen kosu: "
            f"{coupon['available_race_count']}"
        )

        for item in coupon["races"]:
            horse_text = " - ".join(item["horses"])

            lines.append(
                f"{item['race_no']}. kosu: {horse_text}"
            )

        lines.append(
            f"Kolon sayisi: {coupon['combinations']}"
        )

        lines.append(
            f"Butce ust siniri: {coupon['budget']:.2f} TL"
        )

        lines.append(
            f"Kolon birim fiyat varsayimi: "
            f"{coupon['unit_price']:.2f} TL"
        )

        lines.append(
            f"Ornek tutar: {coupon['estimated_cost']:.2f} TL"
        )

        lines.append(
            f"Kullanilmayan butce: {coupon['remaining']:.2f} TL"
        )

        lines.append(
            "At sayilari, puan farki en dusuk adaylardan "
            "baslayarak butceyi asmadan genisletildi."
        )

        lines.append(
            f"Aday at puan farki siniri: "
            f"{coupon['max_score_gap']:.1f}"
        )

    else:
        lines.append(coupon["reason"])

        if coupon.get("track_counts"):
            lines.append("Hipodrom bazinda analiz edilen kosular:")

            for item in coupon["track_counts"]:
                lines.append("- " + item)

    lines.append("\n" + "=" * 35)
    lines.append("GENEL NOTLAR")
    lines.append("=" * 35)
    lines.append("Puanlar kazanma olasiligi degildir.")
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
        "Galop puani, ayni kosuda ayni pist ve mesafede "
        "en az iki at karsilastirilabiliyorsa hesaplanir."
    )
    lines.append(
        "Ayni isimli atlar kimlik numarasi olmadan "
        "ayni at kabul edilmez."
    )
    lines.append(
        "Gecmis kosu eslesmesi mevcut sayfada okunabilen "
        "bilgilerle sinirlidir."
    )
    lines.append(
        "Cinsiyet bilgisi okunamayan atlar ayri gruba "
        "zorla dahil edilmez."
    )
    lines.append(
        "Sirali ikili tahmini yalnizca analiz sonucudur."
    )
    lines.append(
        "Altılı kuponu ornek hesaplamadir; resmi ayak "
        "eslesmesi olarak kabul edilmemelidir."
    )
    lines.append(
        "Kolon fiyati 1 TL varsayilmistir; gercek tutar "
        "guncel resmi birim fiyata gore degisebilir."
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
            print(f"Telegram gonderim hatasi: {exc}")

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
        print(f"Durum dosyasi okunamadi: {exc}")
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

    os.replace(temporary, STATE_FILE)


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

    print(f"\nToplam bulunan kosu: {len(races)}")

    for track in TRACKS:
        track_count = sum(
            1 for race in races
            if race["track"] == track
        )

        print(f"{track}: {track_count} analiz edilmis kosu")

    history = {}
    galop_records = []

    if races:
        print("\nTemel puanlar hesap ediliyor...")
        initialize_base_scores(races)

        print("\nGecmis yaris verileri kontrol ediliyor...")
        history = collect_historical_results(
            races,
            today,
        )

        print("\nGalop analizi yapiliyor...")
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
    state["history_date_window_days"] = HISTORY_DATE_WINDOW
    state["galop_days"] = GALOP_DAYS
    state["galop_weight"] = GALOP_WEIGHT
    state["last_galop_record_count"] = len(galop_records)
    state["altılı_budget"] = ALTILI_BUDGET
    state["altılı_unit_price"] = ALTILI_UNIT_PRICE
    state["altılı_max_score_gap"] = ALTILI_MAX_SCORE_GAP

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
