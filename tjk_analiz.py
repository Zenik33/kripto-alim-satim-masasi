# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZI v6.3
# HIPODROM BAZLI TARIHLI PROGRAM OKUMA
# SON 5 YIL GECMIS YARIS KARSILASTIRMASI
# AYNI KOSU NUMARASI + KOSUL + PIST + MESAFE
# DISI / ERKEK AYRI ANALIZ
# 100 TL ORNEK ALTILI | SIRALI IKILI
# GERCEK BAHIS OYNANMAZ
# ============================================================

import os
import re
import json
import time
import html
import urllib.request
import urllib.parse
from datetime import date, datetime
from html.parser import HTMLParser
from collections import defaultdict

VERSION = "6.3"

BASE_URL = "https://tjkbulten.com"
STATE_FILE = "tjk_state.json"

HISTORY_YEARS = 5
HISTORY_REQUEST_DELAY = 0.20
REQUEST_TIMEOUT = 25

BUDGET = 100.0
MAX_HORSE_COUNT = 5
MIN_HISTORY_MATCHES_FOR_CONFIDENCE = 3

TRACKS = {
    "Adana": "adana",
    "Ankara": "ankara",
    "Antalya": "antalya",
    "Bursa": "bursa",
    "İstanbul": "istanbul",
    "İzmir": "izmir",
    "Kocaeli": "kocaeli",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,"
        "application/json;q=0.9,*/*;q=0.8"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}

MONTHS = {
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


# ============================================================
# GENEL YARDIMCILAR
# ============================================================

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
        "İ": "i",
        "ş": "s",
        "ğ": "g",
        "ü": "u",
        "ö": "o",
        "ç": "c",
        "â": "a",
        "î": "i",
        "û": "u",
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def number(value, default=0.0):
    if value is None:
        return default

    value = clean_text(value)
    value = value.replace("%", "")
    value = value.replace("₺", "")
    value = value.replace("TL", "")
    value = value.replace("kg", "")
    value = value.replace(" ", "")

    if not value or value in ("-", "--"):
        return default

    if "," in value and "." in value:
        if value.rfind(",") > value.rfind("."):
            value = value.replace(".", "").replace(",", ".")
        else:
            value = value.replace(",", "")
    elif "," in value:
        value = value.replace(",", ".")

    match = re.search(r"-?\d+(?:\.\d+)?", value)

    if not match:
        return default

    try:
        return float(match.group())
    except ValueError:
        return default


def safe_int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def date_slug(day):
    return f"{day.day}-{MONTHS[day.month]}-{day.year}"


def log(message):
    print(message, flush=True)


# ============================================================
# HTTP
# ============================================================

def fetch_url(url):
    request = urllib.request.Request(
        url,
        headers=HEADERS
    )

    with urllib.request.urlopen(
        request,
        timeout=REQUEST_TIMEOUT
    ) as response:
        raw = response.read()

    for encoding in (
        "utf-8",
        "windows-1254",
        "iso-8859-9",
    ):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue

    return raw.decode("utf-8", errors="replace")


def get_page(url):
    try:
        page = fetch_url(url)

        if not page or len(page) < 500:
            log(f"Sayfa boş veya çok kısa: {url}")
            return ""

        return page

    except Exception as error:
        log(f"Sayfa alınamadı: {url} | {error}")
        return ""


# ============================================================
# HTML TABLO OKUYUCU
# ============================================================

class TableParser(HTMLParser):

    def __init__(self):
        super().__init__()

        self.tables = []
        self.current_table = None
        self.current_row = None
        self.current_cell = None
        self.current_anchors = None

        self.in_anchor = False
        self.anchor_text = []

        self.text_parts = []

        self.context_before_table = ""

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()

        if tag == "table":
            self.current_table = {
                "rows": [],
                "context": " ".join(self.text_parts[-250:]),
            }

        elif tag == "tr" and self.current_table is not None:
            self.current_row = []

        elif tag in ("td", "th") and self.current_row is not None:
            self.current_cell = []
            self.current_anchors = []

        elif tag == "a":
            self.in_anchor = True
            self.anchor_text = []

        elif tag == "br" and self.current_cell is not None:
            self.current_cell.append(" ")

    def handle_data(self, data):
        value = clean_text(data)

        if not value:
            return

        self.text_parts.append(value)

        if self.current_cell is not None:
            self.current_cell.append(value)

        if self.in_anchor:
            self.anchor_text.append(value)

    def handle_endtag(self, tag):
        tag = tag.lower()

        if tag == "a":
            self.in_anchor = False

            anchor = clean_text(
                " ".join(self.anchor_text)
            )

            if anchor and self.current_anchors is not None:
                self.current_anchors.append(anchor)

        elif tag in ("td", "th") and self.current_cell is not None:
            value = clean_text(
                " ".join(self.current_cell)
            )

            self.current_row.append({
                "text": value,
                "anchors": list(self.current_anchors or []),
            })

            self.current_cell = None
            self.current_anchors = None

        elif tag == "tr" and self.current_row is not None:
            if self.current_table is not None:
                if self.current_row:
                    self.current_table["rows"].append(
                        self.current_row
                    )

            self.current_row = None

        elif tag == "table" and self.current_table is not None:
            if self.current_table["rows"]:
                self.tables.append(self.current_table)

            self.current_table = None

    def result(self):
        return {
            "tables": self.tables,
            "text": "\n".join(self.text_parts),
        }


def parse_page(page):
    parser = TableParser()
    parser.feed(page)
    return parser.result()


# ============================================================
# KOŞU BİLGİLERİ
# ============================================================

def extract_condition(text):
    text = clean_text(text)

    patterns = [
        r"(Handikap\s*\d+\s*/?\s*H?\d*[^|.\n]*)",
        r"(Şartlı\s*\d+[^|.\n]*)",
        r"(Maiden[^|.\n]*)",
        r"(KV[- ]?\d+[^|.\n]*)",
        r"(Satış\s*\d+[^|.\n]*)",
        r"(Açık\s*\d+[^|.\n]*)",
        r"(Grup\s*\d+[^|.\n]*)",
        r"(ANAVARZA[^|.\n]*)",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.I)

        if match:
            return clean_text(match.group(1))

    # Genel koşul metni
    for line in text.splitlines():
        line = clean_text(line)

        if not line:
            continue

        normalized = normalize(line)

        if any(
            word in normalized
            for word in (
                "maiden",
                "handikap",
                "sartli",
                "kv ",
                "dhöw",
                "dhw",
                "satis",
                "grup",
                "acik",
            )
        ):
            if len(line) < 180:
                return line

    return ""


def classify_race_condition(condition):
    value = normalize(condition)

    if not value:
        return "bilinmiyor"

    categories = []

    if "maiden" in value:
        categories.append("maiden")

    if "handikap" in value:
        categories.append("handikap")

    if "sartli" in value:
        categories.append("sartli")

    if re.search(r"\bkv\b", value):
        categories.append("kv")

    if "grup" in value:
        categories.append("grup")

    if "acik" in value:
        categories.append("acik")

    if "satis" in value:
        categories.append("satis")

    if "dhw" in value or "dhow" in value:
        categories.append("dhow")

    if "disi" in value:
        categories.append("disi")

    if "arap" in value:
        categories.append("arap")

    if "ingiliz" in value:
        categories.append("ingiliz")

    # Handikap numarası ve şart numarası korunur.
    number_match = re.search(
        r"(handikap|sartli|kv|grup|satis)\s*(\d+)",
        value
    )

    if number_match:
        categories.append(
            number_match.group(1)
            + str(number_match.group(2))
        )

    if not categories:
        return value

    return "|".join(sorted(set(categories)))


def extract_distance(text):
    patterns = [
        r"(\d{3,4})\s*m\b",
        r"(\d{3,4})\s*metre",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.I)

        if match:
            return safe_int(match.group(1))

    return 0


def extract_surface(text):
    value = normalize(text)

    if "sentetik" in value:
        return "sentetik"

    if "kum" in value:
        return "kum"

    if "cim" in value:
        return "cim"

    return "bilinmiyor"


def extract_race_number(text, fallback=0):
    matches = re.findall(
        r"(\d+)\s*\.?\s*kosu",
        normalize(text),
        re.I
    )

    if matches:
        return safe_int(matches[-1], fallback)

    return fallback


def extract_race_context(page_text, table_context, fallback_number):
    context = clean_text(
        table_context + " " + page_text
    )

    race_number = extract_race_number(
        table_context,
        fallback_number
    )

    condition = extract_condition(table_context)

    if not condition:
        condition = extract_condition(page_text)

    distance = extract_distance(table_context)

    if not distance:
        distance = extract_distance(page_text)

    surface = extract_surface(table_context)

    if surface == "bilinmiyor":
        surface = extract_surface(page_text)

    return {
        "race_number": race_number,
        "condition": condition,
        "condition_key": classify_race_condition(condition),
        "distance": distance,
        "surface": surface,
    }


# ============================================================
# CİNSİYET TESPİTİ
# ============================================================

def determine_gender(row, condition="", horse_name=""):
    text = normalize(
        " ".join(str(x) for x in row)
        + " "
        + condition
        + " "
        + horse_name
    )

    if re.search(
        r"\bdisi\b|\bkisrak\b|\b\d+y[a-z]*d\b",
        text
    ):
        return "Dişi"

    if re.search(
        r"\berkek\b|\baygir\b|\b\d+y[a-z]*e\b",
        text
    ):
        return "Erkek"

    # TJK yaş/cinsiyet kodları:
    # 3yad, 3ykd, 4ykk gibi kodlarda son harf cinsiyet değildir.
    # Arap/İngiliz ayrımı ve yaş kodu tek başına cinsiyet sayılmaz.
    if re.search(r"\b\d+y[a-z]*d\b", text):
        return "Dişi"

    if re.search(r"\b\d+y[a-z]*e\b", text):
        return "Erkek"

    return "Belirsiz"


# ============================================================
# TABLO SÜTUNLARI
# ============================================================

def header_index(header, keywords):
    normalized_header = [
        normalize(cell.get("text", ""))
        for cell in header
    ]

    for index, value in enumerate(normalized_header):
        for keyword in keywords:
            if keyword in value:
                return index

    return -1


def get_cell(row, index):
    if 0 <= index < len(row):
        return clean_text(row[index].get("text", ""))

    return ""


def get_anchor(row, index):
    if 0 <= index < len(row):
        anchors = row[index].get("anchors", [])

        if anchors:
            return clean_text(anchors[0])

    return ""


def parse_horse_row(row, header, condition):
    if not row or not header:
        return None

    name_index = header_index(
        header,
        ["at ismi", "at adi", "at"]
    )

    number_index = header_index(
        header,
        ["no"]
    )

    weight_index = header_index(
        header,
        ["kilo", "siklet"]
    )

    hp_index = header_index(
        header,
        ["hnd", "handikap"]
    )

    jockey_index = header_index(
        header,
        ["jokey"]
    )

    age_index = header_index(
        header,
        ["yas"]
    )

    form_index = header_index(
        header,
        ["son 6", "son6", "form"]
    )

    if name_index < 0:
        return None

    # At ismi hücresindeki ilk bağlantı atın kendisidir.
    # Pedigri bağlantıları at adı olarak kullanılmaz.
    name = get_anchor(row, name_index)

    if not name:
        name = get_cell(row, name_index)

    name = clean_text(name)

    # Bazı tablolarda at numarası ayrı sütundadır.
    horse_number = safe_int(
        get_cell(row, number_index),
        0
    )

    if not name or len(name) < 2:
        return None

    # Başlık satırlarını ve açıklama satırlarını atla.
    normalized_name = normalize(name)

    if normalized_name in (
        "at ismi",
        "at adi",
        "isim",
        "no",
    ):
        return None

    weight = number(
        get_cell(row, weight_index),
        0
    )

    hp = number(
        get_cell(row, hp_index),
        0
    )

    jockey = get_anchor(row, jockey_index)

    if not jockey:
        jockey = get_cell(row, jockey_index)

    age = get_cell(row, age_index)
    form = get_cell(row, form_index)

    gender = determine_gender(
        [cell.get("text", "") for cell in row],
        condition,
        name
    )

    return {
        "number": horse_number,
        "name": name,
        "weight": weight,
        "hp": hp,
        "jockey": jockey,
        "age": age,
        "form": form,
        "gender": gender,
        "raw": [
            cell.get("text", "")
            for cell in row
        ],
    }


# ============================================================
# PROGRAM TABLOLARINI BULMA
# ============================================================

def is_program_table(table):
    rows = table.get("rows", [])

    if not rows:
        return False

    for row in rows[:3]:
        text = normalize(
            " ".join(
                cell.get("text", "")
                for cell in row
            )
        )

        if (
            "at ismi" in text
            and (
                "jokey" in text
                or "kilo" in text
                or "hnd" in text
            )
        ):
            return True

    return False


def parse_program_page(page, track_name, track_slug):
    parsed = parse_page(page)

    tables = parsed["tables"]
    full_text = parsed["text"]

    program_tables = [
        table
        for table in tables
        if is_program_table(table)
    ]

    races = []

    for index, table in enumerate(program_tables, start=1):
        rows = table["rows"]

        if len(rows) < 2:
            continue

        header = rows[0]

        context = table.get("context", "")

        race_info = extract_race_context(
            full_text,
            context,
            index
        )

        # Başlık bilgileri bulunamazsa bütün sayfadan
        # rastgele koşu şartı veya mesafe alınmaz.
        condition = race_info["condition"]
        distance = race_info["distance"]
        surface = race_info["surface"]

        if not condition or not distance or surface == "bilinmiyor":
            # Sayfa metninde koşu başlığı varsa son bir
            # sınırlı kontrol yapılır.
            context_lines = context.split()

            if not condition:
                condition = extract_condition(
                    " ".join(context_lines[-100:])
                )

            if not distance:
                distance = extract_distance(context)

            if surface == "bilinmiyor":
                surface = extract_surface(context)

        horses = []

        for row in rows[1:]:
            horse = parse_horse_row(
                row,
                header,
                condition
            )

            if horse:
                horses.append(horse)

        if not horses:
            continue

        # Gerçek koşu numarası bulunamazsa tablo sırası kullanılır.
        # At bilgisi bulunan tablo sırası, kaynak sırasıdır.
        race_number = race_info["race_number"]

        if race_number <= 0:
            race_number = index

        races.append({
            "track": track_name,
            "track_slug": track_slug,
            "race_number": race_number,
            "condition": condition or "Okunamadı",
            "condition_key": classify_race_condition(condition),
            "distance": distance,
            "surface": surface,
            "horses": horses,
            "data_valid": bool(
                condition
                and distance > 0
                and surface != "bilinmiyor"
            ),
        })

    return races


# ============================================================
# GÜNLÜK PROGRAM
# ============================================================

def get_today_program(day):
    races = []
    successful_pages = 0

    slug = date_slug(day)

    for track_name, track_slug in TRACKS.items():
        url = (
            f"{BASE_URL}/"
            f"{track_slug}/"
            f"{slug}"
        )

        log(f"Program kontrol ediliyor: {track_name}")

        page = get_page(url)

        if not page:
            continue

        successful_pages += 1

        track_races = parse_program_page(
            page,
            track_name,
            track_slug
        )

        if track_races:
            log(
                f"{track_name}: "
                f"{len(track_races)} koşu, "
                f"{sum(len(r['horses']) for r in track_races)} at"
            )

        races.extend(track_races)

    # Aynı hipodrom ve koşu numarası tekrarını engelle.
    unique = {}

    for race in races:
        key = (
            race["track_slug"],
            race["race_number"]
        )

        if key not in unique:
            unique[key] = race

    result = list(unique.values())

    result.sort(
        key=lambda item: (
            item["track"],
            item["race_number"]
        )
    )

    log(
        f"Program sayfası alınan hipodrom: {successful_pages}"
    )

    return result


# ============================================================
# GEÇMİŞ SONUÇ SAYFASI
# ============================================================

def historical_result_url(day, track_slug, race_number):
    return (
        f"{BASE_URL}/sonuclar/"
        f"{date_slug(day)}/"
        f"{track_slug}/"
        f"{race_number}-kosu"
    )


def extract_historical_condition(page):
    parsed = parse_page(page)

    return extract_condition(
        parsed["text"]
    )


def parse_result_rows(page):
    parsed = parse_page(page)

    results = []

    for table in parsed["tables"]:
        rows = table.get("rows", [])

        if len(rows) < 2:
            continue

        header = rows[0]

        header_text = normalize(
            " ".join(
                cell.get("text", "")
                for cell in header
            )
        )

        if not any(
            item in header_text
            for item in (
                "at ismi",
                "at adi",
                "jokey",
                "derece",
                "sonuc",
                "sira",
            )
        ):
            continue

        position_index = header_index(
            header,
            ["sira", "sonuc", "derece", "no"]
        )

        name_index = header_index(
            header,
            ["at ismi", "at adi", "at"]
        )

        if name_index < 0:
            continue

        for row in rows[1:]:
            name = get_anchor(row, name_index)

            if not name:
                name = get_cell(row, name_index)

            if not name:
                continue

            position = safe_int(
                get_cell(row, position_index),
                0
            )

            if position <= 0:
                # Sonuç tablolarında sıralama sütunu yoksa
                # bu satırdan derece tahmin edilmez.
                continue

            results.append({
                "position": position,
                "name": name,
                "row": [
                    cell.get("text", "")
                    for cell in row
                ],
                "text": " ".join(
                    cell.get("text", "")
                    for cell in row
                ),
            })

    return results


# ============================================================
# KOŞU EŞLEŞTİRMESİ
# ============================================================

def historical_race_matches(
    current_race,
    historical_condition,
    historical_surface,
    historical_distance
):
    current_condition = current_race["condition_key"]

    old_condition = classify_race_condition(
        historical_condition
    )

    if current_condition == "bilinmiyor":
        return False

    if old_condition == "bilinmiyor":
        return False

    if current_condition != old_condition:
        return False

    if current_race["surface"] != historical_surface:
        return False

    if current_race["distance"] != historical_distance:
        return False

    return True


def collect_history(current_race, race_day):
    history = []

    matched_races = 0
    result_rows = 0
    checked_years = 0

    for year_offset in range(1, HISTORY_YEARS + 1):
        try:
            old_day = race_day.replace(
                year=race_day.year - year_offset
            )

        except ValueError:
            old_day = race_day.replace(
                year=race_day.year - year_offset,
                day=28
            )

        url = historical_result_url(
            old_day,
            current_race["track_slug"],
            current_race["race_number"]
        )

        page = get_page(url)

        if not page:
            continue

        checked_years += 1

        parsed = parse_page(page)
        old_text = parsed["text"]

        condition = extract_historical_condition(page)
        distance = extract_distance(old_text)
        surface = extract_surface(old_text)

        if not historical_race_matches(
            current_race,
            condition,
            surface,
            distance
        ):
            continue

        rows = parse_result_rows(page)

        if not rows:
            continue

        matched_races += 1
        result_rows += len(rows)

        for result in rows:
            gender = determine_gender(
                result["row"],
                condition,
                result["name"]
            )

            history.append({
                "year": old_day.year,
                "position": result["position"],
                "gender": gender,
                "name": result["name"],
                "text": normalize(result["text"]),
                "condition": condition,
                "distance": distance,
                "surface": surface,
            })

        time.sleep(HISTORY_REQUEST_DELAY)

    return {
        "rows": history,
        "matched_races": matched_races,
        "result_rows": result_rows,
        "checked_years": checked_years,
    }


# ============================================================
# PUANLAMA
# ============================================================

def form_score(horse):
    hp = horse["hp"]
    weight = horse["weight"]

    score = 45.0

    if hp > 0:
        score += min(hp * 0.30, 25)

    if weight > 0:
        score += max(0, 62 - weight) * 0.45

    # Son yarış formu mevcutsa ek bilgi olarak kullan.
    form = normalize(horse.get("form", ""))

    digits = [
        int(x)
        for x in re.findall(r"\d", form)
        if x.isdigit()
    ]

    if digits:
        valid_positions = [
            x for x in digits
            if 1 <= x <= 9
        ]

        if valid_positions:
            average = sum(valid_positions) / len(valid_positions)

            if average <= 3:
                score += 8
            elif average <= 5:
                score += 4
            elif average >= 8:
                score -= 4

    return min(90, max(20, score))


def history_score(horse, history):
    if not history:
        return None

    gender = horse["gender"]

    if gender == "Belirsiz":
        return None

    same_gender = [
        item for item in history
        if item["gender"] == gender
    ]

    if not same_gender:
        return None

    positions = [
        item["position"]
        for item in same_gender
        if item["position"] > 0
    ]

    if not positions:
        return None

    average_position = sum(positions) / len(positions)

    score = 100 - ((average_position - 1) * 11)

    return max(20, min(95, score))


def confidence_level(history_count, gender, has_history_score):
    if gender == "Belirsiz":
        return "Çok düşük"

    if not has_history_score:
        return "Düşük"

    if history_count >= 8:
        return "Yüksek"

    if history_count >= MIN_HISTORY_MATCHES_FOR_CONFIDENCE:
        return "Orta"

    return "Düşük"


def analyze_horse(horse, history):
    base = form_score(horse)

    past_score = history_score(
        horse,
        history
    )

    if past_score is None:
        final_score = base
        history_count = 0

    else:
        final_score = (
            base * 0.60
            + past_score * 0.40
        )

        history_count = sum(
            1
            for item in history
            if item["gender"] == horse["gender"]
        )

    return {
        **horse,
        "base_score": round(base, 1),
        "history_score": (
            round(past_score, 1)
            if past_score is not None
            else None
        ),
        "score": round(final_score, 1),
        "history_count": history_count,
        "confidence": confidence_level(
            history_count,
            horse["gender"],
            past_score is not None
        ),
    }


# ============================================================
# SIRALI İKİLİ
# ============================================================

def ordered_pair(horses):
    ranked = sorted(
        horses,
        key=lambda item: item["score"],
        reverse=True
    )

    if len(ranked) < 2:
        return None

    return {
        "first": ranked[0],
        "second": ranked[1],
        "alternative": (
            ranked[2]
            if len(ranked) > 2
            else None
        ),
    }


# ============================================================
# ALTILI
# ============================================================

def choose_six_horses(races):
    if len(races) < 6:
        return None

    # Her hipodrom için ayrı altılı oluştur.
    tracks = defaultdict(list)

    for race in races:
        tracks[race["track"]].append(race)

    selected_track = None

    for track_name, track_races in tracks.items():
        valid_races = [
            race for race in track_races
            if race["data_valid"]
        ]

        if len(valid_races) >= 6:
            selected_track = (
                track_name,
                sorted(
                    valid_races,
                    key=lambda item: item["race_number"]
                )
            )
            break

    if not selected_track:
        return None

    track_name, track_races = selected_track

    # Altılı başlangıcı:
    # İlk altı koşu. Koşu numaraları 1-6 değilse
    # yine program sırasına göre ilk altı koşu seçilir.
    selected = track_races[:6]

    ticket = []

    for race in selected:
        ranked = sorted(
            race["horses"],
            key=lambda item: item["score"],
            reverse=True
        )

        if not ranked:
            return None

        picks = ranked[:2]

        if len(ranked) >= 3:
            if ranked[0]["score"] - ranked[2]["score"] <= 12:
                picks.append(ranked[2])

        ticket.append({
            "race": race,
            "horses": picks,
        })

    return {
        "track": track_name,
        "legs": ticket,
    }


def ticket_combinations(ticket):
    combinations = 1

    for leg in ticket["legs"]:
        combinations *= len(leg["horses"])

    return combinations


def ticket_budget(ticket):
    combinations = ticket_combinations(ticket)

    if combinations <= 0:
        return None

    unit = BUDGET / combinations

    return {
        "combinations": combinations,
        "unit": unit,
        "budget": BUDGET,
    }


# ============================================================
# RAPOR SATIRLARI
# ============================================================

def horse_line(index, horse):
    if horse["history_score"] is not None:
        history_text = (
            f"Geçmiş puanı: {horse['history_score']:.1f}"
        )
    else:
        history_text = "Geçmiş puanı: Hesaplanmadı"

    return (
        f"{index}. {horse['number']} - {horse['name']}\n"
        f"Puan: {horse['score']:.1f}/100\n"
        f"Cinsiyet: {horse['gender']} | "
        f"Kilo: {horse['weight']:.1f} | "
        f"HP: {horse['hp']:.1f}\n"
        f"Jokey: {horse['jockey'] or 'Bilinmiyor'}\n"
        f"{history_text}\n"
        f"Geçmiş eşleşme: {horse['history_count']}\n"
        f"Güven seviyesi: {horse['confidence']}"
    )


# ============================================================
# RAPOR
# ============================================================

def build_report(races, history_stats, race_day):
    lines = [
        f"TJK AT YARIŞI ANALİZİ v{VERSION}",
        f"Tarih: {race_day.strftime('%d.%m.%Y')}",
        "",
        f"Analiz edilen koşu: {len(races)}",
        f"Analiz edilen at: {sum(len(r['horses']) for r in races)}",
        f"Geçmiş eşleşen koşu: {history_stats['matched_races']}",
        f"Geçmiş sonuç satırı: {history_stats['result_rows']}",
        "",
        "Puanlar kazanma olasılığı değildir.",
        "Geçmiş performans gelecek sonucu garanti etmez.",
        "Gerçek bahis işlemi yapılmaz.",
        "Dişi ve erkek at istatistikleri ayrı değerlendirilir.",
        "Geçmiş veri yalnızca aynı koşul eşleştiğinde kullanılır.",
        "Koşu numarası, hipodrom, pist ve mesafe eşleşmesi aranır.",
        "Geçmiş veri bulunamazsa geçmiş puanı hesaplanmaz.",
        "-" * 40,
    ]

    grouped = defaultdict(list)

    for race in races:
        grouped[race["track"]].append(race)

    for track_name, track_races in grouped.items():
        lines.extend([
            "",
            "=" * 40,
            f"HİPODROM: {track_name.upper()}",
            "=" * 40,
        ])

        for race in sorted(
            track_races,
            key=lambda item: item["race_number"]
        ):
            lines.extend([
                "",
                f"🏇 {race['track']} - {race['race_number']}. KOŞU",
                f"Şart: {race['condition']}",
                f"Pist: {race['surface']} | Mesafe: {race['distance']} m",
            ])

            if not race["data_valid"]:
                lines.append(
                    "UYARI: Koşu şartı, pist veya mesafe eksik. "
                    "Bu koşuda tahmin güvenilir kabul edilmez."
                )

            ranked = sorted(
                race["horses"],
                key=lambda item: item["score"],
                reverse=True
            )

            lines.append("")

            for index, horse in enumerate(
                ranked[:MAX_HORSE_COUNT],
                start=1
            ):
                lines.append(
                    horse_line(index, horse)
                )
                lines.append("")

            pair = ordered_pair(ranked)

            if pair:
                lines.extend([
                    "🎯 SIRALI İKİLİ TAHMİNİ",
                    f"1. {pair['first']['number']} {pair['first']['name']}",
                    f"2. {pair['second']['number']} {pair['second']['name']}",
                ])

                if pair["alternative"]:
                    lines.append(
                        "Alternatif: "
                        f"{pair['alternative']['number']} "
                        f"{pair['alternative']['name']}"
                    )

    ticket = choose_six_horses(races)

    if ticket:
        budget = ticket_budget(ticket)

        lines.extend([
            "",
            "=" * 40,
            f"🎟️ 100 TL ÖRNEK ALTILI GANYAN - {ticket['track']}",
            "",
        ])

        for index, leg in enumerate(
            ticket["legs"],
            start=1
        ):
            names = [
                f"{horse['number']} {horse['name']}"
                for horse in leg["horses"]
            ]

            lines.append(
                f"{index}. Ayak: " + " - ".join(names)
            )

        lines.extend([
            "",
            f"Kombinasyon: {budget['combinations']}",
            f"Kolon başı: {budget['unit']:.4f} TL",
            f"Toplam bütçe: {budget['budget']:.2f} TL",
        ])

    else:
        lines.extend([
            "",
            "100 TL örnek altılı oluşturulamadı.",
            "Aynı hipodromda en az 6 geçerli koşu bulunamadı.",
        ])

    lines.extend([
        "",
        "NOT: Bu kupon örnek analizdir; gerçek bahis oynanmaz.",
    ])

    return "\n".join(lines)


# ============================================================
# TELEGRAM
# ============================================================

def telegram_send(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        print("Telegram ayarları bulunamadı.")
        return

    url = (
        f"https://api.telegram.org/"
        f"bot{token}/sendMessage"
    )

    chunks = []

    while len(message) > 3900:
        split_at = message.rfind("\n", 0, 3900)

        if split_at < 1000:
            split_at = 3900

        chunks.append(message[:split_at])
        message = message[split_at:].lstrip()

    if message:
        chunks.append(message)

    for chunk in chunks:
        payload = urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": chunk,
            "disable_web_page_preview": "true",
        }).encode("utf-8")

        request = urllib.request.Request(
            url,
            data=payload,
            headers=HEADERS
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=20
            ) as response:
                response.read()

        except Exception as error:
            print("Telegram gönderim hatası:", error)


# ============================================================
# DURUM KAYDI
# ============================================================

def save_state(state):
    temporary = STATE_FILE + ".tmp"

    with open(
        temporary,
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temporary, STATE_FILE)


# ============================================================
# ANA İŞLEM
# ============================================================

def run():
    race_day = date.today()

    print(f"TJK v{VERSION} başlatıldı.")
    print("Hipodrom bazlı program sayfaları kontrol ediliyor...")

    races = get_today_program(race_day)

    if not races:
        message = (
            f"TJK AT YARIŞI ANALİZİ v{VERSION}\n"
            f"Tarih: {race_day.strftime('%d.%m.%Y')}\n\n"
            "Program verisi okunamadı.\n"
            "At veya koşu bilgisi uydurulmadı.\n"
            "Hipodrom tarihli sayfaları kontrol edilmeli.\n"
            "Adres biçimi: /hipodrom/gun-ay-yil"
        )

        print(message)
        telegram_send(message)

        save_state({
            "version": VERSION,
            "date": race_day.isoformat(),
            "status": "program_not_found",
            "race_count": 0,
            "horse_count": 0,
        })

        return

    # Eksik koşu bilgilerini raporda göster,
    # fakat geçmiş eşleşme hesabına sokma.
    valid_races = [
        race for race in races
        if race["data_valid"]
    ]

    if not valid_races:
        message = (
            f"TJK AT YARIŞI ANALİZİ v{VERSION}\n"
            f"Tarih: {race_day.strftime('%d.%m.%Y')}\n\n"
            "Hipodrom sayfaları bulundu ancak "
            "koşu şartı/pist/mesafe bilgileri doğrulanamadı.\n"
            "Tahmin üretilmedi."
        )

        print(message)
        telegram_send(message)
        return

    history_stats = {
        "matched_races": 0,
        "result_rows": 0,
        "checked_years": 0,
    }

    print("Son 5 yılın geçmiş yarışları kontrol ediliyor...")

    for race in races:
        if not race["data_valid"]:
            for horse in race["horses"]:
                horse.update({
                    "base_score": round(form_score(horse), 1),
                    "history_score": None,
                    "score": round(form_score(horse), 1),
                    "history_count": 0,
                    "confidence": "Düşük",
                })

            continue

        history_result = collect_history(
            race,
            race_day
        )

        history_stats["matched_races"] += (
            history_result["matched_races"]
        )

        history_stats["result_rows"] += (
            history_result["result_rows"]
        )

        history_stats["checked_years"] += (
            history_result["checked_years"]
        )

        analyzed = []

        for horse in race["horses"]:
            analyzed.append(
                analyze_horse(
                    horse,
                    history_result["rows"]
                )
            )

        race["horses"] = analyzed

    report = build_report(
        races,
        history_stats,
        race_day
    )

    print("\n" + report)

    telegram_send(report)

    state = {
        "version": VERSION,
        "date": race_day.isoformat(),
        "generated": datetime.now().isoformat(),
        "race_count": len(races),
        "valid_race_count": len(valid_races),
        "horse_count": sum(
            len(race["horses"])
            for race in races
        ),
        "history_matched_races": history_stats["matched_races"],
        "history_result_rows": history_stats["result_rows"],
        "history_checked_years": history_stats["checked_years"],
        "status": "success",
    }

    save_state(state)


# ============================================================
# BAŞLANGIÇ
# ============================================================

if __name__ == "__main__":
    try:
        run()

    except Exception as error:
        message = (
            f"TJK AT YARIŞI ANALİZİ v{VERSION}\n"
            f"KRİTİK HATA: {type(error).__name__}: {error}\n"
            "Gerçek bahis oynanmaz."
        )

        print(message)
        telegram_send(message)
        raise
