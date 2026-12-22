# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARIŞI ANALİZİ v6.3
# SON 5 YIL GEÇMİŞ YARIŞ KARŞILAŞTIRMASI
# CİNSİYET AYRI ANALİZ | TÜM KOŞU ŞARTLARI
# 100 TL ÖRNEK ALTILI | SIRALI İKİLİ
# GERÇEK BAHİS OYNANMAZ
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

VERSION = "6.3"

BASE_URL = "https://tjkbulten.com"
STATE_FILE = "tjk_state.json"

HISTORY_YEARS = 5
HISTORY_REQUEST_DELAY = 0.15
REQUEST_TIMEOUT = 30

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
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/json",
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}

MONTHS = {
    1: "ocak", 2: "subat", 3: "mart", 4: "nisan",
    5: "mayis", 6: "haziran", 7: "temmuz", 8: "agustos",
    9: "eylul", 10: "ekim", 11: "kasim", 12: "aralik",
}


# ------------------------------------------------------------
# GENEL YARDIMCILAR
# ------------------------------------------------------------

def clean_text(value):
    value = html.unescape(str(value or ""))
    value = value.replace("\xa0", " ")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize(value):
    value = clean_text(value).lower()

    replacements = {
        "ı": "i", "İ": "i", "ş": "s", "ğ": "g",
        "ü": "u", "ö": "o", "ç": "c",
        "â": "a", "î": "i", "û": "u",
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def number(value, default=0.0):
    if value is None:
        return default

    value = clean_text(value)
    value = value.replace("%", "").replace("₺", "")
    value = value.replace("TL", "").replace(" ", "")

    if not value:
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


def fetch_url(url):
    request = urllib.request.Request(url, headers=HEADERS)

    with urllib.request.urlopen(
        request,
        timeout=REQUEST_TIMEOUT
    ) as response:
        raw = response.read()

    for encoding in ("utf-8", "windows-1254", "iso-8859-9"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue

    return raw.decode("utf-8", errors="replace")


def get_page(url):
    try:
        page = fetch_url(url)

        if not page or len(page) < 300:
            print(f"Sayfa boş veya eksik: {url}")
            return ""

        return page

    except Exception as error:
        print(f"Sayfa alınamadı: {url} | {error}")
        return ""


# ------------------------------------------------------------
# HTML TABLO OKUYUCU
# ------------------------------------------------------------

class TableParser(HTMLParser):

    def __init__(self):
        super().__init__()
        self.tables = []
        self.current_table = None
        self.current_row = None
        self.current_cell = None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()

        if tag == "table":
            self.current_table = []

        elif tag == "tr" and self.current_table is not None:
            self.current_row = []

        elif tag in ("td", "th") and self.current_row is not None:
            self.current_cell = []

        elif tag == "br" and self.current_cell is not None:
            self.current_cell.append(" ")

    def handle_data(self, data):
        if self.current_cell is not None:
            self.current_cell.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()

        if tag in ("td", "th") and self.current_cell is not None:
            self.current_row.append(
                clean_text(" ".join(self.current_cell))
            )
            self.current_cell = None

        elif tag == "tr" and self.current_row is not None:
            if any(self.current_row):
                self.current_table.append(self.current_row)
            self.current_row = None

        elif tag == "table" and self.current_table is not None:
            if self.current_table:
                self.tables.append(self.current_table)
            self.current_table = None


def parse_tables(page):
    parser = TableParser()
    parser.feed(page)
    return parser.tables


# ------------------------------------------------------------
# SAYFA METNİ
# ------------------------------------------------------------

class TextParser(HTMLParser):

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        value = clean_text(data)

        if value:
            self.parts.append(value)


def page_parts(page):
    parser = TextParser()
    parser.feed(page)
    return parser.parts


def page_text(page):
    return "\n".join(page_parts(page))


# ------------------------------------------------------------
# KOŞU BİLGİLERİ
# ------------------------------------------------------------

def extract_condition(text):
    text = clean_text(text)

    patterns = [
        r"(Handikap\s*\d+\s*/?[^|.\n]*)",
        r"(Şartlı\s*\d+\s*/?[^|.\n]*)",
        r"(Maiden\s*/?[^|.\n]*)",
        r"(KV[- ]?\d+\s*/?[^|.\n]*)",
        r"(Satış\s*\d+\s*/?[^|.\n]*)",
        r"(Açık\s*\d+\s*/?[^|.\n]*)",
        r"(Grup\s*\d+\s*/?[^|.\n]*)",
        r"(G\s*\d+\s*/?[^|.\n]*)",
        r"(Listed\s*/?[^|.\n]*)",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.I)

        if match:
            return clean_text(match.group(1))

    return ""


def classify_race_condition(condition):
    value = normalize(condition)

    if not value:
        return "bilinmiyor"

    found = []

    # Koşu sınıfı
    if "maiden" in value:
        found.append("maiden")

    if "handikap" in value:
        found.append("handikap")

    if "sartli" in value:
        found.append("sartli")

    if re.search(r"\bkv\b", value):
        found.append("kv")

    if re.search(r"\bg\s*\d+\b", value) or "grup" in value:
        found.append("grup")

    if "acik" in value:
        found.append("acik")

    if "satis" in value:
        found.append("satis")

    if "listed" in value:
        found.append("listed")

    # Ek koşu şartları
    if "dhow" in value or "dhow" in value:
        found.append("dhow")

    if "disi" in value:
        found.append("disi")

    if "ingiliz" in value:
        found.append("ingiliz")

    if "arap" in value:
        found.append("arap")

    if not found:
        return value

    return " ".join(sorted(set(found)))


def extract_distance(text):
    match = re.search(
        r"(\d{3,4})\s*m(?:etre)?\b",
        clean_text(text),
        re.I
    )

    return safe_int(match.group(1)) if match else 0


def extract_surface(text):
    value = normalize(text)

    if "sentetik" in value:
        return "sentetik"

    if "cim" in value:
        return "cim"

    if "kum" in value:
        return "kum"

    return "bilinmiyor"


def extract_race_metadata(parts, race_number):
    """
    TJKBülten sayfasındaki koşu başlığı, şart, saat,
    mesafe ve pist metinlerini bulur.
    """

    condition = ""
    distance = 0
    surface = "bilinmiyor"

    race_index = -1

    for index, part in enumerate(parts):
        value = normalize(part)

        if value == str(race_number):
            race_index = index
            break

        if value.startswith(f"{race_number} kosu"):
            race_index = index
            break

    if race_index < 0:
        return condition, distance, surface

    end_index = min(len(parts), race_index + 18)
    section = " ".join(parts[race_index:end_index])

    condition = extract_condition(section)
    distance = extract_distance(section)
    surface = extract_surface(section)

    return condition, distance, surface


# ------------------------------------------------------------
# SÜTUN BULMA
# ------------------------------------------------------------

def find_column(header, words):
    normalized_header = [normalize(x) for x in header]

    for index, value in enumerate(normalized_header):
        if any(word in value for word in words):
            return index

    return -1


def cell_value(row, index, default=""):
    if 0 <= index < len(row):
        return clean_text(row[index])

    return default


# ------------------------------------------------------------
# CİNSİYET TESPİTİ
# ------------------------------------------------------------

def determine_gender(row, condition="", horse_name=""):
    text = normalize(
        " ".join(str(x) for x in row)
        + " "
        + condition
        + " "
        + horse_name
    )

    # TJK yaş kodları:
    # y k d = yaşlı kısrak/dişi
    # y k a = yaşlı erkek
    if re.search(r"\b\d+y[a-z]*d\b", text):
        return "Dişi"

    if re.search(r"\b\d+y[a-z]*k\b", text):
        return "Dişi"

    if re.search(r"\b\d+y[a-z]*a\b", text):
        return "Erkek"

    if re.search(r"\bdisi\b|\bkisrak\b", text):
        return "Dişi"

    if re.search(r"\berkek\b|\baygir\b", text):
        return "Erkek"

    return "Belirsiz"


# ------------------------------------------------------------
# AT SATIRI OKUMA
# ------------------------------------------------------------

def parse_horse_row(row, header, condition):
    if not row:
        return None

    name_index = find_column(
        header,
        ["at ismi", "at adi", "isim"]
    )

    number_index = find_column(
        header,
        ["at no", "no", "numara"]
    )

    weight_index = find_column(
        header,
        ["kilo", "siklet"]
    )

    hp_index = find_column(
        header,
        ["hnd", "handikap"]
    )

    jockey_index = find_column(
        header,
        ["jokey"]
    )

    age_index = find_column(
        header,
        ["yas", "yaş"]
    )

    # Yeni TJKBülten tablosunda numara genellikle 3. sütundur.
    # Başlık eşleşmezse sabit sütun tahmini yapılmaz.
    name = cell_value(row, name_index)

    if not name:
        return None

    # At adı hücresindeki satış bedeli/orijin metinlerini temizle.
    name = re.split(
        r"₺|Satış bedeli:|KG Kapalı|DB Dil|SK Starta",
        name,
        flags=re.I
    )[0]

    name = clean_text(name)

    # İsim hücresinin içinde yalnızca at adı kalmalı.
    if not name or len(name) > 70:
        return None

    horse_number_text = cell_value(row, number_index)
    horse_number_match = re.search(
        r"\d+",
        horse_number_text
    )

    horse_number = (
        safe_int(horse_number_match.group(0))
        if horse_number_match
        else 0
    )

    weight = number(cell_value(row, weight_index), 0)
    hp = number(cell_value(row, hp_index), 0)

    jockey = cell_value(row, jockey_index)
    age = cell_value(row, age_index)

    gender = determine_gender(
        row,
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
        "gender": gender,
        "raw": row,
    }


# ------------------------------------------------------------
# PROGRAM TABLOLARINI BULMA
# ------------------------------------------------------------

def is_horse_table(table):
    if not table or len(table) < 2:
        return False

    header = normalize(" ".join(table[0]))

    has_name = (
        "at ismi" in header
        or "at adi" in header
    )

    has_number = (
        "at no" in header
        or re.search(r"\bno\b", header) is not None
    )

    has_weight = (
        "kilo" in header
        or "siklet" in header
    )

    return has_name and has_number and has_weight


def extract_track_races(page, track_name, track_slug, day):
    tables = parse_tables(page)
    parts = page_parts(page)

    horse_tables = [
        table for table in tables
        if is_horse_table(table)
    ]

    races = []

    if not horse_tables:
        print(
            f"{track_name}: At tabloları bulunamadı. "
            "Sayfa yapısı değişmiş olabilir."
        )
        return races

    for race_number, table in enumerate(horse_tables, start=1):
        header = table[0]
        rows = table[1:]

        condition, distance, surface = extract_race_metadata(
            parts,
            race_number
        )

        horses = []

        for row in rows:
            horse = parse_horse_row(
                row,
                header,
                condition
            )

            if horse:
                horses.append(horse)

        if not horses:
            continue

        races.append({
            "track": track_name,
            "track_slug": track_slug,
            "race_number": race_number,
            "condition": condition or "Koşu şartı okunamadı",
            "condition_key": classify_race_condition(condition),
            "distance": distance,
            "surface": surface,
            "horses": horses,
        })

    return races


# ------------------------------------------------------------
# GÜNLÜK PROGRAMI OKUMA
# ------------------------------------------------------------

def get_today_program(day):
    all_races = []

    slug_date = date_slug(day)

    for track_name, track_slug in TRACKS.items():
        url = f"{BASE_URL}/{track_slug}/{slug_date}"

        print(f"{track_name} programı kontrol ediliyor: {url}")

        page = get_page(url)

        if not page:
            continue

        # Sayfa gerçekten istenen hipodroma ait mi?
        normalized_page = normalize(page)
        normalized_track = normalize(track_name)

        if normalized_track not in normalized_page:
            print(f"{track_name}: Sayfada hipodrom doğrulanamadı.")
            continue

        races = extract_track_races(
            page,
            track_name,
            track_slug,
            day
        )

        if races:
            print(
                f"{track_name}: {len(races)} koşu, "
                f"{sum(len(r['horses']) for r in races)} at okundu."
            )

            all_races.extend(races)
        else:
            print(f"{track_name}: Yarış verisi bulunamadı.")

        time.sleep(0.2)

    return all_races


# ------------------------------------------------------------
# GEÇMİŞ SONUÇLARI OKUMA
# ------------------------------------------------------------

def parse_result_rows(page):
    tables = parse_tables(page)
    results = []

    for table in tables:
        if len(table) < 2:
            continue

        header = table[0]
        header_text = normalize(" ".join(header))

        if not any(
            item in header_text
            for item in (
                "at ismi",
                "at adi",
                "jokey",
                "derece",
                "sonuc",
            )
        ):
            continue

        for row in table[1:]:
            joined = " ".join(row)

            if not joined:
                continue

            position = 0

            for cell in row:
                match = re.match(r"^\s*(\d+)", clean_text(cell))

                if match:
                    position = safe_int(match.group(1))
                    break

            if position <= 0:
                continue

            results.append({
                "position": position,
                "row": row,
                "text": joined,
            })

    return results


def historical_result_url(day, track_slug, race_number):
    return (
        f"{BASE_URL}/sonuclar/"
        f"{date_slug(day)}/"
        f"{track_slug}/"
        f"{race_number}-kosu"
    )


def extract_historical_condition(page):
    return extract_condition(page_text(page))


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

    if current_race["surface"] == "bilinmiyor":
        return False

    if historical_surface != current_race["surface"]:
        return False

    if current_race["distance"] <= 0:
        return False

    if historical_distance != current_race["distance"]:
        return False

    return True


def collect_history(current_race, race_day):
    history = []
    matched_races = 0
    result_rows = 0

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

        old_text = page_text(page)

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
                condition
            )

            history.append({
                "year": old_day.year,
                "position": result["position"],
                "gender": gender,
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
    }


# ------------------------------------------------------------
# PUANLAMA
# ------------------------------------------------------------

def form_score(horse):
    hp = horse["hp"]
    weight = horse["weight"]

    score = 45.0

    if hp > 0:
        score += min(hp * 0.30, 25)

    if weight > 0:
        score += max(0, 62 - weight) * 0.45

    return min(85, max(20, score))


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
            1 for item in history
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


# ------------------------------------------------------------
# SIRALI İKİLİ
# ------------------------------------------------------------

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
        "alternative": ranked[2] if len(ranked) > 2 else None,
    }


# ------------------------------------------------------------
# ALTILI GANYAN
# ------------------------------------------------------------

def choose_six_horses(races):
    ticket = []

    # Her hipodromun ilk koşusundan başlayan ayrı altılı
    tracks = {}

    for race in races:
        tracks.setdefault(race["track"], []).append(race)

    for track_name, track_races in tracks.items():
        track_races.sort(
            key=lambda item: item["race_number"]
        )

        if len(track_races) < 6:
            continue

        # 1. altılı: 1-6, 2. altılı: 3-8
        starts = [0]

        if len(track_races) >= 8:
            starts.append(2)

        for start in starts:
            selected = track_races[start:start + 6]

            if len(selected) != 6:
                continue

            legs = []

            for race in selected:
                ranked = sorted(
                    race["horses"],
                    key=lambda item: item["score"],
                    reverse=True
                )

                if not ranked:
                    continue

                picks = ranked[:2]

                if len(ranked) >= 3:
                    if ranked[0]["score"] - ranked[2]["score"] <= 12:
                        picks.append(ranked[2])

                legs.append({
                    "race": race,
                    "horses": picks,
                })

            if len(legs) == 6:
                ticket.append({
                    "track": track_name,
                    "start_race": selected[0]["race_number"],
                    "legs": legs,
                })

    return ticket


def ticket_combinations(ticket):
    combinations = 1

    for leg in ticket:
        combinations *= len(leg["horses"])

    return combinations


def ticket_budget(ticket):
    combinations = ticket_combinations(ticket)

    if combinations <= 0:
        return None

    return {
        "combinations": combinations,
        "unit": BUDGET / combinations,
        "budget": BUDGET,
    }


# ------------------------------------------------------------
# RAPOR
# ------------------------------------------------------------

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
        "Geçmiş yarış verisi yalnızca koşul eşleştiğinde kullanılır.",
        "Geçmiş veri bulunamazsa geçmiş puanı hesaplanmaz.",
        "-" * 40,
    ]

    tracks = {}

    for race in races:
        tracks.setdefault(race["track"], []).append(race)

    for track_name, track_races in tracks.items():
        track_races.sort(
            key=lambda item: item["race_number"]
        )

        lines.extend([
            "",
            f"🏇 {track_name.upper()} HİPODROMU",
            "=" * 35,
        ])

        for race in track_races:
            lines.extend([
                "",
                f"{race['race_number']}. KOŞU",
                f"Şart: {race['condition']}",
                f"Pist: {race['surface']} | Mesafe: {race['distance']} m",
                "",
            ])

            ranked = sorted(
                race["horses"],
                key=lambda item: item["score"],
                reverse=True
            )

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

    tickets = choose_six_horses(races)

    for ticket in tickets:
        budget = ticket_budget(ticket["legs"])

        if not budget:
            continue

        lines.extend([
            "",
            f"🎟️ {ticket['track'].upper()} "
            f"100 TL ÖRNEK ALTILI GANYAN",
            "",
        ])

        for index, leg in enumerate(ticket["legs"], start=1):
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

    lines.extend([
        "",
        "NOT: Bu kupon örnek analizdir; gerçek bahis oynanmaz.",
    ])

    return "\n".join(lines)


# ------------------------------------------------------------
# TELEGRAM
# ------------------------------------------------------------

def telegram_send(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        print("Telegram ayarları bulunamadı.")
        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"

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


# ------------------------------------------------------------
# ANA İŞLEM
# ------------------------------------------------------------

def run():
    race_day = date.today()

    print(f"TJK v{VERSION} başlatıldı.")
    print(f"Tarih: {race_day.strftime('%d.%m.%Y')}")
    print("Hipodrom programları ayrı ayrı okunuyor...")

    races = get_today_program(race_day)

    if not races:
        message = (
            f"TJK AT YARIŞI ANALİZİ v{VERSION}\n"
            f"Tarih: {race_day.strftime('%d.%m.%Y')}\n\n"
            "Program verisi okunamadı.\n"
            "At veya koşu bilgisi uydurulmadı.\n"
            "Hipodrom sayfaları ve HTML tabloları kontrol edilmeli."
        )

        print(message)
        telegram_send(message)
        return

    history_stats = {
        "matched_races": 0,
        "result_rows": 0,
    }

    print("Geçmiş yarışlar kontrol ediliyor...")

    for race in races:
        print(
            f"{race['track']} {race['race_number']}. koşu "
            "geçmiş verisi aranıyor..."
        )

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

    print(report)
    telegram_send(report)

    state = {
        "version": VERSION,
        "date": race_day.isoformat(),
        "generated": datetime.now().isoformat(),
        "race_count": len(races),
        "horse_count": sum(
            len(race["horses"])
            for race in races
        ),
        "history_matched_races": history_stats["matched_races"],
        "history_result_rows": history_stats["result_rows"],
    }

    with open(
        STATE_FILE,
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    print("TJK analizi tamamlandı.")


if __name__ == "__main__":
    try:
        run()

    except Exception as error:
        message = (
            f"TJK AT YARIŞI ANALİZİ v{VERSION}\n"
            f"KRİTİK HATA: {type(error).__name__}: {error}"
        )

        print(message)
        telegram_send(message)
        raise
