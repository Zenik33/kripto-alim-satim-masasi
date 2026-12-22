import os
import re
import json
import time
import logging
import urllib.request
import urllib.parse
from html.parser import HTMLParser
from datetime import datetime, timedelta
from collections import defaultdict
from itertools import product

# ============================================================
# TJK ANALİZ BOTU v6.1
# TEK DOSYA - HARİCİ PAKET GEREKTİRMEZ
#
# 5 YILLIK GEÇMİŞ YARIŞ ANALİZİ
# AYNI HİPODROM + AYNI KOŞU NO + AYNI YARIŞ ŞARTI
# AYNI PİST + AYNI MESAFE + AYNI YAŞ KATEGORİSİ
# DİŞİ / ERKEK İSTATİSTİKLERİ AYRI
#
# 100 TL ÖRNEK ALTILI
# SIRALI İKİLİ TAHMİNİ
# GERÇEK BAHİS YAPMAZ
# ============================================================

VERSION = "6.1"

BASE_URL = "https://tjkbulten.com"

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

CACHE_FILE = "tjk_history_cache.json"

HISTORY_YEARS = 5
REQUEST_TIMEOUT = 25
REQUEST_DELAY = 0.35

TRACKS = {
    "Adana": "adana",
    "Ankara": "ankara",
    "Antalya": "antalya",
    "Bursa": "bursa",
    "İstanbul": "istanbul",
    "İzmir": "izmir",
    "Kocaeli": "kocaeli",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)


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
        self.in_table = False
        self.in_row = False
        self.in_cell = False
        self.text_buffer = []
        self.page_text = []
        self.table_prefix = ""

    def handle_starttag(self, tag, attrs):

        tag = tag.lower()

        if tag == "table":
            self.in_table = True
            self.current_table = {
                "rows": [],
                "prefix": " ".join(self.page_text[-250:])
            }

        elif tag == "tr" and self.in_table:
            self.in_row = True
            self.current_row = []

        elif tag in ("td", "th") and self.in_row:
            self.in_cell = True
            self.current_cell = []

        elif tag == "br" and self.in_cell:
            self.current_cell.append(" ")

    def handle_endtag(self, tag):

        tag = tag.lower()

        if tag in ("td", "th") and self.in_cell:
            value = " ".join(self.current_cell)
            value = clean(value)

            self.current_row.append(value)

            self.current_cell = None
            self.in_cell = False

        elif tag == "tr" and self.in_row:
            if self.current_row:
                self.current_table["rows"].append(
                    self.current_row
                )

            self.current_row = None
            self.in_row = False

        elif tag == "table" and self.in_table:
            if self.current_table and self.current_table["rows"]:
                self.tables.append(self.current_table)

            self.current_table = None
            self.in_table = False

    def handle_data(self, data):

        value = clean(data)

        if not value:
            return

        self.page_text.append(value)

        if self.in_cell and self.current_cell is not None:
            self.current_cell.append(value)


# ============================================================
# GENEL YARDIMCILAR
# ============================================================

def clean(value):

    if value is None:
        return ""

    value = str(value)
    value = value.replace("\xa0", " ")
    value = re.sub(r"\s+", " ", value)

    return value.strip()


def norm(value):

    value = clean(value).lower()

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


def numeric(value, default=0.0):

    value = clean(value)
    value = value.replace(",", ".")

    match = re.search(
        r"-?\d+(?:\.\d+)?",
        value
    )

    if not match:
        return default

    try:
        return float(match.group())
    except Exception:
        return default


def request_url(url):

    try:

        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 Chrome/120 Safari/537.36"
                ),
                "Accept-Language": "tr-TR,tr;q=0.9",
            }
        )

        with urllib.request.urlopen(
            request,
            timeout=REQUEST_TIMEOUT
        ) as response:

            raw = response.read()

            encoding = response.headers.get_content_charset()

            if not encoding:
                encoding = "utf-8"

            html = raw.decode(
                encoding,
                errors="replace"
            )

        time.sleep(REQUEST_DELAY)

        return html

    except Exception as exc:

        logging.warning(
            "Sayfa alınamadı: %s | %s",
            url,
            exc
        )

        return None


def parse_html(html):

    if not html:
        return None

    parser = TableParser()

    try:
        parser.feed(html)
        return parser
    except Exception as exc:
        logging.warning("HTML ayrıştırma hatası: %s", exc)
        return None


def load_cache():

    if not os.path.exists(CACHE_FILE):
        return {}

    try:

        with open(
            CACHE_FILE,
            "r",
            encoding="utf-8"
        ) as file:

            data = json.load(file)

        if isinstance(data, dict):
            return data

    except Exception as exc:
        logging.warning("Önbellek okunamadı: %s", exc)

    return {}


def save_cache(cache):

    try:

        with open(
            CACHE_FILE,
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                cache,
                file,
                ensure_ascii=False,
                indent=2
            )

    except Exception as exc:

        logging.warning(
            "Önbellek kaydedilemedi: %s",
            exc
        )


# ============================================================
# TARİH VE URL
# ============================================================

MONTHS = [
    "ocak",
    "subat",
    "mart",
    "nisan",
    "mayis",
    "haziran",
    "temmuz",
    "agustos",
    "eylul",
    "ekim",
    "kasim",
    "aralik",
]


def date_slug(value):

    return (
        f"{value.day}-"
        f"{MONTHS[value.month - 1]}-"
        f"{value.year}"
    )


def program_url(track, race_date):

    return (
        f"{BASE_URL}/"
        f"{track}/"
        f"{date_slug(race_date)}"
    )


def result_url(track, race_date, race_number):

    return (
        f"{BASE_URL}/sonuclar/"
        f"{date_slug(race_date)}/"
        f"{track}/"
        f"{race_number}-kosu"
    )


# ============================================================
# TABLO SÜTUNLARI
# ============================================================

def find_col(headers, keywords):

    for index, header in enumerate(headers):

        header = norm(header)

        for keyword in keywords:

            if keyword in header:
                return index

    return -1


def cell(row, index):

    if index < 0 or index >= len(row):
        return ""

    return clean(row[index])


def table_headers(table):

    if not table["rows"]:
        return []

    return [
        norm(value)
        for value in table["rows"][0]
    ]


# ============================================================
# CİNSİYET VE YAŞ
# ============================================================

def get_gender(age):

    text = norm(age)

    match = re.search(
        r"\d+\s*y([a-z]+)",
        text
    )

    if not match:
        return "Belirsiz"

    code = match.group(1)

    if "d" in code or "k" in code:
        return "Dişi"

    if "e" in code:
        return "Erkek"

    return "Belirsiz"


def get_age_category(text):

    text = norm(text)

    match = re.search(
        r"(\d+)\s*(?:ve\s*yukari\s*)?"
        r"(yasli|yas)?\s*"
        r"(ingiliz|arap)",
        text
    )

    if match:
        return clean(match.group())

    match = re.search(
        r"(\d+)\s*yasli\s*(ingiliz|arap)",
        text
    )

    if match:
        return clean(match.group())

    return ""


# ============================================================
# KOŞU ŞARTI / PİST / MESAFE
# ============================================================

def extract_metadata(prefix):

    text = norm(prefix)

    distance_match = re.search(
        r"(\d{3,4})\s*m\b",
        text
    )

    distance = (
        int(distance_match.group(1))
        if distance_match else 0
    )

    if "sentetik" in text:
        surface = "sentetik"
    elif re.search(r"\bcim\b", text):
        surface = "cim"
    elif re.search(r"\bkum\b", text):
        surface = "kum"
    else:
        surface = ""

    condition_patterns = [
        r"handikap\s*-?\s*\d+(?:/[a-z0-9]+)*",
        r"sartli\s*-?\s*\d+(?:/[a-z0-9]+)*",
        r"maiden(?:/[a-z0-9]+)*",
        r"kv\s*-?\s*\d+(?:/[a-z0-9]+)*",
        r"grup\s*-?\s*\d+(?:/[a-z0-9]+)*",
        r"satis\s*-?\s*\d+(?:/[a-z0-9]+)*",
        r"kosu\s*-?\s*\d+(?:/[a-z0-9]+)*",
    ]

    condition = ""

    for pattern in condition_patterns:

        match = re.search(
            pattern,
            text
        )

        if match:
            condition = clean(match.group())
            break

    age_category = get_age_category(text)

    if not age_category:

        if "arap" in text:
            age_category = "arap"

        elif "ingiliz" in text:
            age_category = "ingiliz"

    gender_group = "Karışık"

    if "disi" in text or "kismet" in text:
        gender_group = "Dişi"

    elif "erkek" in text:
        gender_group = "Erkek"

    return {
        "condition": condition,
        "surface": surface,
        "distance": distance,
        "age_category": age_category,
        "gender_group": gender_group,
    }


# ============================================================
# GÜNLÜK PROGRAM TABLOLARINI OKU
# ============================================================

def parse_program_table(table):

    headers = table_headers(table)

    if not headers:
        return []

    horse_col = find_col(
        headers,
        ["at ismi", "at adi", "at"]
    )

    number_col = find_col(
        headers,
        ["no"]
    )

    age_col = find_col(
        headers,
        ["yas"]
    )

    weight_col = find_col(
        headers,
        ["kilo", "kg"]
    )

    jockey_col = find_col(
        headers,
        ["jokey"]
    )

    hp_col = find_col(
        headers,
        ["hnd", "handikap", "hp"]
    )

    form_col = find_col(
        headers,
        ["son 6", "son6"]
    )

    agf_col = find_col(
        headers,
        ["agf"]
    )

    if horse_col < 0:
        return []

    horses = []

    for row in table["rows"][1:]:

        name = cell(row, horse_col)

        if not name:
            continue

        if len(name) > 100:
            continue

        if norm(name) in (
            "at",
            "at ismi",
            "at adi"
        ):
            continue

        horse = {
            "name": name,
            "number": cell(row, number_col),
            "age": cell(row, age_col),
            "gender": get_gender(
                cell(row, age_col)
            ),
            "weight": numeric(
                cell(row, weight_col)
            ),
            "jockey": cell(row, jockey_col),
            "hp": numeric(
                cell(row, hp_col)
            ),
            "form": cell(row, form_col),
            "agf": numeric(
                cell(row, agf_col)
            ),
        }

        horses.append(horse)

    return horses


def get_program(track_name, track_slug, race_date):

    url = program_url(
        track_slug,
        race_date
    )

    html = request_url(url)

    parser = parse_html(html)

    if not parser:
        return []

    races = []

    for table in parser.tables:

        horses = parse_program_table(table)

        if not horses:
            continue

        metadata = extract_metadata(
            table.get("prefix", "")
        )

        races.append({
            "track": track_name,
            "track_slug": track_slug,
            "number": len(races) + 1,
            "metadata": metadata,
            "horses": horses,
        })

    return races


# ============================================================
# GEÇMİŞ SONUÇ TABLOLARINI OKU
# ============================================================

def parse_result_table(table):

    headers = table_headers(table)

    if not headers:
        return []

    horse_col = find_col(
        headers,
        ["at ismi", "at adi", "at"]
    )

    finish_col = find_col(
        headers,
        ["sira", "sıra", "sonuc", "derece"]
    )

    age_col = find_col(
        headers,
        ["yas"]
    )

    jockey_col = find_col(
        headers,
        ["jokey"]
    )

    weight_col = find_col(
        headers,
        ["kilo", "kg"]
    )

    if horse_col < 0:
        return []

    horses = []

    for row in table["rows"][1:]:

        name = cell(row, horse_col)

        if not name:
            continue

        finish = numeric(
            cell(row, finish_col)
        )

        if finish <= 0:
            continue

        horses.append({
            "name": name,
            "finish": int(finish),
            "age": cell(row, age_col),
            "gender": get_gender(
                cell(row, age_col)
            ),
            "jockey": cell(row, jockey_col),
            "weight": numeric(
                cell(row, weight_col)
            ),
        })

    return horses


def exact_metadata_match(current, old):

    required = [
        "condition",
        "surface",
        "distance",
    ]

    for key in required:

        if not current.get(key):
            return False

        if not old.get(key):
            return False

        if norm(current[key]) != norm(old[key]):
            return False

    if current.get("age_category"):

        if not old.get("age_category"):
            return False

        if norm(current["age_category"]) != norm(
            old["age_category"]
        ):
            return False

    return True


# ============================================================
# BEŞ YILLIK TARİHSEL VERİ
# ============================================================

def previous_year_dates(target_date):

    dates = []

    for years_back in range(1, HISTORY_YEARS + 1):

        try:

            old_date = target_date.replace(
                year=target_date.year - years_back
            )

        except ValueError:

            old_date = target_date.replace(
                year=target_date.year - years_back,
                day=28
            )

        dates.append(old_date)

    return dates


def get_historical_race(
    track_slug,
    race_number,
    old_date,
    current_metadata
):

    url = result_url(
        track_slug,
        old_date,
        race_number
    )

    html = request_url(url)

    parser = parse_html(html)

    if not parser:
        return []

    for table in parser.tables:

        horses = parse_result_table(table)

        if not horses:
            continue

        old_metadata = extract_metadata(
            table.get("prefix", "")
        )

        if exact_metadata_match(
            current_metadata,
            old_metadata
        ):

            return horses

    return []


def collect_history(
    track_slug,
    race_number,
    target_date,
    metadata,
    cache
):

    cache_key = (
        f"{track_slug}|"
        f"{race_number}|"
        f"{target_date.isoformat()}|"
        f"{json.dumps(metadata, sort_keys=True)}"
    )

    if cache_key in cache:
        return cache[cache_key]

    history = []

    for old_date in previous_year_dates(target_date):

        old_horses = get_historical_race(
            track_slug,
            race_number,
            old_date,
            metadata
        )

        for horse in old_horses:

            horse["date"] = old_date.isoformat()

            history.append(horse)

    cache[cache_key] = history

    return history


# ============================================================
# FORM PUANI
# ============================================================

def form_score(form):

    if not form:
        return None

    values = re.findall(
        r"\d+",
        clean(form)
    )

    values = values[:6]

    if not values:
        return None

    position_points = {
        1: 100,
        2: 85,
        3: 72,
        4: 60,
        5: 48,
        6: 38,
        7: 28,
        8: 18,
        9: 10,
    }

    weights = [
        1.00,
        0.90,
        0.80,
        0.70,
        0.60,
        0.50,
    ]

    total = 0
    total_weight = 0

    for index, value in enumerate(values):

        position = int(value)

        points = position_points.get(
            position,
            5
        )

        weight = weights[index]

        total += points * weight
        total_weight += weight

    if total_weight == 0:
        return None

    return total / total_weight


# ============================================================
# TARİHSEL PERFORMANS PUANI
# ============================================================

def historical_score(horse, history):

    gender = horse["gender"]

    # Önce aynı atın geçmiş performansı.
    same_horse = [
        item for item in history
        if norm(item["name"]) == norm(horse["name"])
    ]

    # Aynı cinsiyetteki atların performansı.
    same_gender = [
        item for item in history
        if item["gender"] == gender
    ]

    if same_horse:

        selected = same_horse
        source = "Aynı at"

    elif same_gender:

        selected = same_gender
        source = "Aynı cinsiyet grubu"

    else:

        return None, 0, "Eşleşme yok"

    positions = [
        item["finish"]
        for item in selected
        if item.get("finish", 0) > 0
    ]

    if not positions:
        return None, 0, "Derece yok"

    top_three = sum(
        1 for position in positions
        if position <= 3
    )

    top_three_rate = top_three / len(positions)

    average_position = (
        sum(positions) / len(positions)
    )

    position_score = max(
        0,
        100 - ((average_position - 1) * 12)
    )

    score = (
        top_three_rate * 65
        + position_score * 0.35
    )

    return (
        round(score, 1),
        len(positions),
        source
    )


# ============================================================
# JOKEY GEÇMİŞ PUANI
# ============================================================

def jockey_score(horse, history):

    jockey = norm(horse.get("jockey", ""))

    if not jockey:
        return None

    jockey_results = [
        item for item in history
        if norm(item.get("jockey", "")) == jockey
    ]

    if not jockey_results:
        return None

    positions = [
        item["finish"]
        for item in jockey_results
        if item.get("finish", 0) > 0
    ]

    if not positions:
        return None

    top_three = sum(
        1 for value in positions
        if value <= 3
    )

    rate = top_three / len(positions)

    average = sum(positions) / len(positions)

    score = (
        rate * 65
        + max(0, 100 - (average - 1) * 12) * 0.35
    )

    return round(score, 1)


# ============================================================
# AT PUANLAMA
# ============================================================

def analyze_horse(horse, history):

    components = []

    form = form_score(
        horse.get("form", "")
    )

    if form is not None:
        components.append((form, 0.30))

    hp = horse.get("hp", 0)

    if hp > 0:

        components.append((
            min(100, hp),
            0.15
        ))

    weight = horse.get("weight", 0)

    if weight > 0:

        weight_value = max(
            0,
            min(
                100,
                100 - ((weight - 50) * 1.5)
            )
        )

        components.append((
            weight_value,
            0.10
        ))

    history_value, history_count, history_source = (
        historical_score(
            horse,
            history
        )
    )

    if history_value is not None:

        components.append((
            history_value,
            0.30
        ))

    jockey_value = jockey_score(
        horse,
        history
    )

    if jockey_value is not None:

        components.append((
            jockey_value,
            0.15
        ))

    if not components:

        score = 0

    else:

        total_weight = sum(
            weight_value
            for _, weight_value in components
        )

        score = sum(
            value * weight_value
            for value, weight_value in components
        ) / total_weight

    if history_count >= 5 and len(components) >= 4:
        confidence = "Yüksek"

    elif history_count >= 2 and len(components) >= 3:
        confidence = "Orta"

    else:
        confidence = "Düşük"

    result = dict(horse)

    result.update({
        "score": round(score, 1),
        "history_count": history_count,
        "history_source": history_source,
        "jockey_score": jockey_value,
        "confidence": confidence,
    })

    return result


def analyze_race(race, history):

    analyzed = []

    for horse in race["horses"]:

        analyzed.append(
            analyze_horse(
                horse,
                history
            )
        )

    analyzed.sort(
        key=lambda item: item["score"],
        reverse=True
    )

    return analyzed


# ============================================================
# SIRALI İKİLİ
# ============================================================

def ordered_pair(horses):

    if len(horses) < 2:
        return None

    first = horses[0]
    second = horses[1]

    alternative = (
        horses[2]
        if len(horses) >= 3
        else None
    )

    return {
        "first": first,
        "second": second,
        "alternative": alternative,
    }


# ============================================================
# ALTI AYAK SEÇİMİ
# ============================================================

def choose_six_races(races):

    if len(races) < 6:
        return []

    for start in range(len(races) - 5):

        group = races[start:start + 6]

        if all(
            race.get("analyzed")
            for race in group
        ):

            return group

    return []


def make_coupon(six_races):

    if len(six_races) != 6:
        return None

    selections = []

    for race in six_races:

        horses = race["analyzed"]

        if not horses:
            return None

        selected = horses[:2]

        if (
            len(horses) >= 3
            and horses[0]["score"] - horses[2]["score"] <= 8
        ):

            selected = horses[:3]

        selections.append(selected)

    combinations = 1

    for selection in selections:
        combinations *= len(selection)

    if combinations <= 0:
        return None

    return {
        "selections": selections,
        "combinations": combinations,
        "unit": 100 / combinations,
        "total": 100.00,
    }


# ============================================================
# RAPOR OLUŞTURMA
# ============================================================

def race_report(race):

    metadata = race["metadata"]

    lines = []

    lines.append(
        f"🏁 {race['track']} - {race['number']}. KOŞU"
    )

    lines.append(
        f"Şart: {metadata.get('condition') or 'Okunamadı'}"
    )

    lines.append(
        f"Pist: {metadata.get('surface') or 'Bilinmiyor'}"
        f" | Mesafe: {metadata.get('distance') or 'Bilinmiyor'} m"
    )

    lines.append("")

    for index, horse in enumerate(
        race["analyzed"][:5],
        start=1
    ):

        lines.append(
            f"{index}. {horse['number']} - {horse['name']}"
        )

        lines.append(
            f"Puan: {horse['score']}/100"
        )

        lines.append(
            f"Cinsiyet: {horse['gender']}"
            f" | Kilo: {horse['weight']}"
            f" | HP: {horse['hp']}"
        )

        lines.append(
            f"Jokey: {horse['jockey'] or '-'}"
        )

        lines.append(
            f"Geçmiş eşleşme: {horse['history_count']}"
            f" | Kaynak: {horse['history_source']}"
        )

        lines.append(
            f"Güven seviyesi: {horse['confidence']}"
        )

        if horse["jockey_score"] is not None:

            lines.append(
                f"Jokey geçmiş puanı: "
                f"{horse['jockey_score']}"
            )

        lines.append("")

    pair = ordered_pair(
        race["analyzed"]
    )

    if pair:

        lines.append("🎯 SIRALI İKİLİ TAHMİNİ")

        lines.append(
            f"1. {pair['first']['number']} "
            f"{pair['first']['name']}"
        )

        lines.append(
            f"2. {pair['second']['number']} "
            f"{pair['second']['name']}"
        )

        if pair["alternative"]:

            lines.append(
                "Alternatif: "
                f"{pair['alternative']['number']} "
                f"{pair['alternative']['name']}"
            )

    return "\n".join(lines)


def coupon_report(coupon):

    if not coupon:

        return (
            "\n100 TL örnek Altılı Ganyan oluşturulamadı. "
            "Altı uygun koşu bulunamadı."
        )

    lines = [
        "",
        "🎟️ 100 TL ÖRNEK ALTILI GANYAN",
        "",
    ]

    for index, selection in enumerate(
        coupon["selections"],
        start=1
    ):

        numbers = [
            str(horse["number"])
            for horse in selection
        ]

        lines.append(
            f"{index}. Ayak: "
            + " - ".join(numbers)
        )

    lines.extend([
        "",
        f"Kombinasyon: {coupon['combinations']}",
        f"Kolon başı: {coupon['unit']:.4f} TL",
        "Toplam bütçe: 100,00 TL",
    ])

    return "\n".join(lines)


# ============================================================
# TELEGRAM
# ============================================================

def telegram_send(message):

    if not TOKEN or not CHAT_ID:

        print(message)

        logging.warning(
            "Telegram token veya chat ID eksik."
        )

        return False

    url = (
        f"https://api.telegram.org/"
        f"bot{TOKEN}/sendMessage"
    )

    chunks = []

    while message:

        if len(message) <= 3900:

            chunks.append(message)
            break

        cut = message.rfind(
            "\n",
            0,
            3900
        )

        if cut < 1000:
            cut = 3900

        chunks.append(
            message[:cut]
        )

        message = message[cut:].lstrip()

    success = True

    for chunk in chunks:

        payload = urllib.parse.urlencode({
            "chat_id": CHAT_ID,
            "text": chunk,
            "disable_web_page_preview": "true",
        }).encode("utf-8")

        request = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/x-www-form-urlencoded"
            }
        )

        try:

            with urllib.request.urlopen(
                request,
                timeout=REQUEST_TIMEOUT
            ) as response:

                response.read()

        except Exception as exc:

            logging.error(
                "Telegram gönderim hatası: %s",
                exc
            )

            success = False

    return success


# ============================================================
# ANA PROGRAM
# ============================================================

def main():

    today = datetime.now().date()

    cache = load_cache()

    reports = []

    total_tracks = 0
    total_races = 0
    total_horses = 0
    total_history_rows = 0
    total_matched_races = 0

    logging.info(
        "TJK ANALİZ BOTU v%s başladı.",
        VERSION
    )

    for track_name, track_slug in TRACKS.items():

        logging.info(
            "%s hipodromu taranıyor.",
            track_name
        )

        races = get_program(
            track_name,
            track_slug,
            today
        )

        if not races:

            logging.warning(
                "%s programı okunamadı.",
                track_name
            )

            continue

        total_tracks += 1

        track_report = [
            f"🏇 {track_name.upper()} HİPODROMU",
            ""
        ]

        for race in races:

            total_races += 1

            total_horses += len(
                race["horses"]
            )

            history = collect_history(
                track_slug=track_slug,
                race_number=race["number"],
                target_date=today,
                metadata=race["metadata"],
                cache=cache
            )

            if history:
                total_matched_races += 1

            total_history_rows += len(history)

            race["analyzed"] = analyze_race(
                race,
                history
            )

            track_report.append(
                race_report(race)
            )

        six_races = choose_six_races(
            races
        )

        coupon = make_coupon(
            six_races
        )

        track_report.append(
            coupon_report(coupon)
        )

        reports.append(
            "\n".join(track_report)
        )

    save_cache(cache)

    if not reports:

        telegram_send(
            "TJK ANALİZ BOTU\n"
            "Program verileri okunamadı.\n"
            "Tahmin oluşturulmadı."
        )

        raise RuntimeError(
            "Hiçbir hipodromdan program alınamadı."
        )

    header = [
        f"TJK AT YARIŞI ANALİZİ v{VERSION}",
        f"Tarih: {today.strftime('%d.%m.%Y')}",
        "",
        f"Başarılı hipodrom: {total_tracks}",
        f"Analiz edilen koşu: {total_races}",
        f"Analiz edilen at: {total_horses}",
        f"Geçmiş eşleşen koşu: {total_matched_races}",
        f"Geçmiş sonuç satırı: {total_history_rows}",
        "",
        "Puanlar kazanma olasılığı değildir.",
        "Geçmiş performans gelecek sonucu garanti etmez.",
        "Gerçek bahis işlemi yapılmaz.",
        "Dişi ve erkek at istatistikleri ayrı değerlendirilir.",
        "Geçmiş yarış verisi yalnızca koşul eşleştiğinde kullanılır.",
        "----------------------------------------",
    ]

    final_message = (
        "\n".join(header)
        + "\n\n"
        + "\n\n".join(reports)
    )

    telegram_send(final_message)

    logging.info(
        "Analiz tamamlandı. Hipodrom: %s | Koşu: %s | At: %s",
        total_tracks,
        total_races,
        total_horses
    )


if __name__ == "__main__":

    try:
        main()

    except Exception as error:

        logging.exception(
            "Program hatası: %s",
            error
        )

        telegram_send(
            "TJK ANALİZ BOTU HATA\n"
            + str(error)
        )

        raise
