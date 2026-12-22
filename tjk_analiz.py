
# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZI v6.5
# STANDART KUTUPHANE - EK PAKET GEREKTIRMEZ
# ESNEK HTML TABLO OKUYUCU
# KOSU SARTI / PIST / MESAFE / CINSIYET AYRIMI
# SON 5 YIL GECMIS VERI ICIN GUVENLI KONTROL
# 100 TL ORNEK ALTILI + SIRALI IKILI
# GERCEK BAHIS YOKTUR
# ============================================================

import os
import re
import json
import time
import math
import html
import urllib.request
import urllib.parse
from datetime import datetime, timedelta
from html.parser import HTMLParser

VERSION = "6.5"

BASE_URL = "https://tjkbulten.com"
STATE_FILE = "tjk_analiz_state.json"

TRACKS = {
    "Adana": "adana",
    "Ankara": "ankara",
    "Antalya": "antalya",
    "Bursa": "bursa",
    "İstanbul": "istanbul",
    "İzmir": "izmir",
    "Kocaeli": "kocaeli",
}

EXCLUDED_TRACKS = {
    "diyarbakir",
    "elazig",
    "sanliurfa",
}

MAX_HORSES_PER_RACE = 5
HISTORY_YEARS = 5
ALTILI_BUDGET = 100.0

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; TJK-Analiz/6.5)",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.5",
}


# ------------------------------------------------------------
# GENEL
# ------------------------------------------------------------

def log(message):
    print(message, flush=True)


def clean_text(value):
    value = html.unescape(str(value or ""))
    value = value.replace("\xa0", " ")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize(value):
    value = clean_text(value).lower()

    replacements = {
        "ı": "i",
        "ğ": "g",
        "ü": "u",
        "ş": "s",
        "ö": "o",
        "ç": "c",
        "İ": "i",
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    return value


def number(value, default=None):
    if value is None:
        return default

    value = clean_text(value)
    value = value.replace(",", ".")

    match = re.search(r"-?\d+(?:\.\d+)?", value)

    if not match:
        return default

    try:
        result = float(match.group())
        return result if math.isfinite(result) else default
    except Exception:
        return default


def date_slug(date_value):
    months = [
        "ocak", "subat", "mart", "nisan",
        "mayis", "haziran", "temmuz", "agustos",
        "eylul", "ekim", "kasim", "aralik",
    ]

    return (
        f"{date_value.day}-"
        f"{months[date_value.month - 1]}-"
        f"{date_value.year}"
    )


def request_page(url, timeout=25):
    request = urllib.request.Request(
        url,
        headers=HEADERS
    )

    with urllib.request.urlopen(
        request,
        timeout=timeout
    ) as response:
        raw = response.read()

    for encoding in ("utf-8", "windows-1254", "iso-8859-9"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue

    return raw.decode("utf-8", errors="replace")


# ------------------------------------------------------------
# ESNEK HTML OKUYUCU
# ------------------------------------------------------------

class PageParser(HTMLParser):
    """
    HTML sayfasındaki tabloları başlık biçiminden bağımsız
    şekilde okur. th/td ve iç içe etiketleri destekler.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)

        self.tables = []
        self.page_text = []

        self.current_table = None
        self.current_row = None
        self.current_cell = None

        self.in_cell = False
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()

        if tag in ("script", "style", "noscript"):
            self.skip_depth += 1
            return

        if self.skip_depth:
            return

        if tag == "table":
            if self.current_table is None:
                self.current_table = []

        elif tag == "tr" and self.current_table is not None:
            self.current_row = []

        elif tag in ("td", "th") and self.current_row is not None:
            self.current_cell = []
            self.in_cell = True

        elif tag in ("br", "p", "div", "h1", "h2", "h3", "h4"):
            self.page_text.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()

        if tag in ("script", "style", "noscript"):
            if self.skip_depth:
                self.skip_depth -= 1
            return

        if self.skip_depth:
            return

        if tag in ("td", "th") and self.current_row is not None:
            value = clean_text(" ".join(self.current_cell or []))
            self.current_row.append(value)
            self.current_cell = None
            self.in_cell = False

        elif tag == "tr" and self.current_table is not None:
            if self.current_row:
                self.current_table.append(self.current_row)

            self.current_row = None

        elif tag == "table" and self.current_table is not None:
            if self.current_table:
                self.tables.append(self.current_table)

            self.current_table = None

    def handle_data(self, data):
        if self.skip_depth:
            return

        value = clean_text(data)

        if not value:
            return

        self.page_text.append(value)

        if self.in_cell and self.current_cell is not None:
            self.current_cell.append(value)


def parse_html(source):
    parser = PageParser()
    parser.feed(source)
    parser.close()

    return parser.tables, clean_text(
        " ".join(parser.page_text)
    )


# ------------------------------------------------------------
# TABLO BASLIK TANIMA
# ------------------------------------------------------------

HEADER_ALIASES = {
    "number": [
        "no", "numara", "at no", "sira",
    ],
    "horse": [
        "at ismi", "at", "isim", "adi",
        "at adi", "horse",
    ],
    "age": [
        "yas", "yas/cinsiyet",
    ],
    "weight": [
        "kilo", "agirlik",
    ],
    "jockey": [
        "jokey", "binici",
    ],
    "handicap": [
        "hp", "hnd", "hk", "handikap",
        "handikap puani",
    ],
    "form": [
        "son 6", "son6", "son 6 y.",
        "son kosular", "form",
    ],
    "days": [
        "kgs", "k.g.s", "kosu gun sayisi",
    ],
    "agf": [
        "agf",
    ],
}


def identify_headers(row):
    normalized = [normalize(cell) for cell in row]

    indexes = {}

    for field, aliases in HEADER_ALIASES.items():
        for index, cell in enumerate(normalized):
            if any(
                cell == normalize(alias)
                or normalize(alias) in cell
                for alias in aliases
            ):
                indexes[field] = index
                break

    return indexes


def is_horse_row(row, indexes):
    horse_index = indexes.get("horse")
    number_index = indexes.get("number")

    if horse_index is None or horse_index >= len(row):
        return False

    horse_name = clean_text(row[horse_index])

    if len(horse_name) < 2:
        return False

    if normalize(horse_name) in (
        "at", "at ismi", "isim", "horse"
    ):
        return False

    if number_index is not None and number_index < len(row):
        if number(row[number_index]) is None:
            return False

    return True


def extract_horses(tables):
    """
    Başlık satırı ilk satırda olmak zorunda değildir.
    İlk 5 satırda tanınan başlık aranır.
    """

    all_horses = []

    for table in tables:
        if len(table) < 2:
            continue

        header_position = None
        indexes = None

        for position, row in enumerate(table[:6]):
            found = identify_headers(row)

            if "horse" in found and (
                "number" in found or "weight" in found
            ):
                header_position = position
                indexes = found
                break

        if indexes is None:
            continue

        horses = []

        for row in table[header_position + 1:]:
            if not is_horse_row(row, indexes):
                continue

            def get(field):
                index = indexes.get(field)

                if index is None or index >= len(row):
                    return ""

                return clean_text(row[index])

            horse = {
                "number": number(get("number")),
                "name": get("horse"),
                "age": get("age"),
                "weight": number(get("weight")),
                "jockey": get("jockey"),
                "handicap": number(get("handicap")),
                "form": get("form"),
                "days": number(get("days")),
                "agf": number(get("agf")),
            }

            if horse["name"]:
                horses.append(horse)

        if horses:
            all_horses.append(horses)

    return all_horses


# ------------------------------------------------------------
# YARIS BILGISI
# ------------------------------------------------------------

def extract_race_conditions(page_text):
    text = clean_text(page_text)

    patterns = [
        r"((?:SATIŞ|SATIS|MAIDEN|HANDİKAP|HANDIKAP|"
        r"ŞARTLI|SARTLI|KV-\d+|GRUP\s*\d+)[^.;]{0,220}?"
        r"\d{3,4}\s*(?:m|metre)[^.;]{0,80}?"
        r"(?:Kum|Çim|Cim|Sentetik))",

        r"((?:\d+\s*ve\s*Yukarı|\d+\s*Yaşlı)"
        r"[^.;]{0,180}?"
        r"\d{3,4}\s*(?:m|metre)[^.;]{0,80}?"
        r"(?:Kum|Çim|Cim|Sentetik))",
    ]

    found = []

    for pattern in patterns:
        for match in re.finditer(
            pattern,
            text,
            flags=re.IGNORECASE
        ):
            value = clean_text(match.group(1))

            if value not in found:
                found.append(value)

    return found


def extract_distance(condition):
    match = re.search(
        r"(\d{3,4})\s*(?:m|metre)",
        normalize(condition)
    )

    return int(match.group(1)) if match else None


def extract_surface(condition):
    value = normalize(condition)

    if "sentetik" in value:
        return "Sentetik"

    if "kum" in value:
        return "Kum"

    if "cim" in value:
        return "Çim"

    return "Bilinmiyor"


def extract_gender(age_text, condition=""):
    """
    Cinsiyet yalnızca açık yaş kodlarından belirlenir.
    Belirsiz kodlar bilinmiyor olarak bırakılır.
    """

    value = normalize(age_text)

    if not value:
        return "Bilinmiyor"

    tokens = re.findall(
        r"\b\d+\s*y\s*[a-z]+\b",
        value
    )

    if not tokens:
        return "Bilinmiyor"

    genders = set()

    for token in tokens:
        compact = re.sub(r"\s+", "", token)

        if compact.endswith(("d",)):
            genders.add("Dişi")

        elif compact.endswith(("e",)):
            genders.add("Erkek")

    if len(genders) == 1:
        return list(genders)[0]

    return "Bilinmiyor"


def condition_type(condition):
    value = normalize(condition)

    if "maiden" in value:
        return "Maiden"

    if "handikap" in value:
        match = re.search(r"handikap\s*(\d+)", value)
        return (
            "Handikap " + match.group(1)
            if match else "Handikap"
        )

    if "satis" in value:
        return "Satış"

    if "sartli" in value:
        match = re.search(r"sartli\s*(\d+)", value)
        return (
            "Şartlı " + match.group(1)
            if match else "Şartlı"
        )

    if "kv-" in value:
        match = re.search(r"kv-\s*(\d+)", value)
        return "KV-" + match.group(1) if match else "KV"

    return "Diğer"


# ------------------------------------------------------------
# PROGRAM SAYFASI
# ------------------------------------------------------------

def fetch_track_program(track_name, track_slug, day):
    slug = date_slug(day)

    urls = [
        f"{BASE_URL}/{track_slug}/{slug}",
        f"{BASE_URL}/{track_slug}/{day.strftime('%d-%m-%Y')}",
    ]

    last_error = None

    for url in urls:
        try:
            source = request_page(url)
            tables, page_text = parse_html(source)
            horse_tables = extract_horses(tables)

            if horse_tables:
                conditions = extract_race_conditions(page_text)

                races = []

                for index, horses in enumerate(horse_tables):
                    condition = (
                        conditions[index]
                        if index < len(conditions)
                        else "Koşu şartı sayfadan okunamadı"
                    )

                    races.append({
                        "track": track_name,
                        "race_number": index + 1,
                        "condition": condition,
                        "race_type": condition_type(condition),
                        "distance": extract_distance(condition),
                        "surface": extract_surface(condition),
                        "horses": horses,
                    })

                return races, url, None

            last_error = (
                "Sayfa açıldı ancak tanınan at tablosu bulunamadı."
            )

        except Exception as error:
            last_error = f"{type(error).__name__}: {error}"

    return [], urls[0], last_error


# ------------------------------------------------------------
# FORM PUANI
# ------------------------------------------------------------

def form_score(form):
    if not form:
        return 45.0

    digits = re.findall(r"\d+", str(form))

    if not digits:
        return 45.0

    values = []

    for item in digits[-6:]:
        value = int(item)

        if value == 0:
            values.append(20)
        elif value <= 3:
            values.append(100 - (value - 1) * 15)
        elif value <= 6:
            values.append(65 - (value - 4) * 10)
        else:
            values.append(max(10, 35 - (value - 7) * 5))

    if not values:
        return 45.0

    # Son yarışlara biraz daha fazla ağırlık.
    weights = list(range(1, len(values) + 1))

    return sum(
        value * weight
        for value, weight in zip(values, weights)
    ) / sum(weights)


def handicap_score(value, all_values):
    if value is None or not all_values:
        return 45.0

    valid = [x for x in all_values if x is not None]

    if not valid:
        return 45.0

    low = min(valid)
    high = max(valid)

    if high == low:
        return 65.0

    return 40 + ((value - low) / (high - low)) * 60


def weight_score(weight, all_weights):
    if weight is None or not all_weights:
        return 50.0

    valid = [x for x in all_weights if x is not None]

    if not valid:
        return 50.0

    average = sum(valid) / len(valid)
    difference = weight - average

    return max(20, min(90, 65 - difference * 5))


def calculate_horse_scores(race):
    horses = race["horses"]

    handicaps = [
        horse["handicap"]
        for horse in horses
        if horse["handicap"] is not None
    ]

    weights = [
        horse["weight"]
        for horse in horses
        if horse["weight"] is not None
    ]

    for horse in horses:
        form = form_score(horse["form"])

        hp = handicap_score(
            horse["handicap"],
            handicaps
        )

        kilo = weight_score(
            horse["weight"],
            weights
        )

        components = [
            (form, 0.55, horse["form"] != ""),
            (hp, 0.35, horse["handicap"] is not None),
            (kilo, 0.10, horse["weight"] is not None),
        ]

        active_weight = sum(
            weight
            for _, weight, available in components
            if available
        )

        if active_weight <= 0:
            score = 45.0
        else:
            score = sum(
                value * weight
                for value, weight, available in components
                if available
            ) / active_weight

        horse["form_score"] = round(form, 1)
        horse["handicap_score"] = round(hp, 1)
        horse["weight_score"] = round(kilo, 1)
        horse["score"] = round(score, 1)

    race["horses"].sort(
        key=lambda item: item["score"],
        reverse=True
    )


# ------------------------------------------------------------
# GECMIS VERI KONTROLU
# ------------------------------------------------------------

def history_match_key(race):
    return {
        "track": race["track"],
        "race_number": race["race_number"],
        "race_type": race["race_type"],
        "condition": normalize(race["condition"]),
        "distance": race["distance"],
        "surface": race["surface"],
    }


def history_gender_match(current_horse, historical_horse):
    current_gender = extract_gender(
        current_horse.get("age", "")
    )

    historical_gender = extract_gender(
        historical_horse.get("age", "")
    )

    if current_gender == "Bilinmiyor":
        return False

    return current_gender == historical_gender


def load_history_cache():
    if not os.path.exists(STATE_FILE):
        return {}

    try:
        with open(
            STATE_FILE,
            "r",
            encoding="utf-8"
        ) as file:
            data = json.load(file)

        return data if isinstance(data, dict) else {}

    except Exception:
        return {}


def save_history_cache(data):
    temporary = STATE_FILE + ".tmp"

    with open(
        temporary,
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            data,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temporary, STATE_FILE)


def historical_analysis(race):
    """
    Tarihsel karşılaştırma için aynı hipodrom, koşu numarası,
    yarış şartı, pist, mesafe ve cinsiyet zorunludur.

    Kaynakta doğrulanmış geçmiş sonuç verisi bulunmadığında
    geçmiş puanı uydurulmaz.
    """

    return {
        "available": False,
        "sample_count": 0,
        "message": (
            "Bu koşuyla birebir eşleşen doğrulanmış "
            "5 yıllık geçmiş sonuç verisi alınamadı."
        ),
    }


# ------------------------------------------------------------
# TAHMIN
# ------------------------------------------------------------

def analyze_race(race):
    calculate_horse_scores(race)

    race["history"] = historical_analysis(race)

    for horse in race["horses"]:
        horse["historical_score"] = None

    race["top_horses"] = race["horses"][
        :MAX_HORSES_PER_RACE
    ]

    return race


# ------------------------------------------------------------
# ALTILI GANYAN
# ------------------------------------------------------------

def build_alt sin(races):
    pass
