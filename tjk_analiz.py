import os
import re
import json
import time
import html
import threading
import requests
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from html.parser import HTMLParser
from urllib.parse import urljoin
from concurrent.futures import ThreadPoolExecutor, as_completed

# =========================================================
# TJK AT YARISI ANALIZI v5.2
# SON 5 YIL ARSIV KARSILASTIRMASI
# AYNI TAKVIM GUNU + HIPODROM + KOSU NO
# KOSUL + PIST + MESAFE + YAS + CINSIYET FILTRESI
# DISI VE ERKEK ISTATISTIKLERI AYRI
# GERCEK BAHIS ISLEMI YAPMAZ
# =========================================================

VERSION = "5.2"
BASE_URL = "https://tjkbulten.com"
TIMEZONE = ZoneInfo("Europe/Istanbul")

TRACKS = {
    "Adana": "adana",
    "Ankara": "ankara",
    "Antalya": "antalya",
    "Bursa": "bursa",
    "İstanbul": "istanbul",
    "İzmir": "izmir",
    "Kocaeli": "kocaeli"
}

TIMEOUT = 22
MAX_WORKERS = 7
PROFILE_WORKERS = 8
TOP_HORSES = 5
CLOSE_GAP = 3.0

STATE_FILE = "tjk_state.json"

HISTORY_YEARS = 5
HISTORY_SCORE_WEIGHT = 0.15
HISTORY_MIN_RUNNERS = 5
HISTORY_CACHE = {}

MAX_PROFILE_REQUESTS = 500
MIN_JOCKEY_RACES = 5
MIN_TRACK_RACES = 2

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8"
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)

PROFILE_CACHE = {}
PROFILE_LOCK = threading.Lock()
PROFILE_REQUEST_COUNT = 0


# =========================================================
# TEMEL YARDIMCILAR
# =========================================================

def clean_text(value):
    value = html.unescape(str(value or ""))
    value = value.replace("\xa0", " ")
    value = value.replace("\u200b", "")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize(value):
    value = clean_text(value).lower()

    replacements = {
        "ı": "i",
        "ş": "s",
        "ğ": "g",
        "ü": "u",
        "ö": "o",
        "ç": "c"
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    return value


def parse_number(value):
    value = clean_text(value).replace(",", ".")
    match = re.search(r"-?\d+(?:\.\d+)?", value)

    if not match:
        return None

    try:
        return float(match.group(0))
    except Exception:
        return None


def safe_int(value):
    number = parse_number(value)

    if number is None:
        return None

    try:
        return int(number)
    except Exception:
        return None


def parse_date(value):
    value = clean_text(value)

    patterns = [
        "%d.%m.%Y",
        "%d/%m/%Y",
        "%Y-%m-%d",
        "%d-%m-%Y"
    ]

    for pattern in patterns:
        try:
            return datetime.strptime(value[:10], pattern).date()
        except Exception:
            pass

    return None


def fetch_page(url):
    response = SESSION.get(url, timeout=TIMEOUT)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    return response.text


def telegram_send(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram bilgileri eksik.")
        return False

    url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}/sendMessage"
    )

    try:
        response = requests.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=25
        )

        response.raise_for_status()
        return bool(response.json().get("ok"))

    except Exception as exc:
        print("Telegram gönderim hatası:", exc)
        return False


def split_message(message, limit=3800):
    chunks = []
    current = ""

    for line in message.splitlines():
        candidate = current + line + "\n"

        if len(candidate) > limit and current:
            chunks.append(current.rstrip())
            current = line + "\n"
        else:
            current = candidate

    if current.strip():
        chunks.append(current.rstrip())

    return chunks


def send_telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram bilgileri eksik. Rapor konsola yazıldı.")
        return False

    for chunk in split_message(message):
        if not telegram_send(chunk):
            return False

        time.sleep(1)

    return True


# =========================================================
# HTML TABLO OKUYUCU
# =========================================================

class TableParser(HTMLParser):

    def __init__(self):
        super().__init__()

        self.tables = []
        self.current_table = None
        self.current_row = None
        self.current_cell = None

        self.table_depth = 0
        self.in_cell = False
        self.in_anchor = False

        self.current_anchor = []
        self.current_anchor_href = ""

        self.current_links = []
        self.current_hrefs = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs = dict(attrs)

        if tag == "table":
            if self.table_depth == 0:
                self.current_table = []

            self.table_depth += 1

        elif tag == "tr":
            self.current_row = []

        elif tag in ("td", "th"):
            self.current_cell = []
            self.current_links = []
            self.current_hrefs = []
            self.in_cell = True

        elif tag == "a" and self.in_cell:
            self.in_anchor = True
            self.current_anchor = []
            self.current_anchor_href = attrs.get("href", "")

    def handle_data(self, data):
        if self.in_cell and self.current_cell is not None:
            self.current_cell.append(data)

        if self.in_anchor:
            self.current_anchor.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()

        if tag == "a" and self.in_anchor:
            anchor_text = clean_text(" ".join(self.current_anchor))

            if anchor_text:
                self.current_links.append(anchor_text)

            if self.current_anchor_href:
                self.current_hrefs.append(self.current_anchor_href)

            self.in_anchor = False
            self.current_anchor = []
            self.current_anchor_href = ""

        elif tag in ("td", "th") and self.in_cell:
            cell = {
                "text": clean_text(" ".join(self.current_cell or [])),
                "links": list(self.current_links),
                "hrefs": list(self.current_hrefs)
            }

            if self.current_row is not None:
                self.current_row.append(cell)

            self.current_cell = None
            self.current_links = []
            self.current_hrefs = []
            self.in_cell = False

        elif tag == "tr":
            if self.current_row and self.table_depth > 0:
                if self.current_table is not None:
                    self.current_table.append(self.current_row)

            self.current_row = None

        elif tag == "table":
            if self.table_depth > 0:
                self.table_depth -= 1

            if self.table_depth == 0 and self.current_table is not None:
                if self.current_table:
                    self.tables.append(self.current_table)

                self.current_table = None

    def close(self):
        super().close()

        if self.current_row and self.table_depth > 0:
            if self.current_table is not None:
                self.current_table.append(self.current_row)

        if self.current_table:
            self.tables.append(self.current_table)


def parse_tables(page):
    parser = TableParser()
    parser.feed(page)
    parser.close()
    return parser.tables


def get_cell(row, index):
    if index is None or index < 0 or index >= len(row):
        return {
            "text": "",
            "links": [],
            "hrefs": []
        }

    return row[index]


def get_cell_text(row, index):
    return clean_text(get_cell(row, index).get("text", ""))


def find_column(headers, aliases):
    normalized_headers = [normalize(x) for x in headers]
    normalized_aliases = [normalize(x) for x in aliases]

    for alias in normalized_aliases:
        for index, header in enumerate(normalized_headers):
            if header == alias:
                return index

    for alias in normalized_aliases:
        if len(alias) < 4:
            continue

        for index, header in enumerate(normalized_headers):
            if alias in header:
                return index

    return None


# =========================================================
# TARİH VE PİST
# =========================================================

def get_race_date():
    manual_date = os.getenv("TJK_DATE", "").strip()

    if manual_date:
        try:
            dt = datetime.strptime(manual_date, "%Y-%m-%d")
        except ValueError:
            raise ValueError(
                "TJK_DATE YYYY-MM-DD biçiminde olmalıdır."
            )
    else:
        dt = datetime.now(TIMEZONE)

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
        12: "aralik"
    }

    slug = f"{dt.day}-{months[dt.month]}-{dt.year}"
    label = dt.strftime("%d.%m.%Y")

    return dt.date(), slug, label


def date_slug_for_day(day):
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
        12: "aralik"
    }

    return f"{day.day}-{months[day.month]}-{day.year}"


def detect_surface(value):
    text = normalize(value)
    compact = re.sub(r"\s+", "", text)

    if any(x in text for x in ["sentetik", "sent"]):
        return "sentetik"

    if any(x in text for x in ["cim", "grass"]):
        return "cim"

    if any(x in text for x in ["kum", "dirt"]):
        return "kum"

    if re.search(r"\d+sen$", compact):
        return "sentetik"

    if re.search(r"\d+c$", compact):
        return "cim"

    if re.search(r"\d+k$", compact):
        return "kum"

    return None


def extract_distance(value):
    text = clean_text(value)
    match = re.search(r"(?<!\d)(\d{3,4})(?!\d)", text)

    if not match:
        return None

    distance = safe_int(match.group(1))

    if distance is None or not 600 <= distance <= 5000:
        return None

    return distance


def extract_race_number(text):
    value = normalize(text)

    patterns = [
        r"(\d+)\s*\.?\s*kosu",
        r"kosu\s*(\d+)"
    ]

    for pattern in patterns:
        match = re.search(pattern, value)

        if match:
            number = safe_int(match.group(1))

            if number and 1 <= number <= 20:
                return number

    return None


# =========================================================
# PROGRAM SAYFASI
# =========================================================

ALIASES = {
    "number": ["no", "at no", "numara"],
    "name": ["at ismi", "at adi"],
    "age": ["yas"],
    "weight": ["kilo"],
    "jockey": ["jokey"],
    "form": ["son 6", "son6"],
    "hp": ["hnd", "hp", "handikap"],
    "agf": ["agf"],
    "start": ["st", "start"],
    "kgs": ["kgs"],
    "points": ["puan"]
}


def get_column_map(header_row):
    headers = [cell.get("text", "") for cell in header_row]
    columns = {}

    for key, aliases in ALIASES.items():
        columns[key] = find_column(headers, aliases)

    required = [
        "number",
        "name",
        "weight",
        "jockey",
        "form"
    ]

    if all(columns.get(key) is not None for key in required):
        return columns

    # TJK Bülten standart program tablosu:
    # Puan, AGF, No, At İsmi, Yaş, Kilo, Jokey,
    # Sahip/Antr., St, Son 6, Hnd, KGS

    if len(headers) >= 12:
        return {
            "points": 0,
            "agf": 1,
            "number": 2,
            "name": 3,
            "age": 4,
            "weight": 5,
            "jockey": 6,
            "start": 8,
            "form": 9,
            "hp": 10,
            "kgs": 11
        }

    return None


def get_profile_url(cell, base_url):
    for href in cell.get("hrefs", []):
        href = clean_text(href)

        if not href:
            continue

        full_url = urljoin(base_url, href)
        normalized_url = normalize(full_url)

        if "/at/" in normalized_url:
            return full_url

        if "/jokey/" in normalized_url:
            return full_url

    return None


def get_horse_name(cell):
    links = cell.get("links", [])

    if links:
        name = clean_text(links[0])

        if name and len(name) >= 2:
            return name

    value = clean_text(cell.get("text", ""))
    normalized = normalize(value)

    markers = [
        "kapali gozluk",
        "dil bagi",
        "starta kadar",
        "kulaklik",
        "burun bandi",
        "onden giris"
    ]

    positions = []

    for marker in markers:
        position = normalized.find(marker)

        if position >= 0:
            positions.append(position)

    if positions:
        value = value[:min(positions)]

    pedigree = re.search(
        r"\b(?:USA|GB|IRE|AUS|FR|GER|JPN|NZ|ITY|ARG|BRZ)\s*[-–]",
        value,
        re.IGNORECASE
    )

    if pedigree:
        value = value[:pedigree.start()]

    return clean_text(value)


def get_jockey_name(cell):
    links = cell.get("links", [])

    if links:
        return clean_text(links[0])

    value = clean_text(cell.get("text", ""))
    match = re.match(r"^([A-ZÇĞİÖŞÜ]\.[A-ZÇĞİÖŞÜ]+)", value)

    if match:
        return match.group(1)

    return value


def parse_horse_row(row, columns, base_url):
    required = [
        "number",
        "name",
        "weight",
        "jockey",
        "form"
    ]

    if not columns or any(columns.get(key) is None for key in required):
        return None

    number_text = get_cell_text(row, columns["number"])

    if not re.fullmatch(r"\d{1,2}", number_text):
        return None

    number = int(number_text)

    if not 1 <= number <= 30:
        return None

    name_cell = get_cell(row, columns["name"])
    jockey_cell = get_cell(row, columns["jockey"])

    name = get_horse_name(name_cell)
    jockey = get_jockey_name(jockey_cell)

    if not name:
        return None

    weight = parse_number(get_cell_text(row, columns["weight"]))
    age = get_cell_text(row, columns.get("age"))
    form = get_cell_text(row, columns["form"])

    hp_text = get_cell_text(row, columns.get("hp"))
    hp = parse_number(hp_text)

    # Hnd/HP sütunu: standart tabloda 10. hücre.
    # KGS kesinlikle HP olarak kullanılmaz.
    if hp is None and len(row) >= 11:
        fallback = parse_number(get_cell_text(row, 10))

        if fallback is not None and 0 <= fallback <= 200:
            hp = fallback

    if hp is not None and not 0 <= hp <= 200:
        hp = None

    return {
        "number": number,
        "name": name,
        "age": age,
        "weight": weight,
        "jockey": jockey,
        "form": form,
        "hp": hp,
        "hp_raw": hp_text,
        "start": get_cell_text(row, columns.get("start")),
        "kgs": get_cell_text(row, columns.get("kgs")),
        "agf": parse_number(get_cell_text(row, columns.get("agf"))),
        "points": parse_number(get_cell_text(row, columns.get("points"))),
        "horse_url": get_profile_url(name_cell, base_url),
        "jockey_url": get_profile_url(jockey_cell, base_url)
    }


def page_says_no_program(page):
    value = normalize(re.sub(r"<[^>]+>", " ", page))

    if "program bulunamadi" in value:
        return True

    if "bugun yaris yok" in value:
        return True

    if re.search(r"bugun.{0,180}yaris yok", value):
        return True

    if re.search(r"yaris programi.{0,100}bulunmuyor", value):
        return True

    if re.search(r"program.{0,100}mevcut degil", value):
        return True

    return False


def get_program_conditions(page, tables):
    """
    Koşu başlıklarındaki şart, yaş, pist ve mesafe bilgisini
    tablo satırlarıyla eşleştirmeye çalışır.

    Başlık okunamazsa bilinmeyen değer üretmez.
    """

    text = normalize(re.sub(r"<[^>]+>", " ", page))
    text = clean_text(text)

    race_blocks = re.split(
        r"(?=\b\d+\s*\.?\s*kosu\b)",
        text
    )

    conditions = []

    for block in race_blocks:
        race_number = extract_race_number(block)

        if not race_number:
            continue

        distance = extract_distance(block)
        surface = detect_surface(block)

        condition = ""

        condition_match = re.search(
            r"\b(handikap\s*\d+|sartli\s*\d+|maiden|kv[- ]?\d+|"
            r"grup\s*\d+|acik\s*\d+|kosu)\b",
            block
        )

        if condition_match:
            condition = clean_text(condition_match.group(1))

        age = ""

        age_match = re.search(
            r"(\d+\s*(?:yasli|yas|yasindaki)\s+"
            r"(?:safkan\s+)?(?:ingiliz|arap))",
            block
        )

        if age_match:
            age = age_match.group(1)

        conditions.append({
            "race_number": race_number,
            "distance": distance,
            "surface": surface,
            "condition": condition,
            "age": age,
            "raw": block[:700]
        })

    # Aynı koşu numarası birden fazla blokta yakalanırsa
    # en fazla bilgi içeren blok korunur.
    unique = {}

    for condition in conditions:
        key = condition["race_number"]
        score = sum(
            1 for field in [
                "distance",
                "surface",
                "condition",
                "age"
            ] if condition.get(field)
        )

        old = unique.get(key)

        if old is None or score > old["_score"]:
            condition["_score"] = score
            unique[key] = condition

    return [
        unique[key]
        for key in sorted(unique)
    ]


def parse_race_tables(page, base_url):
    tables = parse_tables(page)
    races = []

    for table in tables:
        if len(table) < 2:
            continue

        columns = None
        header_index = None

        for index, row in enumerate(table[:6]):
            candidate = get_column_map(row)

            if candidate:
                columns = candidate
                header_index = index
                break

        if not columns:
            continue

        horses = []

        for row in table[header_index + 1:]:
            horse = parse_horse_row(row, columns, base_url)

            if horse:
                horses.append(horse)

        if len(horses) >= 2:
            horses.sort(key=lambda item: item["number"])
            races.append(horses)

    page_conditions = get_program_conditions(page, tables)

    conditions = []

    for index, horses in enumerate(races, start=1):
        found = next(
            (
                item for item in page_conditions
                if item["race_number"] == index
            ),
            {}
        )

        conditions.append({
            "race_number": index,
            "distance": found.get("distance"),
            "surface": found.get("surface"),
            "condition": found.get("condition", ""),
            "age": found.get("age", ""),
            "sex": ""
        })

    return races, conditions, tables


def get_program_url(track_slug, date_slug):
    return f"{BASE_URL}/{track_slug}/{date_slug}"


def parse_track_page(track_name, track_slug, date_slug):
    url = get_program_url(track_slug, date_slug)

    try:
        page = fetch_page(url)

    except requests.HTTPError as exc:
        status = getattr(exc.response, "status_code", None)

        return {
            "track": track_name,
            "status": "missing" if status == 404 else "error",
            "races": [],
            "error": str(exc)[:180],
            "diagnostics": {
                "table_count": 0,
                "row_count": 0
            }
        }

    except Exception as exc:
        return {
            "track": track_name,
            "status": "error",
            "races": [],
            "error": str(exc)[:180],
            "diagnostics": {
                "table_count": 0,
                "row_count": 0
            }
        }

    if page_says_no_program(page):
        return {
            "track": track_name,
            "status": "no_program",
            "races": [],
            "diagnostics": {
                "table_count": len(parse_tables(page)),
                "row_count": 0
            }
        }

    races, conditions, tables = parse_race_tables(page, url)

    row_count = sum(len(table) for table in tables)

    if not races:
        return {
            "track": track_name,
            "status": "unreadable",
            "races": [],
            "diagnostics": {
                "table_count": len(tables),
                "row_count": row_count
            }
        }

    return {
        "track": track_name,
        "status": "ok",
        "races": races,
        "conditions": conditions,
        "diagnostics": {
            "table_count": len(tables),
            "row_count": row_count
        }
    }


# =========================================================
# PROFİL SAYFALARI
# =========================================================

def get_profile_page(url):
    global PROFILE_REQUEST_COUNT

    if not url:
        return ""

    with PROFILE_LOCK:
        if url in PROFILE_CACHE:
            return PROFILE_CACHE[url]

        if PROFILE_REQUEST_COUNT >= MAX_PROFILE_REQUESTS:
            return ""

        PROFILE_REQUEST_COUNT += 1

    try:
        page = fetch_page(url)

        with PROFILE_LOCK:
            PROFILE_CACHE[url] = page

        return page

    except Exception:
        return ""


def extract_profile_tables(url):
    page = get_profile_page(url)

    if not page:
        return []

    return parse_tables(page)


def get_age_group(age_text):
    match = re.search(r"(\d+)", normalize(age_text))

    if not match:
        return None

    return safe_int(match.group(1))


def get_sex_group(name, age_text="", profile_page=""):
    """
    Cinsiyet yalnızca açık metin kanıtı varsa belirlenir.
    At ismine bakarak cinsiyet tahmin edilmez.
    """

    text = normalize(" ".join([
        clean_text(name),
        clean_text(age_text),
        clean_text(profile_page[:5000])
    ]))

    female_terms = [
        "disi",
        "kismet",
        "filly",
        "mare"
    ]

    male_terms = [
        "erkek",
        "aygir",
        "horse",
        "colt",
        "stallion"
    ]

    female = any(word in text for word in female_terms)
    male = any(word in text for word in male_terms)

    if female and not male:
        return "disi"

    if male and not female:
        return "erkek"

    return None


def extract_history_records(tables):
    records = []

    for table in tables:
        if not table:
            continue

        headers = [
            normalize(cell.get("text", ""))
            for cell in table[0]
        ]

        date_idx = find_column(headers, ["tarih"])
        city_idx = find_column(headers, ["shr", "sehir", "hipodrom"])
        distance_idx = find_column(headers, ["msf", "pst", "pist", "mesafe"])
        result_idx = find_column(headers, ["drce", "derece"])
        rank_idx = find_column(headers, ["s", "sira", "sonuc"])
        jockey_idx = find_column(headers, ["jokey"])

        if date_idx is None or distance_idx is None:
            continue

        for row in table[1:]:
            if len(row) <= max(date_idx, distance_idx):
                continue

            race_date = parse_date(get_cell_text(row, date_idx))
            distance_text = get_cell_text(row, distance_idx)

            distance = extract_distance(distance_text)
            surface = detect_surface(distance_text)

            if not race_date or not distance:
                continue

            city = (
                get_cell_text(row, city_idx)
                if city_idx is not None else ""
            )

            result = (
                get_cell_text(row, result_idx)
                if result_idx is not None else ""
            )

            rank_text = (
                get_cell_text(row, rank_idx)
                if rank_idx is not None else ""
            )

            jockey = (
                get_cell_text(row, jockey_idx)
                if jockey_idx is not None else ""
            )

            rank = safe_int(rank_text)

            if rank is None:
                rank = safe_int(result)

            records.append({
                "date": race_date,
                "city": city,
                "distance": distance,
                "surface": surface,
                "result": result,
                "rank": rank,
                "jockey": jockey
            })

    return records


def extract_jockey_records(tables):
    records = []

    for table in tables:
        if not table:
            continue

        headers = [
            normalize(cell.get("text", ""))
            for cell in table[0]
        ]

        date_idx = find_column(headers, ["tarih"])
        city_idx = find_column(headers, ["hipodrom", "sehir", "shr"])
        horse_idx = find_column(headers, ["at"])
        surface_idx = find_column(headers, ["pist"])
        result_idx = find_column(headers, ["sonuc", "sira", "derece"])

        if date_idx is None or result_idx is None:
            continue

        for row in table[1:]:
            if len(row) <= max(date_idx, result_idx):
                continue

            race_date = parse_date(
                get_cell_text(row, date_idx)
            )

            if not race_date:
                continue

            result_text = get_cell_text(row, result_idx)

            records.append({
                "date": race_date,
                "city": (
                    get_cell_text(row, city_idx)
                    if city_idx is not None else ""
                ),
                "horse": (
                    get_cell_text(row, horse_idx)
                    if horse_idx is not None else ""
                ),
                "surface": (
                    get_cell_text(row, surface_idx)
                    if surface_idx is not None else ""
                ),
                "result": safe_int(result_text),
                "result_text": result_text
            })

    return records


# =========================================================
# JOKEY VE PİST İSTATİSTİĞİ
# =========================================================

def calculate_jockey_stats(records):
    if not records:
        return None

    usable = [
        record for record in records
        if record.get("result") is not None
    ]

    usable.sort(
        key=lambda record: record.get("date") or datetime.min.date(),
        reverse=True
    )

    usable = usable[:30]

    if len(usable) < MIN_JOCKEY_RACES:
        return None

    wins = sum(
        1 for record in usable
        if record["result"] == 1
    )

    places = sum(
        1 for record in usable
        if record["result"] in (1, 2, 3)
    )

    total = len(usable)

    win_rate = wins / total * 100
    place_rate = places / total * 100

    score = min(
        100,
        win_rate * 2.5 + place_rate * 0.65
    )

    return {
        "races": total,
        "wins": wins,
        "places": places,
        "win_rate": round(win_rate, 1),
        "place_rate": round(place_rate, 1),
        "score": round(score, 1)
    }


def calculate_track_stats(records, city, surface, distance):
    if not records:
        return None

    city_norm = normalize(city)
    surface_norm = normalize(surface or "")

    matched = []

    for record in records:
        record_city = normalize(record.get("city", ""))
        record_surface = normalize(record.get("surface", ""))

        if city_norm and record_city:
            if city_norm not in record_city and record_city not in city_norm:
                continue

        # Pist türü bilinmiyorsa kayıt eşleşmiş sayılmaz.
        if surface_norm:
            if not record_surface:
                continue

            if surface_norm not in record_surface:
                continue

        record_distance = record.get("distance")

        if distance:
            if record_distance is None:
                continue

            # Aynı pist ve en fazla 200 metre fark.
            if abs(record_distance - distance) > 200:
                continue

        if record.get("rank") is None:
            continue

        matched.append(record)

    if len(matched) < MIN_TRACK_RACES:
        return None

    wins = sum(
        1 for record in matched
        if record.get("rank") == 1
    )

    places = sum(
        1 for record in matched
        if record.get("rank") in (1, 2, 3)
    )

    total = len(matched)

    win_rate = wins / total * 100
    place_rate = places / total * 100

    score = min(
        100,
        win_rate * 2.5 + place_rate * 0.65
    )

    return {
        "races": total,
        "wins": wins,
        "places": places,
        "win_rate": round(win_rate, 1),
        "place_rate": round(place_rate, 1),
        "score": round(score, 1)
    }


# =========================================================
# FORM, HP VE KİLO
# =========================================================

def get_form_score(form):
    value = normalize(form)

    if not value or value in ("-", "yok", "veri yok"):
        return None

    digits = re.findall(r"\d+", value)

    if not digits:
        return None

    results = []

    for digit in digits[:6]:
        rank = safe_int(digit)

        if rank is None:
            continue

        if rank == 1:
            results.append(100)
        elif rank == 2:
            results.append(85)
        elif rank == 3:
            results.append(75)
        elif rank == 4:
            results.append(65)
        elif rank == 5:
            results.append(55)
        elif rank == 6:
            results.append(45)
        elif rank <= 10:
            results.append(30)
        else:
            results.append(15)

    if not results:
        return None

    weights = list(range(len(results), 0, -1))
    total_weight = sum(weights)

    return round(
        sum(
            score * weight
            for score, weight in zip(results, weights)
        ) / total_weight,
        1
    )


def get_hp_score(hp):
    if hp is None:
        return None

    return round(
        max(0, min(100, hp / 120 * 100)),
        1
    )


def get_weight_score(weight, horses):
    weights = [
        horse.get("weight")
        for horse in horses
        if horse.get("weight") is not None
    ]

    if weight is None or not weights:
        return None

    minimum = min(weights)
    maximum = max(weights)

    if maximum == minimum:
        return 50.0

    score = 100 - (
        (weight - minimum) / (maximum - minimum) * 100
    )

    return round(max(0, min(100, score)), 1)


# =========================================================
# TARİHSEL KOŞU ARŞİVİ
# =========================================================

def historical_result_url(track_slug, day, race_number):
    date_slug = date_slug_for_day(day)

    return (
        f"{BASE_URL}/sonuclar/"
        f"{date_slug}/{track_slug}/{race_number}-kosu"
    )


def parse_historical_race_page(page, expected_race_number):
    """
    Arşiv sonuç sayfasından koşu şartlarını ve bitiriş tablosunu
    okumaya çalışır.

    Başlık veya tablo alanları okunamazsa eşleşme üretmez.
    """

    text = normalize(re.sub(r"<[^>]+>", " ", page))
    text = clean_text(text)

    distance = extract_distance(text)
    surface = detect_surface(text)

    condition = ""

    condition_match = re.search(
        r"\b(handikap\s*\d+|sartli\s*\d+|maiden|kv[- ]?\d+|grup\s*\d+)\b",
        text
    )

    if condition_match:
        condition = condition_match.group(1)

    age = ""

    age_match = re.search(
        r"(\d+\s*(?:yasli|yas)\s+"
        r"(?:safkan\s+)?(?:ingiliz|arap))",
        text
    )

    if age_match:
        age = age_match.group(1)

    tables = parse_tables(page)
    result_rows = []

    for table in tables:
        if not table:
            continue

        headers = [
            normalize(cell.get("text", ""))
            for cell in table[0]
        ]

        horse_idx = find_column(
            headers,
            ["at", "at ismi", "safkan"]
        )

        rank_idx = find_column(
            headers,
            ["sira", "sonuc", "derece", "bitiris"]
        )

        if horse_idx is None or rank_idx is None:
            continue

        for row in table[1:]:
            if len(row) <= max(horse_idx, rank_idx):
                continue

            horse_cell = get_cell(row, horse_idx)
            horse_name = (
                horse_cell.get("links", [None])[0]
                if horse_cell.get("links")
                else horse_cell.get("text", "")
            )

            horse_name = clean_text(horse_name)
            rank = safe_int(get_cell_text(row, rank_idx))

            if horse_name and rank is not None:
                result_rows.append({
                    "name": horse_name,
                    "rank": rank,
                    "url": get_profile_url(
                        horse_cell,
                        BASE_URL
                    )
                })

    if not result_rows:
        return None

    return {
        "race_number": expected_race_number,
        "distance": distance,
        "surface": surface,
        "condition": condition,
        "age": age,
        "rows": result_rows
    }


def match_race_conditions(current, historical):
    if not current or not historical:
        return False

    # Mesafe bilinmiyorsa eşleşme kesin kabul edilmez.
    current_distance = current.get("distance")
    historical_distance = historical.get("distance")

    if current_distance is None or historical_distance is None:
        return False

    if current_distance != historical_distance:
        return False

    # Pist bilinmiyorsa eşleşme kesin kabul edilmez.
    current_surface = normalize(current.get("surface") or "")
    historical_surface = normalize(historical.get("surface") or "")

    if not current_surface or not historical_surface:
        return False

    if current_surface != historical_surface:
        return False

    current_condition = normalize(current.get("condition", ""))
    historical_condition = normalize(historical.get("condition", ""))

    # Koşul iki tarafta da varsa aynı olmalı.
    if current_condition and historical_condition:
        if current_condition != historical_condition:
            return False

    # Yaş grubu iki tarafta da varsa aynı olmalı.
    current_age = normalize(current.get("age", ""))
    historical_age = normalize(historical.get("age", ""))

    if current_age and historical_age:
        if current_age != historical_age:
            return False

    return True


def get_historical_days(race_day):
    """
    Aynı ay ve günün son beş yıldaki yarış günlerini oluşturur.
    Gelecek tarih veya bugünün tarihi kullanılmaz.
    """

    days = []

    for years_back in range(1, HISTORY_YEARS + 1):
        try:
            historical_day = race_day.replace(
                year=race_day.year - years_back
            )
        except ValueError:
            continue

        if historical_day >= race_day:
            continue

        days.append(historical_day)

    return days


def infer_horse_sex(profile_url, horse_name):
    if not profile_url:
        return None

    page = get_profile_page(profile_url)

    if not page:
        return None

    return get_sex_group(
        horse_name,
        "",
        page
    )


def get_historical_race_stats(
    track_slug,
    race_day,
    race_number,
    current_condition
):
    """
    Aynı takvim günü, aynı hipodrom ve aynı koşu numarasının
    son beş yıldaki sonuçlarını inceler.

    Pist, mesafe, koşul ve yaş bilgisi kesin eşleşmiyorsa
    o yılın sonucu hesaba katılmaz.

    Cinsiyet grupları ayrı sayılır.
    """

    cache_key = (
        track_slug,
        race_day.isoformat(),
        race_number,
        json.dumps(current_condition, ensure_ascii=False, sort_keys=True)
    )

    if cache_key in HISTORY_CACHE:
        return HISTORY_CACHE[cache_key]

    female_runners = 0
    female_wins = 0
    male_runners = 0
    male_wins = 0
    matched_years = 0
    checked_years = 0

    for historical_day in get_historical_days(race_day):
        checked_years += 1

        url = historical_result_url(
            track_slug,
            historical_day,
            race_number
        )

        try:
            page = fetch_page(url)
        except Exception:
            continue

        historical = parse_historical_race_page(
            page,
            race_number
        )

        if not historical:
            continue

        if not match_race_conditions(
            current_condition,
            historical
        ):
            continue

        matched_years += 1

        profile_tasks = []

        with ThreadPoolExecutor(
            max_workers=min(4, PROFILE_WORKERS)
        ) as executor:

            for row in historical["rows"]:
                profile_tasks.append(
                    (
                        row,
                        executor.submit(
                            infer_horse_sex,
                            row.get("url"),
                            row.get("name")
                        )
                    )
                )

            for row, future in profile_tasks:
                try:
                    sex = future.result()
                except Exception:
                    sex = None

                if sex == "disi":
                    female_runners += 1

                    if row["rank"] == 1:
                        female_wins += 1

                elif sex == "erkek":
                    male_runners += 1

                    if row["rank"] == 1:
                        male_wins += 1

    result = {
        "matched_years": matched_years,
        "checked_years": checked_years,
        "female_runners": female_runners,
        "female_wins": female_wins,
        "male_runners": male_runners,
        "male_wins": male_wins
    }

    if female_runners:
        result["female_win_rate"] = round(
            female_wins / female_runners * 100,
            1
        )
    else:
        result["female_win_rate"] = None

    if male_runners:
        result["male_win_rate"] = round(
            male_wins / male_runners * 100,
            1
        )
    else:
        result["male_win_rate"] = None

    HISTORY_CACHE[cache_key] = result

    return result


def get_history_score(stats, sex_group):
    if not stats or not sex_group:
        return None

    if stats.get("matched_years", 0) < 1:
        return None

    if sex_group == "disi":
        runners = stats.get("female_runners", 0)
        wins = stats.get("female_wins", 0)

    elif sex_group == "erkek":
        runners = stats.get("male_runners", 0)
        wins = stats.get("male_wins", 0)

    else:
        return None

    if runners < HISTORY_MIN_RUNNERS:
        return None

    win_rate = wins / runners * 100

    # Bu puan yalnızca tarihsel cinsiyet grubunun
    # aynı koşu tipindeki kazanma sıklığını temsil eder.
    # Tek başına atın kazanma olasılığı değildir.
    return round(max(0, min(100, win_rate * 2.5)), 1)


# =========================================================
# AT ZENGİNLEŞTİRME
# =========================================================

def enrich_horse(
    horse,
    city,
    track_slug,
    race_day,
    race_number,
    condition
):
    horse_tables = extract_profile_tables(
        horse.get("horse_url")
    )

    jockey_tables = extract_profile_tables(
        horse.get("jockey_url")
    )

    horse_page = (
        get_profile_page(horse.get("horse_url"))
        if horse.get("horse_url") else ""
    )

    jockey_records = extract_jockey_records(
        jockey_tables
    )

    horse_history = extract_history_records(
        horse_tables
    )

    sex_group = get_sex_group(
        horse.get("name", ""),
        horse.get("age", ""),
        horse_page
    )

    jockey_stats = calculate_jockey_stats(
        jockey_records
    )

    track_stats = calculate_track_stats(
        horse_history,
        city,
        condition.get("surface"),
        condition.get("distance")
    )

    horse["sex_group"] = sex_group
    horse["jockey_stats"] = jockey_stats
    horse["track_stats"] = track_stats
    horse["horse_history"] = horse_history

    return horse


# =========================================================
# PUANLAMA
# =========================================================

def calculate_horse_score(horse, horses, history_stats=None):
    form_score = get_form_score(
        horse.get("form")
    )

    hp_score = get_hp_score(
        horse.get("hp")
    )

    weight_score = get_weight_score(
        horse.get("weight"),
        horses
    )

    jockey_score = None

    if horse.get("jockey_stats"):
        jockey_score = horse["jockey_stats"].get("score")

    track_score = None

    if horse.get("track_stats"):
        track_score = horse["track_stats"].get("score")

    history_score = get_history_score(
        history_stats,
        horse.get("sex_group")
    )

    horse["history_stats"] = history_stats
    horse["history_score"] = history_score

    # Temel kriterlerin toplam ağırlığı %85.
    # Tarihsel kriterin ağırlığı %15.
    #
    # Eksik kriterler kalan ağırlığa orantılı dağıtılır.
    # Tarihsel veri yoksa tarihsel ağırlık diğer kriterlere
    # dağıtılır; sahte veri veya sıfır puan eklenmez.

    components = [
        ("Form", form_score, 0.35),
        ("HP", hp_score, 0.20),
        ("Jokey", jockey_score, 0.15),
        ("Pist/Mesafe", track_score, 0.20),
        ("Kilo", weight_score, 0.10)
    ]

    available = [
        (name, score, weight)
        for name, score, weight in components
        if score is not None
    ]

    # Form ve HP zorunlu kriterlerdir.
    if form_score is None or hp_score is None:
        horse["eligible"] = False
        horse["score"] = None

        horse["missing"] = [
            name
            for name, score in [
                ("Form", form_score),
                ("HP", hp_score)
            ]
            if score is None
        ]

        return horse

    if history_score is not None:
        available.append(
            ("Tarihsel", history_score, HISTORY_SCORE_WEIGHT)
        )

    total_weight = sum(
        weight for _, _, weight in available
    )

    if total_weight <= 0:
        horse["eligible"] = False
        horse["score"] = None
        horse["missing"] = ["Puanlama verisi"]
        return horse

    score = sum(
        value * weight
        for _, value, weight in available
    ) / total_weight

    horse["form_score"] = form_score
    horse["hp_score"] = hp_score
    horse["weight_score"] = weight_score
    horse["jockey_score"] = jockey_score
    horse["track_score"] = track_score
    horse["score"] = round(score, 1)
    horse["eligible"] = True

    horse["confidence"] = round(
        total_weight,
        2
    )

    horse["missing"] = [
        name
        for name, value in [
            ("Jokey", jockey_score),
            ("Pist/Mesafe", track_score),
            ("Kilo", weight_score),
            ("Tarihsel arşiv", history_score)
        ]
        if value is None
    ]

    if history_score is not None:
        horse["history_applied"] = True
    else:
        horse["history_applied"] = False

    return horse


# =========================================================
# KOŞU ANALİZİ
# =========================================================

def analyze_track(
    track_name,
    track_slug,
    date_slug,
    race_day
):
    result = parse_track_page(
        track_name,
        track_slug,
        date_slug
    )

    if result.get("status") != "ok":
        return result

    city = track_name

    for race_index, horses in enumerate(
        result["races"],
        start=1
    ):
        condition = (
            result["conditions"][race_index - 1]
            if race_index - 1 < len(result["conditions"])
            else {}
        )

        condition["race_number"] = race_index

        tasks = []

        with ThreadPoolExecutor(
            max_workers=PROFILE_WORKERS
        ) as executor:

            for horse in horses:
                tasks.append(
                    executor.submit(
                        enrich_horse,
                        horse,
                        city,
                        track_slug,
                        race_day,
                        race_index,
                        condition
                    )
                )

            for task in as_completed(tasks):
                try:
                    task.result()
                except Exception as exc:
                    print(
                        "At profil analiz hatası:",
                        str(exc)[:120]
                    )

        # Tarihsel aynı koşu karşılaştırması bir kez alınır.
        historical_stats = get_historical_race_stats(
            track_slug,
            race_day,
            race_index,
            condition
        )

        for horse in horses:
            calculate_horse_score(
                horse,
                horses,
                historical_stats
            )

        horses.sort(
            key=lambda item: (
                item.get("eligible", False),
                item.get("score") or -1
            ),
            reverse=True
        )

    return result


# =========================================================
# RAPOR FORMATLAMA
# =========================================================

def get_close_group(ranked):
    if not ranked:
        return []

    leader = ranked[0]["score"]

    return [
        horse for horse in ranked
        if leader - horse["score"] <= CLOSE_GAP
    ]


def gap_label(gap):
    if gap <= 1:
        return "Çok yakın"

    if gap <= 3:
        return "Yakın"

    if gap <= 7:
        return "Belirgin fark"

    return "Açık fark"


def format_ranked_horse(horse, rank):
    parts = [
        f"{rank}. {horse['number']} - {horse['name']}",
        f"Puan: {horse['score']:.1f}"
    ]

    if horse.get("hp") is not None:
        parts.append(f"HP: {horse['hp']:.0f}")
    else:
        parts.append("HP: Veri yok")

    if horse.get("weight") is not None:
        parts.append(f"Kilo: {horse['weight']:.1f}")

    if horse.get("form"):
        parts.append(f"Form: {horse['form']}")

    if horse.get("jockey"):
        parts.append(f"Jokey: {horse['jockey']}")

    if horse.get("jockey_stats"):
        stats = horse["jockey_stats"]

        parts.append(
            f"Jokey son {stats['races']} koşu: "
            f"{stats['wins']} birincilik, "
            f"%{stats['win_rate']} kazanma"
        )

    if horse.get("track_stats"):
        stats = horse["track_stats"]

        parts.append(
            f"At pist/mesafe: {stats['races']} koşu, "
            f"%{stats['win_rate']} birincilik"
        )

    if horse.get("history_stats"):
        stats = horse["history_stats"]

        if horse.get("sex_group") == "disi":
            group_runners = stats.get("female_runners", 0)
            group_wins = stats.get("female_wins", 0)

        elif horse.get("sex_group") == "erkek":
            group_runners = stats.get("male_runners", 0)
            group_wins = stats.get("male_wins", 0)

        else:
            group_runners = 0
            group_wins = 0

        if group_runners:
            parts.append(
                f"Aynı koşu arşivi: {stats['matched_years']} yıl, "
                f"cinsiyet grubu {group_wins}/{group_runners} birincilik"
            )

    if horse.get("missing"):
        parts.append(
            "Eksik kriter: " + ", ".join(horse["missing"])
        )

    return " | ".join(parts)


def format_unranked_horse(horse):
    parts = [
        f"No {horse['number']} {horse['name']}"
    ]

    if horse.get("hp") is not None:
        parts.append(f"HP: {horse['hp']:.0f}")
    else:
        parts.append("HP: Veri yok")

    if horse.get("form"):
        parts.append(f"Form: {horse['form']}")

    if horse.get("jockey"):
        parts.append(f"Jokey: {horse['jockey']}")

    if horse.get("missing"):
        parts.append(
            "Eksik: " + ", ".join(horse["missing"])
        )

    return " | ".join(parts)


# =========================================================
# TARİHSEL ÖZET
# =========================================================

def build_history_summary(result):
    summary = []

    for race_index, horses in enumerate(
        result.get("races", []),
        start=1
    ):
        stats = None

        for horse in horses:
            if horse.get("history_stats"):
                stats = horse["history_stats"]
                break

        if not stats:
            summary.append({
                "race_number": race_index,
                "matched_years": 0,
                "female_runners": 0,
                "female_wins": 0,
                "male_runners": 0,
                "male_wins": 0
            })
        else:
            summary.append({
                "race_number": race_index,
                "matched_years": stats.get("matched_years", 0),
                "female_runners": stats.get("female_runners", 0),
                "female_wins": stats.get("female_wins", 0),
                "male_runners": stats.get("male_runners", 0),
                "male_wins": stats.get("male_wins", 0)
            })

    result["history_summary"] = summary

    return summary


# =========================================================
# ÖRNEK ALTILI VE SIRALI İKİLİ
# =========================================================

def append_betting_examples(lines, results):
    lines.extend([
        "",
        "==========================",
        "ÖRNEK ALTILI GANYAN KUPONU",
        "Toplam örnek bütçe: 100 TL",
        "Bu kupon yalnızca analiz amaçlıdır.",
        "Gerçek bahis işlemi yapılmaz.",
        ""
    ])

    available_races = []

    for result in results:
        if result.get("status") != "ok":
            continue

        for race_index, horses in enumerate(
            result.get("races", []),
            start=1
        ):
            ranked = [
                horse for horse in horses
                if horse.get("eligible")
            ]

            if ranked:
                available_races.append({
                    "track": result["track"],
                    "race": race_index,
                    "horses": ranked
                })

    if len(available_races) >= 6:
        selected = available_races[:6]

        for index, item in enumerate(selected, start=1):
            horses = item["horses"][:3]

            selections = " - ".join(
                str(horse["number"])
                for horse in horses
            )

            lines.append(
                f"{index}. Ayak: {item['track']} "
                f"{item['race']}. koşu | {selections}"
            )

        lines.append(
            "Örnek toplam bütçe: 100 TL"
        )

    else:
        lines.append(
            "Altı ayaklı örnek kupon için yeterli "
            "sayıda sıralanabilir koşu bulunamadı."
        )

    lines.extend([
        "",
        "EN GÜÇLÜ SIRALI İKİLİ TAHMİNİ",
        "Birinci ve ikinci sırası ayrı ayrı belirtilmiştir."
    ])

    candidates = []

    for result in results:
        if result.get("status") != "ok":
            continue

        for race_index, horses in enumerate(
            result.get("races", []),
            start=1
        ):
            ranked = [
                horse for horse in horses
                if horse.get("eligible")
            ]

            if len(ranked) >= 2:
                candidates.append({
                    "track": result["track"],
                    "race": race_index,
                    "horses": ranked
                })

    if candidates:
        # En yüksek puanlı ilk iki atın puan farkı
        # küçük olan koşular önceliklidir.
        candidates.sort(
            key=lambda item: (
                item["horses"][0]["score"]
                - item["horses"][1]["score"],
                -item["horses"][0]["score"]
            )
        )

        best = candidates[0]
        horses = best["horses"]

        lines.append(
            f"{best['track']} {best['race']}. koşu:"
        )

        lines.append(
            f"1. {horses[0]['number']} {horses[0]['name']}"
        )

        lines.append(
            f"2. {horses[1]['number']} {horses[1]['name']}"
        )

        if len(horses) >= 3:
            lines.append(
                f"Alternatif: {horses[2]['number']} "
                f"{horses[2]['name']}"
            )

    else:
        lines.append(
            "Sıralı ikili tahmini için yeterli "
            "sıralanabilir koşu bulunamadı."
        )

    lines.extend([
        "",
        "Sıralı ikili tahmini kesin sonuç veya garanti değildir.",
        "Puanlar kazanma olasılığı değildir.",
        "Gerçek bahis işlemi yapılmaz.",
        "==========================",
        ""
    ])


# =========================================================
# ANA RAPOR
# =========================================================

def build_report(results, date_label):
    lines = [
        f"TJK AT YARIŞI ANALİZİ v{VERSION}",
        f"Tarih: {date_label}",
        f"Veri kaynağı: {BASE_URL}",
        (
            "Tarihsel karşılaştırma: Son 5 yılın aynı takvim günü, "
            "aynı hipodrom ve aynı koşu numarası."
        ),
        (
            "Tarihsel eşleşmede koşul, pist, mesafe ve yaş "
            "bilgileri kontrol edilir."
        ),
        "Dişi ve erkek istatistikleri birbirinden ayrı tutulur.",
        "Puanlar kazanma olasılığı değildir.",
        "Gerçek bahis işlemi yapılmaz.",
        (
            "Temel puanlama: Form %35 | HP %20 | Jokey %15 | "
            "Pist/Mesafe %20 | Kilo %10."
        ),
        "Tarihsel koşu verisi varsa ek ağırlık %15.",
        "Eksik istatistikler mevcut kriterlere orantılı dağıtılır.",
        "Form veya HP eksikse at puan sıralamasına girmez.",
        f"Sıralanan atlarda ilk {TOP_HORSES} gösterilir.",
        f"Lidere {CLOSE_GAP:.1f} puan yakın atlar yakın aday grubudur.",
        "--------------------------",
        ""
    ]

    counters = {
        "program_tracks": 0,
        "no_program_tracks": 0,
        "missing_tracks": 0,
        "unreadable_tracks": 0,
        "error_tracks": 0,
        "total_races": 0,
        "total_horses": 0,
        "ranked_horses": 0,
        "unranked_horses": 0,
        "jockey_data_count": 0,
        "track_data_count": 0,
        "horse_profile_count": 0,
        "history_race_count": 0,
        "close_group_count": 0
    }

    for result in results:
        track = result["track"]
        status = result["status"]
        diagnostics = result.get("diagnostics", {})

        if status == "no_program":
            counters["no_program_tracks"] += 1

            lines.extend([
                f"{track}: Bugün program bulunmuyor.",
                ""
            ])

            continue

        if status == "missing":
            counters["missing_tracks"] += 1

            lines.extend([
                f"{track}: Program sayfası bulunamadı.",
                ""
            ])

            continue

        if status == "unreadable":
            counters["unreadable_tracks"] += 1

            lines.extend([
                f"{track}: Sayfa bulundu ancak veri okunamadı. "
                f"Tablo: {diagnostics.get('table_count', 0)} | "
                f"Satır: {diagnostics.get('row_count', 0)}",
                ""
            ])

            continue

        if status == "error":
            counters["error_tracks"] += 1

            lines.extend([
                f"{track}: Erişim hatası - "
                f"{result.get('error', 'Bilinmeyen hata')}",
                ""
            ])

            continue

        if status != "ok":
            continue

        counters["program_tracks"] += 1

        lines.extend([
            track.upper(),
            ""
        ])

        conditions = result.get("conditions", [])

        for race_index, horses in enumerate(
            result["races"],
            start=1
        ):
            counters["total_races"] += 1
            counters["total_horses"] += len(horses)

            condition = (
                conditions[race_index - 1]
                if race_index - 1 < len(conditions)
                else {}
            )

            distance = condition.get("distance")
            surface = condition.get("surface")

            ranked = [
                horse for horse in horses
                if horse.get("eligible")
            ]

            unranked = [
                horse for horse in horses
                if not horse.get("eligible")
            ]

            counters["ranked_horses"] += len(ranked)
            counters["unranked_horses"] += len(unranked)

            for horse in horses:
                if horse.get("jockey_stats"):
                    counters["jockey_data_count"] += 1

                if horse.get("track_stats"):
                    counters["track_data_count"] += 1

                if horse.get("horse_history"):
                    counters["horse_profile_count"] += 1

            race_title = (
                f"{race_index}. Koşu | {len(horses)} at"
            )

            if distance and surface:
                race_title += (
                    f" | {distance} m {surface.upper()}"
                )
            else:
                race_title += " | Pist/mesafe bilgisi yok"

            lines.append(race_title)

            history_rows = result.get("history_summary", [])

            race_history = next(
                (
                    item for item in history_rows
                    if item.get("race_number") == race_index
                ),
                None
            )

            if race_history:
                matched_years = race_history.get(
                    "matched_years",
                    0
                )

                lines.append(
                    f"Son 5 yıl eşleşen yıl: {matched_years}"
                )

                lines.append(
                    "Dişi geçmişi: "
                    f"{race_history.get('female_wins', 0)} / "
                    f"{race_history.get('female_runners', 0)}"
                )

                lines.append(
                    "Erkek geçmişi: "
                    f"{race_history.get('male_wins', 0)} / "
                    f"{race_history.get('male_runners', 0)}"
                )

                if matched_years == 0:
                    lines.append(
                        "Kesin tarihsel koşul eşleşmesi bulunamadı; "
                        "tarihsel puan uygulanmadı."
                    )
                else:
                    counters["history_race_count"] += 1

            lines.append(
                f"Puan sıralamasına uygun: {len(ranked)} | "
                f"Eksik verili: {len(unranked)}"
            )

            close_group = get_close_group(ranked)
            counters["close_group_count"] += len(close_group)

            if ranked:
                if len(ranked) >= 2:
                    gap = round(
                        ranked[0]["score"] - ranked[1]["score"],
                        1
                    )

                    lines.append(
                        f"1.-2. puan farkı: {gap:.1f} | "
                        f"{gap_label(gap)}"
                    )

                for rank, horse in enumerate(
                    ranked[:TOP_HORSES],
                    start=1
                ):
                    lines.append("")

                    lines.append(
                        format_ranked_horse(horse, rank)
                    )

                    if horse.get("sex_group"):
                        sex_label = (
                            "Dişi"
                            if horse["sex_group"] == "disi"
                            else "Erkek"
                        )

                        lines.append(
                            f"Cinsiyet grubu: {sex_label}"
                        )

                    if horse.get("history_applied"):
                        lines.append(
                            "Tarihsel aynı koşu cinsiyet "
                            f"istatistiği puana uygulandı: "
                            f"{horse['history_score']:.1f}/100"
                        )

                if len(close_group) >= 2:
                    lines.extend([
                        "",
                        "YAKIN ADAY GRUBU"
                    ])

                    leader_score = ranked[0]["score"]

                    for horse in close_group:
                        difference = round(
                            leader_score - horse["score"],
                            1
                        )

                        lines.append(
                            f"No {horse['number']} {horse['name']} "
                            f"({horse['score']:.1f} puan, "
                            f"liderden {difference:.1f} puan geride)"
                        )

                else:
                    lines.extend([
                        "",
                        "Yakın aday grubu oluşmadı."
                    ])

            else:
                lines.append(
                    "Bu koşuda puan sıralamasına uygun at bulunamadı."
                )

            if unranked:
                lines.extend([
                    "",
                    "EKSİK VERİLİ ATLAR - PUAN SIRALAMASINA ALINMADI"
                ])

                for horse in unranked:
                    lines.append(
                        format_unranked_horse(horse)
                    )

            lines.append("")

        lines.extend([
            "--------------------------",
            ""
        ])

    append_betting_examples(lines, results)

    lines.extend([
        "ÖZET",
        f"Program bulunan hipodrom: {counters['program_tracks']}",
        f"Program olmadığı belirtilen: {counters['no_program_tracks']}",
        f"Sayfası bulunamayan: {counters['missing_tracks']}",
        f"Verisi okunamayan: {counters['unreadable_tracks']}",
        f"Erişim hatası: {counters['error_tracks']}",
        f"Analiz edilen koşu: {counters['total_races']}",
        f"Analiz edilen at: {counters['total_horses']}",
        f"Puan sıralamasına giren at: {counters['ranked_horses']}",
        f"Eksik veri nedeniyle sıralanmayan at: {counters['unranked_horses']}",
        f"Jokey istatistiği kullanılabilen at kaydı: {counters['jockey_data_count']}",
        f"Pist/mesafe istatistiği kullanılabilen at kaydı: {counters['track_data_count']}",
        f"At profili okunabilen kayıt: {counters['horse_profile_count']}",
        f"Tarihsel koşu eşleşmesi bulunan koşu: {counters['history_race_count']}",
        f"Yakın aday grubundaki at sayısı: {counters['close_group_count']}",
        "",
        "Jokey istatistiği son 30 okunabilen geçmiş koşuya dayanır.",
        (
            "Tarihsel arşiv yalnızca aynı takvim günü, hipodrom ve "
            "koşu numarası üzerinden kontrol edilir."
        ),
        (
            "Tarihsel koşul, pist, mesafe ve yaş bilgileri "
            "kesin eşleşmediğinde o yıl hesaba katılmaz."
        ),
        (
            "Dişi ve erkek istatistikleri ayrı hesaplanır. "
            "Cinsiyeti belirlenemeyen atlara tarihsel cinsiyet "
            "puanı uygulanmaz."
        ),
        (
            "Pist/mesafe istatistiğinde pist türü aynı, "
            "mesafe farkı en fazla 200 metre olmalıdır."
        ),
        "Yeterli geçmiş veri yoksa ilgili kriter puanlamaya alınmaz.",
        "Form veya HP verisi olmayan at puan sıralamasına alınmaz.",
        "Puanlar kazanma olasılığı veya kazanç garantisi değildir.",
        "Örnek kupon gerçek bahis önerisi değildir.",
        "Sistem gerçek bahis işlemi yapmaz."
    ])

    return "\n".join(lines)


# =========================================================
# DURUM DOSYASI
# =========================================================

def save_state(results, date_label):
    state = {
        "version": VERSION,
        "date": date_label,
        "updated_at": datetime.now(
            TIMEZONE
        ).isoformat(),
        "tracks": []
    }

    for result in results:
        track_data = {
            "track": result["track"],
            "status": result["status"],
            "races": [],
            "diagnostics": result.get("diagnostics", {})
        }

        for race_index, horses in enumerate(
            result.get("races", []),
            start=1
        ):
            race_data = {
                "race": race_index,
                "horses": []
            }

            ranked = [
                horse for horse in horses
                if horse.get("eligible")
            ]

            close_group = get_close_group(ranked)

            close_numbers = {
                horse["number"]
                for horse in close_group
            }

            for horse in horses:
                race_data["horses"].append({
                    "number": horse["number"],
                    "name": horse["name"],
                    "jockey": horse["jockey"],
                    "score": horse.get("score"),
                    "eligible": horse.get("eligible", False),
                    "close_group": (
                        horse["number"] in close_numbers
                    ),
                    "hp": horse.get("hp"),
                    "weight": horse.get("weight"),
                    "form": horse.get("form"),
                    "confidence": horse.get("confidence"),
                    "missing": horse.get("missing", []),
                    "sex_group": horse.get("sex_group"),
                    "jockey_stats": horse.get("jockey_stats"),
                    "track_stats": horse.get("track_stats"),
                    "history_stats": horse.get("history_stats"),
                    "history_score": horse.get("history_score"),
                    "form_score": horse.get("form_score"),
                    "hp_score": horse.get("hp_score"),
                    "weight_score": horse.get("weight_score"),
                    "jockey_score": horse.get("jockey_score"),
                    "track_score": horse.get("track_score")
                })

            track_data["races"].append(race_data)

        state["tracks"].append(track_data)

    temp_file = STATE_FILE + ".tmp"

    with open(temp_file, "w", encoding="utf-8") as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2,
            default=str
        )

    os.replace(temp_file, STATE_FILE)


# =========================================================
# ANA PROGRAM
# =========================================================

def main():
    race_day, date_slug, date_label = get_race_date()

    print("TJK ANALİZ v" + VERSION)
    print("Tarih:", date_label)
    print("Hipodrom sayısı:", len(TRACKS))
    print("Veri kaynağı:", BASE_URL)
    print("Son 5 yıl aynı gün arşiv kontrolü aktif.")
    print("Cinsiyet grupları ayrı analiz edilir.")
    print("Maksimum profil isteği:", MAX_PROFILE_REQUESTS)

    results = []

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {}

        for track_name, slug in TRACKS.items():
            future = executor.submit(
                analyze_track,
                track_name,
                slug,
                date_slug,
                race_day
            )

            futures[future] = track_name

        for future in as_completed(futures):
            track_name = futures[future]

            try:
                result = future.result()

            except Exception as exc:
                result = {
                    "track": track_name,
                    "status": "error",
                    "races": [],
                    "error": str(exc)[:180],
                    "diagnostics": {}
                }

            results.append(result)

            diagnostics = result.get("diagnostics", {})

            print(
                track_name,
                "| Durum:", result["status"],
                "| Tablo:", diagnostics.get("table_count", 0),
                "| Satır:", diagnostics.get("row_count", 0),
                "| Koşu:", len(result.get("races", [])),
                "| At:", sum(
                    len(race)
                    for race in result.get("races", [])
                )
            )

    order = list(TRACKS.keys())

    results.sort(
        key=lambda item: order.index(item["track"])
    )

    for result in results:
        if result.get("status") == "ok":
            build_history_summary(result)

    report = build_report(
        results,
        date_label
    )

    print("\n" + report)

    print(
        "\nToplam profil isteği:",
        PROFILE_REQUEST_COUNT
    )

    print(
        "Önbellekteki profil:",
        len(PROFILE_CACHE)
    )

    print(
        "Tarihsel arşiv önbelleği:",
        len(HISTORY_CACHE)
    )

    try:
        save_state(
            results,
            date_label
        )

        print(
            "\nDurum dosyası kaydedildi:",
            STATE_FILE
        )

    except Exception as exc:
        print(
            "Durum kaydı hatası:",
            exc
        )

    sent = send_telegram(report)

    if sent:
        print("Telegram raporu gönderildi.")
    else:
        print("Telegram raporu gönderilemedi.")


if __name__ == "__main__":
    main()
