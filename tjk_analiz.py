import os
import re
import json
import time
import html
import requests
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo
from html.parser import HTMLParser
from urllib.parse import urljoin
from concurrent.futures import ThreadPoolExecutor, as_completed

# =========================================================
# TJK AT YARISI ANALIZI v5.3
# SON 5 YIL TARIHSEL KOSU KARSILASTIRMASI
# AYNI TARIH + HIPODROM + KOSU NO + KOSUL + PIST + MESAFE + YAS
# DISI / ERKEK ISTATISTIKLERI AYRI
# SADECE ANALIZ - GERCEK BAHIS YOK
# =========================================================

VERSION = "5.3"
BASE_URL = "https://tjkbulten.com"

TRACKS = {
    "Adana": "adana",
    "Ankara": "ankara",
    "Antalya": "antalya",
    "Bursa": "bursa",
    "İstanbul": "istanbul",
    "İzmir": "izmir",
    "Kocaeli": "kocaeli",
}

TIMEOUT = 18
MAX_WORKERS = 7
PROFILE_WORKERS = 8
TOP_HORSES = 5
CLOSE_GAP = 3.0

STATE_FILE = "tjk_state.json"
MAX_PROFILE_REQUESTS = 140

HISTORY_YEARS = 5
HISTORY_SCORE_WEIGHT = 0.15
HISTORY_MIN_MATCHES = 1

MIN_JOCKEY_RACES = 5
MIN_TRACK_RACES = 2

ALTILI_BUDGET_TL = 100.0
ALTILI_MAX_COMBINATIONS = 100

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8",
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)

PROFILE_CACHE = {}
PROFILE_LOCK = __import__("threading").Lock()
PROFILE_REQUEST_COUNT = 0

HISTORY_CACHE = {}
HISTORY_DIAGNOSTICS = Counter()


# =========================================================
# METIN VE SAYI YARDIMCILARI
# =========================================================

def clean_text(value):
    value = html.unescape(str(value or ""))
    value = value.replace("\xa0", " ")
    value = value.replace("\u200b", "")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize(value):
    value = clean_text(value).lower().replace("\u0307", "")
    replacements = {
        "ı": "i",
        "ş": "s",
        "ğ": "g",
        "ü": "u",
        "ö": "o",
        "ç": "c",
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


def fetch_page(url):
    response = SESSION.get(url, timeout=TIMEOUT)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    return response.text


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

        self.in_cell = False
        self.in_anchor = False

        self.current_anchor = []
        self.current_anchor_href = ""

        self.current_links = []
        self.current_hrefs = []

        self.table_depth = 0
        self.loose_rows = []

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
                "hrefs": list(self.current_hrefs),
            }

            if self.current_row is not None:
                self.current_row.append(cell)

            self.current_cell = None
            self.current_links = []
            self.current_hrefs = []
            self.in_cell = False

        elif tag == "tr":
            if self.current_row:
                if self.table_depth > 0 and self.current_table is not None:
                    self.current_table.append(self.current_row)
                else:
                    self.loose_rows.append(self.current_row)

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

        if self.loose_rows:
            self.tables.append(self.loose_rows)


def parse_tables(page):
    parser = TableParser()
    parser.feed(page)
    parser.close()
    return parser.tables


# =========================================================
# TARİH VE PROFİL YARDIMCILARI
# =========================================================

MONTH_SLUGS = {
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


def get_race_date():
    manual_date = os.getenv("TJK_DATE", "").strip()

    if manual_date:
        try:
            dt = datetime.strptime(manual_date, "%Y-%m-%d")
        except ValueError:
            raise ValueError(
                "TJK_DATE YYYY-MM-DD biciminde olmalidir."
            )
    else:
        dt = datetime.now(ZoneInfo("Europe/Istanbul"))

    slug = (
        f"{dt.day}-"
        f"{MONTH_SLUGS[dt.month]}-"
        f"{dt.year}"
    )

    return slug, dt.strftime("%d.%m.%Y")


def make_date_slug(dt):
    return (
        f"{dt.day}-"
        f"{MONTH_SLUGS[dt.month]}-"
        f"{dt.year}"
    )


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
        "onden giris",
    ]

    positions = []

    for marker in markers:
        pos = normalized.find(marker)

        if pos >= 0:
            positions.append(pos)

    if positions:
        value = value[:min(positions)]

    pedigree = re.search(
        r"\b(?:USA|GB|IRE|AUS|FR|GER|JPN|NZ|ITY|ARG|BRZ)\s*[-–]",
        value,
        re.IGNORECASE,
    )

    if pedigree:
        value = value[:pedigree.start()]

    return clean_text(value)


def get_jockey_name(cell):
    links = cell.get("links", [])

    if links:
        candidate = clean_text(links[0])

        if candidate:
            return candidate

    value = clean_text(cell.get("text", ""))

    match = re.match(
        r"^([A-ZÇĞİÖŞÜ]\.[A-ZÇĞİÖŞÜ]+)",
        value,
    )

    if match:
        return match.group(1)

    return value


# =========================================================
# PROGRAM TABLOLARI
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
    "points": ["puan"],
}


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
        "form",
    ]

    if all(columns.get(key) is not None for key in required):
        return columns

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
            "kgs": 11,
        }

    return None


def get_cell(row, index):
    if index is None or index < 0 or index >= len(row):
        return {
            "text": "",
            "links": [],
            "hrefs": [],
        }

    return row[index]


def get_cell_text(row, index):
    return clean_text(get_cell(row, index).get("text", ""))


def parse_horse_row(row, columns, base_url):
    if not columns:
        return None

    required = [
        "number",
        "name",
        "weight",
        "jockey",
        "form",
    ]

    if any(columns.get(key) is None for key in required):
        return None

    max_index = max(columns[key] for key in required)

    if len(row) <= max_index:
        return None

    number_text = get_cell_text(row, columns["number"])

    if not re.fullmatch(r"\d{1,2}", number_text):
        return None

    number = int(number_text)

    if number < 1 or number > 30:
        return None

    name_cell = get_cell(row, columns["name"])
    jockey_cell = get_cell(row, columns["jockey"])

    name = get_horse_name(name_cell)

    if not name or len(name) < 2:
        return None

    weight = parse_number(
        get_cell_text(row, columns["weight"])
    )

    if weight is None or not 35 <= weight <= 90:
        return None

    jockey = get_jockey_name(jockey_cell)

    if not jockey:
        return None

    hp = None

    if columns.get("hp") is not None:
        hp = parse_number(
            get_cell_text(row, columns["hp"])
        )

        if hp is not None and not 0 <= hp <= 200:
            hp = None

    form = get_cell_text(row, columns["form"])
    age = get_cell_text(row, columns.get("age"))
    agf = get_cell_text(row, columns.get("agf"))
    start = get_cell_text(row, columns.get("start"))
    kgs = get_cell_text(row, columns.get("kgs"))

    return {
        "number": number,
        "name": name,
        "age": age,
        "weight": weight,
        "jockey": jockey,
        "form": form,
        "hp": hp,
        "agf": agf,
        "start": start,
        "kgs": kgs,
        "horse_url": get_profile_url(name_cell, base_url),
        "jockey_url": get_profile_url(jockey_cell, base_url),
        "score": None,
        "eligible": False,
        "confidence": "Dusuk veri",
        "missing": [],
        "jockey_stats": None,
        "horse_history": None,
        "track_score": None,
        "jockey_score": None,
    }


def is_header_row(row):
    texts = [
        normalize(cell.get("text", ""))
        for cell in row
    ]

    joined = " ".join(texts)

    return (
        ("at ismi" in joined or "at adi" in joined)
        and "kilo" in joined
        and "jokey" in joined
        and ("son 6" in joined or "son6" in joined)
    )


def parse_one_table(table, base_url):
    races = []
    current_horses = []
    columns = None

    for row in table:
        if is_header_row(row):
            if len(current_horses) >= 2:
                races.append(current_horses)

            current_horses = []
            columns = get_column_map(row)
            continue

        if columns is None and len(row) >= 12:
            columns = {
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
                "kgs": 11,
            }

        if columns is None:
            continue

        horse = parse_horse_row(row, columns, base_url)

        if horse:
            current_horses.append(horse)

    if len(current_horses) >= 2:
        races.append(current_horses)

    clean_races = []

    for race in races:
        unique = {}

        for horse in race:
            key = (
                horse["number"],
                normalize(horse["name"]),
            )

            unique[key] = horse

        race = list(unique.values())

        if len(race) >= 2:
            clean_races.append(race)

    return clean_races


def parse_page_tables(page, base_url):
    tables = parse_tables(page)
    all_races = []

    for table in tables:
        all_races.extend(
            parse_one_table(table, base_url)
        )

    diagnostics = {
        "table_count": len(tables),
        "row_count": sum(len(table) for table in tables),
        "race_count": len(all_races),
        "horse_count": sum(len(race) for race in all_races),
    }

    return all_races, diagnostics


def page_says_no_program(page):
    text = normalize(re.sub(r"<[^>]+>", " ", page))

    phrases = [
        "bugun yaris yok",
        "bugun program yok",
        "yaris programi bulunamadi",
        "bu tarihte yaris yok",
        "program bulunmamaktadir",
    ]

    return any(phrase in text for phrase in phrases)


# =========================================================
# KOŞU BİLGİLERİ VE TARİHSEL EŞLEŞTİRME
# =========================================================

def extract_race_sections(page):
    plain = clean_text(re.sub(r"<[^>]+>", " ", page))
    plain = re.sub(r"\s+", " ", plain)

    matches = list(
        re.finditer(
            r"(?:^|\b)(\d{1,2})\s*\.\s*(?:kosu|koşu)\b",
            plain,
            re.I,
        )
    )

    sections = {}

    for index, match in enumerate(matches):
        start = match.start()

        if index + 1 < len(matches):
            end = matches[index + 1].start()
        else:
            end = min(len(plain), start + 2400)

        sections[int(match.group(1))] = plain[start:end]

    return sections


def extract_race_conditions(page, race_sections=None):
    sections = race_sections or extract_race_sections(page)
    conditions = []

    for race_number in sorted(sections):
        text = normalize(sections[race_number])

        distance = None
        surface = None

        patterns = [
            r"(\d{3,4})\s*m\s*(kum|cim|sentetik)",
            r"(\d{3,4})\s*(kum|cim|sentetik)",
            r"(kum|cim|sentetik)\s*(\d{3,4})\s*m?",
        ]

        for pattern in patterns:
            match = re.search(pattern, text, re.I)

            if not match:
                continue

            if match.group(1).isdigit():
                distance = int(match.group(1))
                surface_text = match.group(2)
            else:
                surface_text = match.group(1)
                distance = int(match.group(2))

            surface_text = normalize(surface_text)

            if "sent" in surface_text:
                surface = "sentetik"
            elif "cim" in surface_text:
                surface = "cim"
            else:
                surface = "kum"

            break

        conditions.append({
            "race_number": race_number,
            "distance": distance,
            "surface": surface,
            "source": (
                "race_section"
                if distance and surface
                else "missing"
            ),
        })

    return conditions


def normalize_race_class(text):
    value = normalize(text)
    value = re.sub(r"\s+", " ", value)

    patterns = [
        r"handikap\s*[- ]?\s*\d+",
        r"maiden",
        r"sartli\s*[- ]?\s*\d+",
        r"kv\s*[- ]?\s*\d+",
        r"kisa\s*vade\s*[- ]?\s*\d+",
        r"grup\s*[- ]?\s*[ıivx0-9]+",
        r"\b(?:g|gr)\s*[- ]?\s*[ıivx0-9]+",
        r"open\s*[- ]?\s*\d*",
        r"satis\s*[- ]?\s*\d*",
        r"acik\s*[- ]?\s*[a-z0-9ıivx]+",
    ]

    found = []

    for pattern in patterns:
        match = re.search(pattern, value, re.I)

        if match:
            token = re.sub(r"\s+", "", match.group(0))

            if token not in found:
                found.append(token)

    return "|".join(found) if found else ""


def normalize_age_condition(text):
    value = normalize(text)

    if re.search(r"\bher yas\b|\btum yaslar\b", value):
        return "her-yas"

    match = re.search(
        r"(?<!\d)([2-6])\s*(?:yasli\s*)?(?:ve|veya)\s*yukar[iı]",
        value,
    )

    if match:
        return match.group(1) + "+"

    match = re.search(r"(?<!\d)([2-6])\s*\+", value)

    if match:
        return match.group(1) + "+"

    group = re.search(
        r"((?:[2-6]\s*(?:,|ve|veya)\s*)*[2-6])\s*(?:yas|yasli)",
        value,
    )

    if group:
        matches = re.findall(r"[2-6]", group.group(1))
        return ",".join(sorted(set(matches), key=int))

    return ""


def normalize_sex_condition(text):
    value = normalize(text)

    has_female = bool(
        re.search(r"\bdisi\b|\bkisir\b", value)
    )

    has_male = bool(
        re.search(r"\berkek\b", value)
    )

    if has_female and has_male:
        return "karma"

    if has_female:
        return "disi"

    if has_male:
        return "erkek"

    return ""


def extract_race_metadata(section, condition=None):
    text = normalize(section or "")
    condition = condition or {}

    return {
        "class": normalize_race_class(text),
        "age": normalize_age_condition(text),
        "sex_condition": normalize_sex_condition(text),
        "distance": condition.get("distance"),
        "surface": condition.get("surface"),
    }


def horse_sex_from_text(text):
    value = normalize(text)

    if (
        re.search(r"\b(dis|disi|filly|mare)\b", value)
        or re.search(r"\b[2-6]\s*y?\s*d\b", value)
    ):
        return "disi"

    if (
        re.search(r"\b(erkek|colt|horse|gelding|stallion)\b", value)
        or re.search(r"\b[2-6]\s*y?\s*(e|c)\b", value)
    ):
        return "erkek"

    return "bilinmiyor"


def metadata_is_exact_match(today, past):
    required = (
        "class",
        "age",
        "distance",
        "surface",
    )

    for key in required:
        if today.get(key) in (None, ""):
            return False

        if past.get(key) in (None, ""):
            return False

        if today.get(key) != past.get(key):
            return False

    return (
        today.get("sex_condition", "")
        == past.get("sex_condition", "")
    )


def parse_historical_winner(page):
    tables = parse_tables(page)

    for table in tables:
        header = None
        columns = {}

        for index, row in enumerate(table):
            texts = [
                normalize(cell.get("text", ""))
                for cell in row
            ]

            joined = " ".join(texts)

            if (
                ("sira" in joined or "derece" in joined or "sonuc" in joined)
                and ("at" in joined or "isim" in joined)
            ):
                header = index

                columns = {
                    "finish": find_column(
                        texts,
                        ["sira", "s", "derece"],
                    ),
                    "name": find_column(
                        texts,
                        ["at ismi", "at adi", "at"],
                    ),
                    "age": find_column(
                        texts,
                        ["yas"],
                    ),
                }

                break

        rows = table[header + 1:] if header is not None else table

        for row in rows:
            if not row:
                continue

            texts = [
                clean_text(cell.get("text", ""))
                for cell in row
            ]

            finish_index = (
                columns.get("finish")
                if columns
                else 0
            )

            name_index = (
                columns.get("name")
                if columns
                else 1
            )

            age_index = (
                columns.get("age")
                if columns
                else None
            )

            if finish_index is None or name_index is None:
                continue

            if finish_index >= len(texts) or name_index >= len(texts):
                continue

            finish_text = normalize(
                texts[finish_index]
            ).replace(".", "")

            if finish_text not in ("1", "1inci", "bir"):
                continue

            name_cell = row[name_index]

            if name_cell.get("links"):
                name = clean_text(name_cell["links"][0])
            else:
                name = texts[name_index]

            if not name or len(name) < 2:
                continue

            if "at ismi" in normalize(name):
                continue

            if age_index is not None and age_index < len(texts):
                sex_source = texts[age_index]
            else:
                sex_source = " ".join(texts)

            return {
                "winner": name,
                "sex": horse_sex_from_text(sex_source),
                "age_text": sex_source,
            }

    return None


def fetch_historical_race(track_slug, race_number, dt):
    key = (
        track_slug,
        race_number,
        dt.isoformat(),
    )

    if key in HISTORY_CACHE:
        return HISTORY_CACHE[key]

    url = (
        f"{BASE_URL}/sonuclar/"
        f"{make_date_slug(dt)}/"
        f"{track_slug}/"
        f"{race_number}-kosu"
    )

    try:
        page = fetch_page(url)

        sections = extract_race_sections(page)
        section = sections.get(race_number, "")

        conditions = extract_race_conditions(
            page,
            sections,
        )

        condition = next(
            (
                item
                for item in conditions
                if item.get("race_number") == race_number
            ),
            {},
        )

        metadata = extract_race_metadata(
            section,
            condition,
        )

        winner = parse_historical_winner(page)

        result = {
            "metadata": metadata,
            "winner": winner,
            "url": url,
            "fetch_status": "ok",
        }

        if not section:
            result["fetch_status"] = "race_section_missing"

        if not winner:
            result["fetch_status"] = "winner_missing"

        if (
            not metadata.get("class")
            or not metadata.get("age")
            or not metadata.get("distance")
            or not metadata.get("surface")
        ):
            result["fetch_status"] = "metadata_incomplete"

        HISTORY_DIAGNOSTICS[result["fetch_status"]] += 1
        HISTORY_CACHE[key] = result

        return result

    except requests.HTTPError as exc:
        status = (
            exc.response.status_code
            if exc.response is not None
            else 0
        )

        HISTORY_DIAGNOSTICS[f"http_{status}"] += 1

        result = {
            "metadata": {},
            "winner": None,
            "url": url,
            "fetch_status": f"http_{status}",
        }

        HISTORY_CACHE[key] = result
        return result

    except Exception as exc:
        HISTORY_DIAGNOSTICS["request_error"] += 1

        result = {
            "metadata": {},
            "winner": None,
            "url": url,
            "fetch_status": "request_error",
            "error": str(exc)[:120],
        }

        HISTORY_CACHE[key] = result
        return result


def analyze_five_year_history(
    track_slug,
    race_number,
    race_date,
    today_meta,
    horses,
):
    stats = {
        "checked": HISTORY_YEARS,
        "attempted": 0,
        "matched_races": 0,
        "female_wins": 0,
        "male_wins": 0,
        "unknown_wins": 0,
        "female_rate": None,
        "male_rate": None,
        "details": [],
        "unavailable": Counter(),
    }

    for years_back in range(1, HISTORY_YEARS + 1):
        try:
            past_date = race_date.replace(
                year=race_date.year - years_back
            )
        except ValueError:
            past_date = race_date.replace(
                year=race_date.year - years_back,
                day=28,
            )

        stats["attempted"] += 1

        past = fetch_historical_race(
            track_slug,
            race_number,
            past_date,
        )

        if not past:
            stats["unavailable"]["no_response"] += 1
            continue

        status = past.get("fetch_status", "unknown")

        if status != "ok":
            stats["unavailable"][status] += 1
            continue

        if not past.get("winner"):
            stats["unavailable"]["winner_missing"] += 1
            continue

        if not metadata_is_exact_match(
            today_meta,
            past.get("metadata", {}),
        ):
            stats["unavailable"][
                "condition_mismatch_or_missing"
            ] += 1
            continue

        stats["matched_races"] += 1

        sex = past["winner"].get(
            "sex",
            "bilinmiyor",
        )

        if sex == "disi":
            stats["female_wins"] += 1

        elif sex == "erkek":
            stats["male_wins"] += 1

        else:
            stats["unknown_wins"] += 1

        stats["details"].append({
            "year": past_date.year,
            "winner": past["winner"]["winner"],
            "sex": sex,
            "url": past.get("url"),
        })

    known = (
        stats["female_wins"]
        + stats["male_wins"]
    )

    if known:
        stats["female_rate"] = (
            stats["female_wins"] / known * 100
        )

        stats["male_rate"] = (
            stats["male_wins"] / known * 100
        )

    stats["unavailable"] = dict(stats["unavailable"])

    for horse in horses:
        sex = horse_sex_from_text(
            horse.get("age", "")
        )

        horse["sex_group"] = sex
        horse["history_stats"] = stats
        horse["history_score"] = None

        if (
            stats["matched_races"] >= HISTORY_MIN_MATCHES
            and known
        ):
            if sex == "disi":
                horse["history_score"] = round(
                    stats["female_rate"],
                    1,
                )

            elif sex == "erkek":
                horse["history_score"] = round(
                    stats["male_rate"],
                    1,
                )

    return stats


# =========================================================
# AT VE JOKEY PROFIL ISTATISTIKLERI
# =========================================================

def get_profile_tables(url):
    global PROFILE_REQUEST_COUNT

    if not url:
        return None

    with PROFILE_LOCK:
        if url in PROFILE_CACHE:
            return PROFILE_CACHE[url]

        if PROFILE_REQUEST_COUNT >= MAX_PROFILE_REQUESTS:
            PROFILE_CACHE[url] = None
            return None

        PROFILE_REQUEST_COUNT += 1

    try:
        page = fetch_page(url)
        tables = parse_tables(page)

        with PROFILE_LOCK:
            PROFILE_CACHE[url] = tables

        return tables

    except Exception:
        with PROFILE_LOCK:
            PROFILE_CACHE[url] = None

        return None


def extract_history_records(tables):
    records = []

    if not tables:
        return records

    for table in tables:
        header_index = None
        columns = {}

        for index, row in enumerate(table):
            texts = [
                normalize(cell.get("text", ""))
                for cell in row
            ]

            joined = " ".join(texts)

            if (
                "tarih" in joined
                and ("msf" in joined or "pist" in joined)
                and ("drce" in joined or "derece" in joined)
                and (
                    "jokey" in joined
                    or "sehir" in joined
                    or "shr" in joined
                )
            ):
                header_index = index

                columns = {
                    "date": find_column(texts, ["tarih"]),
                    "city": find_column(texts, ["shr", "sehir"]),
                    "distance": find_column(
                        texts,
                        ["msf/pst", "msf", "mesafe"],
                    ),
                    "finish": find_column(
                        texts,
                        ["s", "sira"],
                    ),
                    "jockey": find_column(
                        texts,
                        ["jokey"],
                    ),
                    "time": find_column(
                        texts,
                        ["drce", "derece"],
                    ),
                }

                break

        if header_index is None:
            continue

        for row in table[header_index + 1:]:
            if len(row) < 5:
                continue

            date_text = get_cell_text(
                row,
                columns.get("date"),
            )

            if not re.search(
                r"\d{1,2}\.\d{1,2}\.\d{4}",
                date_text,
            ):
                continue

            distance_text = get_cell_text(
                row,
                columns.get("distance"),
            )

            finish_text = get_cell_text(
                row,
                columns.get("finish"),
            )

            finish = safe_int(finish_text)

            if finish is None or not 1 <= finish <= 30:
                continue

            distance_match = re.search(
                r"(\d{3,4})",
                distance_text,
            )

            distance = (
                int(distance_match.group(1))
                if distance_match
                else None
            )

            surface_text = normalize(distance_text)

            if "sent" in surface_text:
                surface = "sentetik"

            elif "cim" in surface_text:
                surface = "cim"

            elif (
                "kum" in surface_text
                or re.search(r"\d+k\b", surface_text)
            ):
                surface = "kum"

            else:
                surface = None

            records.append({
                "date": date_text,
                "city": get_cell_text(
                    row,
                    columns.get("city"),
                ),
                "distance": distance,
                "surface": surface,
                "finish": finish,
                "jockey": get_cell_text(
                    row,
                    columns.get("jockey"),
                ),
                "time": get_cell_text(
                    row,
                    columns.get("time"),
                ),
            })

    return records


def calculate_jockey_statistics(records):
    if not records:
        return None

    records = records[:30]
    total = len(records)

    if total < MIN_JOCKEY_RACES:
        return {
            "races": total,
            "wins": None,
            "top3": None,
            "win_rate": None,
            "top3_rate": None,
            "score": None,
        }

    wins = sum(
        1 for item in records
        if item["finish"] == 1
    )

    top3 = sum(
        1 for item in records
        if item["finish"] <= 3
    )

    win_rate = wins / total * 100
    top3_rate = top3 / total * 100

    score = (
        win_rate * 0.35
        + top3_rate * 0.65
    )

    return {
        "races": total,
        "wins": wins,
        "top3": top3,
        "win_rate": round(win_rate, 1),
        "top3_rate": round(top3_rate, 1),
        "score": round(score, 1),
    }


def calculate_track_statistics(
    records,
    race_surface,
    race_distance,
):
    if not records or not race_surface or not race_distance:
        return None

    selected = [
        item
        for item in records
        if item.get("surface") == race_surface
        and item.get("distance") is not None
        and abs(item["distance"] - race_distance) <= 200
    ]

    if len(selected) < MIN_TRACK_RACES:
        return None

    total = len(selected)

    wins = sum(
        1 for item in selected
        if item.get("finish") == 1
    )

    top3 = sum(
        1 for item in selected
        if item.get("finish") <= 3
    )

    win_rate = wins / total * 100
    top3_rate = top3 / total * 100

    score = (
        win_rate * 0.35
        + top3_rate * 0.65
    )

    return {
        "races": total,
        "wins": wins,
        "top3": top3,
        "win_rate": round(win_rate, 1),
        "top3_rate": round(top3_rate, 1),
        "score": round(score, 1),
        "match_type": "Ayni pist ve en fazla 200 m fark",
        "surface": race_surface,
        "distance": race_distance,
    }


def enrich_horse(horse, race_surface, race_distance):
    horse_tables = get_profile_tables(
        horse.get("horse_url")
    )

    horse_records = extract_history_records(
        horse_tables
    )

    jockey_tables = get_profile_tables(
        horse.get("jockey_url")
    )

    jockey_records = extract_history_records(
        jockey_tables
    )

    horse["horse_history"] = horse_records

    horse["jockey_stats"] = calculate_jockey_statistics(
        jockey_records
    )

    horse["track_stats"] = calculate_track_statistics(
        horse_records,
        race_surface,
        race_distance,
    )

    if horse["jockey_stats"]:
        horse["jockey_score"] = (
            horse["jockey_stats"]["score"]
        )

    if horse["track_stats"]:
        horse["track_score"] = (
            horse["track_stats"]["score"]
        )


# =========================================================
# PUANLAMA
# =========================================================

def calculate_form_score(form):
    digits = re.findall(r"\d", clean_text(form))

    if not digits:
        return None

    digits = digits[-6:]

    points = {
        "1": 100,
        "2": 80,
        "3": 60,
        "4": 45,
        "5": 35,
        "6": 25,
        "7": 15,
        "8": 5,
        "9": 0,
        "0": 0,
    }

    weights = list(range(1, len(digits) + 1))

    total = 0
    weight_total = 0

    for digit, weight in zip(digits, weights):
        total += points.get(digit, 0) * weight
        weight_total += weight

    if weight_total == 0:
        return None

    return total / weight_total


def calculate_race_scores(horses):
    hp_values = [
        horse["hp"]
        for horse in horses
        if horse["hp"] is not None
    ]

    weight_values = [
        horse["weight"]
        for horse in horses
        if horse["weight"] is not None
    ]

    hp_min = min(hp_values) if hp_values else None
    hp_max = max(hp_values) if hp_values else None

    weight_min = (
        min(weight_values)
        if weight_values
        else None
    )

    weight_max = (
        max(weight_values)
        if weight_values
        else None
    )

    for horse in horses:
        missing = []

        form_score = calculate_form_score(
            horse["form"]
        )

        hp = horse["hp"]
        weight = horse["weight"]

        if form_score is None:
            missing.append("Form")

        if hp is None:
            missing.append("HP")

        if weight is None:
            weight_score = None
            missing.append("Kilo")

        elif weight_max == weight_min:
            weight_score = 50.0

        else:
            weight_score = (
                (weight_max - weight)
                / (weight_max - weight_min)
                * 100
            )

        if hp is None:
            hp_score = None

        elif hp_max == hp_min:
            hp_score = 50.0

        else:
            hp_score = (
                (hp - hp_min)
                / (hp_max - hp_min)
                * 100
            )

        jockey_score = horse.get("jockey_score")
        track_score = horse.get("track_score")

        if jockey_score is None:
            missing.append("Jokey istatistigi")

        if track_score is None:
            missing.append("Pist/mesafe istatistigi")

        if form_score is None or hp_score is None:
            horse["score"] = None
            horse["eligible"] = False
            horse["confidence"] = "Siralamaya uygun degil"

        else:
            components = [
                (form_score, 0.35),
                (hp_score, 0.20),
            ]

            if jockey_score is not None:
                components.append((jockey_score, 0.15))

            if track_score is not None:
                components.append((track_score, 0.20))

            if weight_score is not None:
                components.append((weight_score, 0.10))

            total_weight = sum(
                item[1]
                for item in components
            )

            score = sum(
                value * component_weight
                for value, component_weight in components
            ) / total_weight

            horse["score"] = round(score, 1)
            horse["eligible"] = True

            available_count = len(components)

            if available_count >= 5:
                horse["confidence"] = "Tam veri"

            elif available_count >= 4:
                horse["confidence"] = "Iyi veri"

            elif available_count == 3:
                horse["confidence"] = "Orta veri"

            else:
                horse["confidence"] = "Sinirli veri"

        horse["form_score"] = (
            round(form_score, 1)
            if form_score is not None
            else None
        )

        horse["hp_score"] = (
            round(hp_score, 1)
            if hp_score is not None
            else None
        )

        horse["weight_score"] = (
            round(weight_score, 1)
            if weight_score is not None
            else None
        )

        horse["missing"] = missing

    horses.sort(
        key=lambda horse: (
            horse["eligible"],
            horse["score"]
            if horse["score"] is not None
            else -1,
        ),
        reverse=True,
    )

    return horses


# =========================================================
# HIPODROM ANALIZI
# =========================================================

def analyze_track(track_name, slug, date_slug):
    url = f"{BASE_URL}/{slug}/{date_slug}"

    month_lookup = {
        value: key
        for key, value in MONTH_SLUGS.items()
    }

    parts = date_slug.split("-")

    race_date = datetime(
        int(parts[2]),
        month_lookup[parts[1]],
        int(parts[0]),
    ).date()

    result = {
        "track": track_name,
        "status": "error",
        "races": [],
        "url": url,
        "error": "",
        "diagnostics": {},
    }

    try:
        page = fetch_page(url)

        if page_says_no_program(page):
            result["status"] = "no_program"
            return result

        races, diagnostics = parse_page_tables(
            page,
            url,
        )

        race_sections = extract_race_sections(page)

        conditions = extract_race_conditions(
            page,
            race_sections,
        )

        result["diagnostics"] = diagnostics

        if not races:
            result["status"] = "unreadable"

            result["error"] = (
                f"Tablo: {diagnostics['table_count']} | "
                f"Satir: {diagnostics['row_count']}"
            )

            return result

        history_summary = []

        for race_index, horses in enumerate(races):
            race_number = race_index + 1

            condition = next(
                (
                    item
                    for item in conditions
                    if item.get("race_number") == race_number
                ),
                {
                    "race_number": race_number,
                    "distance": None,
                    "surface": None,
                    "source": "missing",
                },
            )

            race_surface = condition.get("surface")
            race_distance = condition.get("distance")

            with ThreadPoolExecutor(
                max_workers=PROFILE_WORKERS
            ) as executor:

                futures = [
                    executor.submit(
                        enrich_horse,
                        horse,
                        race_surface,
                        race_distance,
                    )
                    for horse in horses
                ]

                for future in as_completed(futures):
                    try:
                        future.result()
                    except Exception:
                        pass

            section = race_sections.get(
                race_number,
                "",
            )

            race_meta = extract_race_metadata(
                section,
                condition,
            )

            history_stats = analyze_five_year_history(
                slug,
                race_number,
                race_date,
                race_meta,
                horses,
            )

            for horse in horses:
                horse["race_history_meta"] = race_meta

            calculate_race_scores(horses)

            for horse in horses:
                horse["history_applied"] = False

                if (
                    horse.get("eligible")
                    and horse.get("history_score") is not None
                ):
                    base_score = horse["score"]

                    horse["score_before_history"] = base_score

                    horse["score"] = round(
                        base_score * (1 - HISTORY_SCORE_WEIGHT)
                        + horse["history_score"] * HISTORY_SCORE_WEIGHT,
                        1,
                    )

                    horse["history_applied"] = True

            horses.sort(
                key=lambda horse: (
                    horse["eligible"],
                    horse["score"]
                    if horse["score"] is not None
                    else -1,
                ),
                reverse=True,
            )

            history_summary.append({
                "race_number": race_number,
                **history_stats,
                "metadata": race_meta,
            })

        result["status"] = "ok"
        result["races"] = races
        result["conditions"] = conditions
        result["history_summary"] = history_summary

        return result

    except requests.HTTPError as exc:
        status = (
            exc.response.status_code
            if exc.response is not None
            else 0
        )

        if status == 404:
            result["status"] = "not_found"
            result["error"] = "HTTP 404"

        else:
            result["status"] = "error"
            result["error"] = f"HTTP {status}"

        return result

    except requests.RequestException as exc:
        result["status"] = "error"
        result["error"] = str(exc)[:180]
        return result

    except Exception as exc:
        result["status"] = "error"
        result["error"] = str(exc)[:180]
        return result


# =========================================================
# RAPOR YARDIMCILARI
# =========================================================

def gap_label(gap):
    if gap >= 10:
        return "Belirgin puan farki"

    if gap >= 5:
        return "Orta puan farki"

    if gap >= 2:
        return "Yakin rakipler var"

    return "Cok yakin puanlama"


def format_percent(value):
    if value is None:
        return "Veri yok"

    return f"%{value:.1f}"


def format_jockey_stats(horse):
    stats = horse.get("jockey_stats")

    if not stats:
        return "Jokey istatistigi: Veri yok"

    if stats.get("score") is None:
        return (
            f"Jokey istatistigi: {stats['races']} "
            "gecmis kosu (oran icin yetersiz)"
        )

    return (
        f"Jokey: {stats['races']} kosu | "
        f"{stats['wins']} birincilik | "
        f"Ilk 3: {stats['top3']} | "
        f"Kazanma: {format_percent(stats['win_rate'])} | "
        f"Ilk 3: {format_percent(stats['top3_rate'])}"
    )


def format_track_stats(horse):
    stats = horse.get("track_stats")

    if not stats:
        return "Pist/mesafe uyumu: Veri yok"

    return (
        f"Pist/mesafe: {stats['match_type']} | "
        f"{stats['races']} kosu | "
        f"1.lik: {stats['wins']} | "
        f"Ilk 3: {stats['top3']} | "
        f"Kazanma: {format_percent(stats['win_rate'])}"
    )


def format_ranked_horse(horse, rank, leader_score):
    gap = round(
        leader_score - horse["score"],
        1,
    )

    hp = (
        str(int(horse["hp"]))
        if horse["hp"] is not None
        else "Veri yok"
    )

    weight = (
        f"{horse['weight']:g}"
        if horse["weight"] is not None
        else "-"
    )

    return "\n".join([
        f"{rank}) No {horse['number']} {horse['name']}",
        f"Puan: {horse['score']:.1f} | Liderden fark: {gap:.1f}",
        f"Jokey: {horse['jockey']}",
        f"HP: {hp} | Kilo: {weight}",
        f"Son 6: {horse['form'] or '-'}",
        format_jockey_stats(horse),
        format_track_stats(horse),
        f"Veri durumu: {horse['confidence']}",
    ])


def format_unranked_horse(horse):
    hp = (
        str(int(horse["hp"]))
        if horse["hp"] is not None
        else "Veri yok"
    )

    missing = (
        ", ".join(horse["missing"])
        if horse["missing"]
        else "Bilinmiyor"
    )

    return (
        f"No {horse['number']} {horse['name']} | "
        f"Jokey: {horse['jockey']} | "
        f"HP: {hp} | Eksik veri: {missing}"
    )


def get_close_group(ranked):
    if not ranked:
        return []

    leader_score = ranked[0]["score"]

    return [
        horse
        for horse in ranked
        if leader_score - horse["score"] <= CLOSE_GAP
    ]


# =========================================================
# ALTILI GANYAN VE SIRALI IKILI
# =========================================================

def get_ranked_races(results):
    ranked_races = []

    for result in results:
        if result.get("status") != "ok":
            continue

        for race_index, horses in enumerate(
            result.get("races", []),
            start=1,
        ):
            ranked = sorted(
                [
                    horse
                    for horse in horses
                    if horse.get("eligible")
                    and horse.get("score") is not None
                ],
                key=lambda horse: horse["score"],
                reverse=True,
            )

            if len(ranked) >= 2:
                ranked_races.append({
                    "track": result["track"],
                    "race_number": race_index,
                    "horses": ranked,
                })

    return ranked_races


def choose_six_leg_window(results):
    best_window = None
    best_value = None

    for result in results:
        if result.get("status") != "ok":
            continue

        races = []

        for race_index, horses in enumerate(
            result.get("races", []),
            start=1,
        ):
            ranked = sorted(
                [
                    horse
                    for horse in horses
                    if horse.get("eligible")
                    and horse.get("score") is not None
                ],
                key=lambda horse: horse["score"],
                reverse=True,
            )

            races.append({
                "track": result["track"],
                "race_number": race_index,
                "horses": ranked,
            })

        if len(races) < 6:
            continue

        for start in range(0, len(races) - 5):
            window = races[start:start + 6]

            if any(len(race["horses"]) < 2 for race in window):
                continue

            value = 0.0

            for race in window:
                top = race["horses"][0]
                second = race["horses"][1]

                gap = top["score"] - second["score"]

                value += top["score"] * 0.7
                value += min(gap, 15.0) * 0.3
                value += min(len(race["horses"]), 8) * 0.2

            if best_value is None or value > best_value:
                best_value = value
                best_window = window

    return best_window


def initial_leg_selections(race):
    ranked = race["horses"]

    leader = ranked[0]["score"]
    second = ranked[1]["score"]

    gap = leader - second

    if len(ranked) == 2:
        count = 2

    elif gap >= 8.0:
        count = 1

    elif gap >= 4.0:
        count = 2

    else:
        count = 3

    return ranked[:count]


def build_altili_coupon(results):
    window = choose_six_leg_window(results)

    if not window:
        return None

    selections = [
        initial_leg_selections(race)
        for race in window
    ]

    def combination_count():
        total = 1

        for leg in selections:
            total *= len(leg)

        return total

    while combination_count() > ALTILI_MAX_COMBINATIONS:
        removable = []

        for index, leg in enumerate(selections):
            if len(leg) <= 1:
                continue

            ranked = window[index]["horses"]
            weakest_selected = leg[-1]

            penalty = (
                ranked[0]["score"]
                - weakest_selected["score"]
            )

            removable.append((penalty, index))

        if not removable:
            break

        _, leg_index = max(
            removable,
            key=lambda item: item[0],
        )

        selections[leg_index].pop()

    combinations = combination_count()

    per_combination = (
        ALTILI_BUDGET_TL / combinations
        if combinations
        else 0
    )

    return {
        "track": window[0]["track"],
        "first_race": window[0]["race_number"],
        "last_race": window[-1]["race_number"],
        "races": window,
        "selections": selections,
        "combinations": combinations,
        "budget": ALTILI_BUDGET_TL,
        "per_combination": per_combination,
    }


def choose_ordered_double(results):
    ranked_races = get_ranked_races(results)

    best = None
    best_value = None

    for race in ranked_races:
        horses = race["horses"]

        if len(horses) < 2:
            continue

        first = horses[0]
        second = horses[1]

        gap = first["score"] - second["score"]

        confidence_bonus = {
            "Tam veri": 5.0,
            "Iyi veri": 3.0,
            "Orta veri": 1.5,
            "Sinirli veri": 0.0,
        }.get(first.get("confidence"), 0.0)

        value = (
            first["score"] * 0.45
            + second["score"] * 0.35
            + min(gap, 15.0) * 0.7
            + confidence_bonus
        )

        if best_value is None or value > best_value:
            best_value = value

            best = {
                "track": race["track"],
                "race_number": race["race_number"],
                "first": first,
                "second": second,
                "alternative": (
                    horses[2]
                    if len(horses) >= 3
                    else None
                ),
                "gap": gap,
            }

    return best


def append_betting_examples(lines, results):
    lines.extend([
        "",
        "ORNEK ALTILI GANYAN KUPONU",
        "Toplam ornek butce: 100 TL",
        "Bu bolum yalnizca analiz amaclidir.",
    ])

    coupon = build_altili_coupon(results)

    if coupon:
        lines.append(
            f"Program: {coupon['track']} | "
            f"{coupon['first_race']}-{coupon['last_race']}. kosular"
        )

        for index, (race, selected) in enumerate(
            zip(coupon["races"], coupon["selections"]),
            start=1,
        ):
            horse_text = " - ".join(
                f"{horse['number']} {horse['name']}"
                for horse in selected
            )

            lines.append(
                f"{index}. Ayak / {race['race_number']}. Kosu: "
                f"{horse_text}"
            )

        lines.extend([
            f"Toplam kombinasyon: {coupon['combinations']}",
            (
                "100 TL butcenin kombinasyon basina teorik "
                f"dagilimi: {coupon['per_combination']:.2f} TL"
            ),
            (
                "Bu matematiksel ornek dagilimdir; "
                "resmi bahis fiyati iddiasi degildir."
            ),
        ])

    else:
        lines.append(
            "Altılı kuponu olusturulamadi: "
            "Ayni hipodromda en az alti ardisik uygun kosu yok."
        )

    lines.extend([
        "",
        "EN GUCLU SIRALI IKILI TAHMINI",
    ])

    ordered = choose_ordered_double(results)

    if ordered:
        first = ordered["first"]
        second = ordered["second"]

        lines.append(
            f"{ordered['track']} | {ordered['race_number']}. Kosu"
        )

        lines.append(
            f"1. {first['number']} {first['name']} "
            f"({first['score']:.1f} puan)"
        )

        lines.append(
            f"2. {second['number']} {second['name']} "
            f"({second['score']:.1f} puan)"
        )

        if ordered["alternative"]:
            alt = ordered["alternative"]

            lines.append(
                f"Alternatif: {alt['number']} {alt['name']} "
                f"({alt['score']:.1f} puan)"
            )

        else:
            lines.append(
                "Alternatif: Yeterli ucuncu at bulunamadi."
            )

        lines.append(
            f"Ilk iki at arasindaki puan farki: {ordered['gap']:.1f}"
        )

    else:
        lines.append(
            "Sıralı İkili tahmini üretilemedi."
        )

    lines.extend([
        "Sıralı İkili için tutar belirtilmez.",
        "Tahminler kesin sonuç veya kazanç garantisi değildir.",
        "Gerçek bahis işlemi yapılmaz.",
        "",
    ])


# =========================================================
# RAPOR OLUSTURMA
# =========================================================

def build_report(results, date_label):
    lines = [
        f"TJK AT YARISI ANALIZI v{VERSION}",
        f"Tarih: {date_label}",
        f"Veri kaynagi: {BASE_URL}",
        (
            "Tarihsel karsilastirma: Son 5 yilin ayni takvim "
            "gunu, ayni hipodrom ve ayni kosu numarasi."
        ),
        (
            "Kosul, pist, mesafe ve yas bilgileri kesin "
            "eslesmeden tarihsel puan uygulanmaz."
        ),
        "Disi ve erkek kazanan istatistikleri ayri tutulur.",
        "Puanlar kazanma olasiligi degildir.",
        "Gercek bahis islemi yapilmaz.",
        (
            "Temel puanlama: Form %35 | HP %20 | Jokey %15 | "
            "Pist/Mesafe %20 | Kilo %10."
        ),
        "Tarihsel veri varsa ek agirlik %15.",
        "Eksik istatistikler mevcut kriterlere orantili dagitilir.",
        "Form veya HP eksikse at puan siralamasina girmez.",
        f"Siralanan atlarda ilk {TOP_HORSES} gosterilir.",
        f"Lidere {CLOSE_GAP:.1f} puan yakin atlar yakin adaydir.",
        "--------------------------",
        "",
    ]

    program_tracks = 0
    no_program_tracks = 0
    missing_tracks = 0
    unreadable_tracks = 0
    error_tracks = 0

    total_races = 0
    total_horses = 0
    ranked_horses = 0
    unranked_horses = 0
    close_group_count = 0

    jockey_data_count = 0
    track_data_count = 0
    horse_profile_count = 0
    historical_match_count = 0

    for result in results:
        track = result["track"]
        status = result["status"]

        if status == "no_program":
            no_program_tracks += 1
            lines.extend([
                f"{track}: Bugun program bulunmuyor.",
                "",
            ])
            continue

        if status == "not_found":
            missing_tracks += 1
            lines.extend([
                f"{track}: Sayfa bulunamadi (HTTP 404).",
                "",
            ])
            continue

        if status == "unreadable":
            unreadable_tracks += 1
            lines.extend([
                f"{track}: Sayfa bulundu ancak veri okunamadi.",
                result.get("error", ""),
                "",
            ])
            continue

        if status == "error":
            error_tracks += 1
            lines.extend([
                f"{track}: Erisim hatasi - "
                f"{result.get('error', 'Bilinmeyen hata')}",
                "",
            ])
            continue

        if status != "ok":
            continue

        program_tracks += 1
        lines.extend([track.upper(), ""])

        conditions = result.get("conditions", [])
        history_rows = result.get("history_summary", [])

        for race_index, horses in enumerate(
            result["races"],
            start=1,
        ):
            total_races += 1
            total_horses += len(horses)

            condition = next(
                (
                    item
                    for item in conditions
                    if item.get("race_number") == race_index
                ),
                {},
            )

            distance = condition.get("distance")
            surface = condition.get("surface")

            ranked = [
                horse
                for horse in horses
                if horse["eligible"]
            ]

            unranked = [
                horse
                for horse in horses
                if not horse["eligible"]
            ]

            ranked_horses += len(ranked)
            unranked_horses += len(unranked)

            for horse in horses:
                if (
                    horse.get("jockey_stats")
                    and horse["jockey_stats"].get("score") is not None
                ):
                    jockey_data_count += 1

                if horse.get("track_stats"):
                    track_data_count += 1

                if horse.get("horse_history"):
                    horse_profile_count += 1

            race_title = (
                f"{race_index}. Kosu | {len(horses)} at"
            )

            if distance and surface:
                race_title += (
                    f" | {distance} m {surface.upper()}"
                )
            else:
                race_title += " | Pist/mesafe bilgisi yok"

            lines.append(race_title)

            race_history = next(
                (
                    item
                    for item in history_rows
                    if item.get("race_number") == race_index
                ),
                None,
            )

            if race_history:
                historical_match_count += (
                    race_history.get("matched_races", 0)
                )

                lines.append(
                    f"Son 5 yil eslesen kosu: "
                    f"{race_history.get('matched_races', 0)}/"
                    f"{race_history.get('checked', HISTORY_YEARS)}"
                )

                lines.append(
                    f"Disi kazanan: "
                    f"{race_history.get('female_wins', 0)} | "
                    f"Erkek kazanan: "
                    f"{race_history.get('male_wins', 0)}"
                )

                if race_history.get("unavailable"):
                    reasons = ", ".join(
                        f"{key}:{value}"
                        for key, value in sorted(
                            race_history["unavailable"].items()
                        )
                    )

                    lines.append(
                        "Tarihsel sorgu sonucu: " + reasons
                    )

                if race_history.get("matched_races", 0) == 0:
                    lines.append(
                        "Kesin tarihsel eslesme yok; "
                        "tarihsel puan uygulanmadi."
                    )

            lines.append(
                f"Puan siralamasina uygun: {len(ranked)} | "
                f"Eksik verili: {len(unranked)}"
            )

            close_group = get_close_group(ranked)
            close_group_count += len(close_group)

            if ranked:
                leader_score = ranked[0]["score"]

                if len(ranked) >= 2:
                    gap = round(
                        ranked[0]["score"] - ranked[1]["score"],
                        1,
                    )

                    lines.append(
                        f"1.-2. puan farki: {gap:.1f} | "
                        f"{gap_label(gap)}"
                    )

                for rank, horse in enumerate(
                    ranked[:TOP_HORSES],
                    start=1,
                ):
                    lines.append("")

                    lines.append(
                        format_ranked_horse(
                            horse,
                            rank,
                            leader_score,
                        )
                    )

                    if horse.get("sex_group") in ("disi", "erkek"):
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
                            "Tarihsel cinsiyet puani: "
                            f"{horse['history_score']:.1f}/100"
                        )

                if len(close_group) >= 2:
                    lines.extend([
                        "",
                        "YAKIN ADAY GRUBU",
                    ])

                    for horse in close_group:
                        difference = round(
                            leader_score - horse["score"],
                            1,
                        )

                        lines.append(
                            f"No {horse['number']} {horse['name']} "
                            f"({horse['score']:.1f} puan, "
                            f"liderden {difference:.1f} geride)"
                        )

            else:
                lines.append(
                    "Bu kosuda puan siralamasina uygun at bulunamadi."
                )

            if unranked:
                lines.extend([
                    "",
                    "EKSIK VERILI ATLAR - SIRALAMAYA ALINMADI",
                ])

                for horse in unranked:
                    lines.append(
                        format_unranked_horse(horse)
                    )

            lines.append("")

        lines.extend([
            "--------------------------",
            "",
        ])

    append_betting_examples(lines, results)

    if HISTORY_DIAGNOSTICS:
        lines.extend([
            "",
            "TARIHSEL ARSIV SORGU DENETIMI",
        ])

        for key, count in HISTORY_DIAGNOSTICS.most_common(10):
            lines.append(f"{key}: {count}")

    lines.extend([
        "",
        "OZET",
        f"Program bulunan hipodrom: {program_tracks}",
        f"Program olmadigi belirtilen: {no_program_tracks}",
        f"Sayfasi bulunamayan: {missing_tracks}",
        f"Verisi okunamayan: {unreadable_tracks}",
        f"Erisim hatasi: {error_tracks}",
        f"Analiz edilen kosu: {total_races}",
        f"Analiz edilen at: {total_horses}",
        f"Puan siralamasina giren at: {ranked_horses}",
        f"Eksik veri nedeniyle siralanmayan at: {unranked_horses}",
        f"Jokey istatistigi kullanilabilen at: {jockey_data_count}",
        f"Pist/mesafe istatistigi kullanilabilen at: {track_data_count}",
        f"At profili okunabilen kayit: {horse_profile_count}",
        f"Tarihsel eslesen kosu sayisi: {historical_match_count}",
        f"Yakın aday grubundaki at sayisi: {close_group_count}",
        "",
        "Jokey istatistigi son 30 okunabilen gecmis kosuya dayanir.",
        (
            "Tarihsel arsivde ayni tarih, hipodrom ve kosu numarasi "
            "kontrol edilir."
        ),
        (
            "Kosul, pist, mesafe ve yas kesin eslesmediginde "
            "tarihsel veri puanlamaya alinmaz."
        ),
        (
            "Dişi ve erkek kazanan istatistikleri birbirinden "
            "ayri hesaplanir."
        ),
        (
            "Pist/mesafe istatistiginde pist turu ayni ve "
            "mesafe farki en fazla 200 metre olmalidir."
        ),
        "Form veya HP verisi olmayan at puan siralamasina girmez.",
        "Puanlar kazanma olasiligi veya kazanc garantisi degildir.",
        "Ornek kupon gercek bahis onerisi degildir.",
        "Sistem gercek bahis islemi yapmaz.",
    ])

    return "\n".join(lines)


# =========================================================
# TELEGRAM
# =========================================================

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
        print(
            "Telegram bilgileri eksik. "
            "Rapor konsola yazildi."
        )
        return False

    url = (
        f"https://api.telegram.org/"
        f"bot{TELEGRAM_TOKEN}/sendMessage"
    )

    for chunk in split_message(message):
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": chunk,
            "disable_web_page_preview": True,
        }

        try:
            response = requests.post(
                url,
                json=payload,
                timeout=25,
            )

            response.raise_for_status()
            result = response.json()

            if not result.get("ok"):
                print("Telegram API hatasi:", result)
                return False

        except Exception as exc:
            print("Telegram gonderim hatasi:", exc)
            return False

        time.sleep(1)

    return True


# =========================================================
# DURUM DOSYASI
# =========================================================

def save_state(results, date_label):
    state = {
        "version": VERSION,
        "date": date_label,
        "updated_at": datetime.now(
            ZoneInfo("Europe/Istanbul")
        ).isoformat(),
        "tracks": [],
    }

    for result in results:
        track_data = {
            "track": result["track"],
            "status": result["status"],
            "races": [],
            "diagnostics": result.get("diagnostics", {}),
            "history_summary": result.get("history_summary", []),
        }

        for race_index, horses in enumerate(
            result.get("races", []),
            start=1,
        ):
            race_data = {
                "race": race_index,
                "horses": [],
            }

            ranked = [
                horse
                for horse in horses
                if horse["eligible"]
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
                    "score": horse["score"],
                    "eligible": horse["eligible"],
                    "close_group": (
                        horse["number"] in close_numbers
                    ),
                    "hp": horse["hp"],
                    "weight": horse["weight"],
                    "form": horse["form"],
                    "confidence": horse["confidence"],
                    "missing": horse["missing"],
                    "jockey_stats": horse.get("jockey_stats"),
                    "track_stats": horse.get("track_stats"),
                    "form_score": horse.get("form_score"),
                    "hp_score": horse.get("hp_score"),
                    "weight_score": horse.get("weight_score"),
                    "sex_group": horse.get("sex_group"),
                    "history_score": horse.get("history_score"),
                    "history_applied": horse.get("history_applied"),
                    "race_history_meta": horse.get("race_history_meta"),
                })

            track_data["races"].append(race_data)

        state["tracks"].append(track_data)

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


# =========================================================
# ANA PROGRAM
# =========================================================

def main():
    date_slug, date_label = get_race_date()

    print("TJK AT YARISI ANALIZI v" + VERSION)
    print("Tarih:", date_label)
    print("Hipodrom sayisi:", len(TRACKS))
    print("Veri kaynagi:", BASE_URL)
    print("Tarihsel kontrol: Son 5 yil")
    print("Gercek bahis islemi yapilmaz.")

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
                    "diagnostics": {},
                }

            results.append(result)

            diagnostics = result.get(
                "diagnostics",
                {},
            )

            print(
                track_name,
                "| Durum:",
                result["status"],
                "| Tablo:",
                diagnostics.get("table_count", 0),
                "| Satir:",
                diagnostics.get("row_count", 0),
                "| Kosu:",
                len(result.get("races", [])),
                "| At:",
                sum(
                    len(race)
                    for race in result.get("races", [])
                ),
            )

    order = list(TRACKS.keys())

    results.sort(
        key=lambda item: order.index(item["track"])
    )

    report = build_report(
        results,
        date_label,
    )

    print("\n" + report)

    print(
        "\nToplam profil istegi:",
        PROFILE_REQUEST_COUNT,
    )

    print(
        "Onbellekteki profil:",
        len(PROFILE_CACHE),
    )

    try:
        save_state(
            results,
            date_label,
        )

        print(
            "\nDurum dosyasi kaydedildi:",
            STATE_FILE,
        )

    except Exception as exc:
        print(
            "Durum kaydi hatasi:",
            exc,
        )

    sent = send_telegram(report)

    if sent:
        print("Telegram raporu gonderildi.")
    else:
        print("Telegram raporu gonderilemedi.")


if __name__ == "__main__":
    main()
