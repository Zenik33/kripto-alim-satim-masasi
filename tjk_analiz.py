
# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZI v1.0
# GUNLUK PROGRAM | FORM | HP | KILO | JOKEY | GALOP
# 7 HIPODROM | ORNEK ALTILI | SIRALI IKILI
# TELEGRAM RAPORU | GERCEK BAHIS YOK
# ============================================================

import os
import re
import sys
import json
import time
import logging
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

# ============================================================
# AYARLAR
# ============================================================

VERSION = "1.0"

BASE_URL = "https://tjkbulten.com/"

TRACKS = [
    "ADANA",
    "ANKARA",
    "ANTALYA",
    "BURSA",
    "ISTANBUL",
    "IZMIR",
    "KOCAELI"
]

EXCLUDED_TRACKS = [
    "DIYARBAKIR",
    "ELAZIG",
    "SANLIURFA"
]

FORM_WEIGHT = 45
HP_WEIGHT = 25
WEIGHT_WEIGHT = 10
GALOP_WEIGHT = 20
JOCKEY_WEIGHT = 10

STARTING_BUDGET = 100.0
UNIT_PRICE = 1.25

MAX_COMBINATIONS = int(STARTING_BUDGET / UNIT_PRICE)

REQUEST_TIMEOUT = 35
MAX_RETRIES = 3

STATE_FILE = "tjk_state.json"

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8"
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

session = requests.Session()
session.headers.update(HEADERS)


# ============================================================
# GENEL YARDIMCILAR
# ============================================================

def normalize(value):
    value = str(value or "").strip().upper()

    replacements = {
        "Ç": "C",
        "Ğ": "G",
        "İ": "I",
        "İ": "I",
        "Ö": "O",
        "Ş": "S",
        "Ü": "U"
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    value = unicodedata.normalize("NFKD", value)

    value = "".join(
        c for c in value
        if not unicodedata.combining(c)
    )

    return re.sub(r"\s+", " ", value).strip()


def clean_text(value):
    return re.sub(
        r"\s+",
        " ",
        str(value or "")
    ).strip()


def safe_float(value):
    if value is None:
        return None

    value = str(value).strip()
    value = value.replace(",", ".")

    match = re.search(r"-?\d+(?:\.\d+)?", value)

    if not match:
        return None

    try:
        return float(match.group())
    except Exception:
        return None


def safe_int(value):
    number = safe_float(value)

    if number is None:
        return None

    return int(number)


def now_text():
    return datetime.now(
        ZoneInfo("Europe/Istanbul")
    ).strftime("%d.%m.%Y %H:%M")


def load_state():
    if not os.path.exists(STATE_FILE):
        return {}

    try:
        with open(
            STATE_FILE,
            "r",
            encoding="utf-8"
        ) as file:
            return json.load(file)

    except Exception:
        return {}


def save_state(data):
    temp_file = STATE_FILE + ".tmp"

    with open(
        temp_file,
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            data,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temp_file, STATE_FILE)


# ============================================================
# TELEGRAM
# ============================================================

def telegram_send(message):

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        logging.error(
            "Telegram token veya chat ID eksik."
        )
        return False

    url = (
        "https://api.telegram.org/bot"
        + TELEGRAM_TOKEN
        + "/sendMessage"
    )

    chunks = []

    while len(message) > 3900:
        split_at = message.rfind("\n", 0, 3900)

        if split_at < 1000:
            split_at = 3900

        chunks.append(message[:split_at])
        message = message[split_at:]

    chunks.append(message)

    success = True

    for chunk in chunks:

        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": chunk,
            "disable_web_page_preview": True
        }

        for attempt in range(MAX_RETRIES):

            try:
                response = requests.post(
                    url,
                    json=payload,
                    timeout=REQUEST_TIMEOUT
                )

                if response.status_code == 200:
                    break

                logging.error(
                    "Telegram HTTP %s: %s",
                    response.status_code,
                    response.text[:500]
                )

            except Exception as error:
                logging.error(
                    "Telegram hatasi: %s",
                    error
                )

            time.sleep(2)

        else:
            success = False

    return success


# ============================================================
# PROGRAM VERISINI AL
# ============================================================

def fetch_program():

    last_error = None

    for attempt in range(1, MAX_RETRIES + 1):

        try:
            logging.info(
                "Program indiriliyor. Deneme: %s",
                attempt
            )

            response = session.get(
                BASE_URL,
                timeout=REQUEST_TIMEOUT
            )

            response.raise_for_status()

            if len(response.content) < 5000:
                raise ValueError(
                    "Program sayfasi beklenenden kucuk."
                )

            soup = BeautifulSoup(
                response.content,
                "html.parser"
            )

            title = clean_text(
                soup.title.get_text()
                if soup.title else ""
            )

            logging.info(
                "Sayfa alindi: %s",
                title
            )

            return soup

        except Exception as error:

            last_error = error

            logging.exception(
                "Program indirme hatasi."
            )

            time.sleep(3)

    raise RuntimeError(
        "Program indirilemedi: " + str(last_error)
    )


# ============================================================
# HIPODROM TESPITI
# ============================================================

def detect_track(text):

    normalized = normalize(text)

    for excluded in EXCLUDED_TRACKS:

        if excluded in normalized:
            return None

    aliases = {
        "ISTANBUL": ["ISTANBUL", "VELIEFENDI"],
        "IZMIR": ["IZMIR", "SIRINYER"],
        "KOCAELI": ["KOCAELI", "KARTEPE"],
        "ADANA": ["ADANA", "YESILOBA"],
        "ANKARA": ["ANKARA", "75. YIL"],
        "ANTALYA": ["ANTALYA"],
        "BURSA": ["BURSA", "OSMANGAZI"]
    }

    for track, names in aliases.items():

        if any(name in normalized for name in names):
            return track

    return None


def get_track_from_table(table):

    headings = table.find_all_previous(
        ["h1", "h2", "h3", "h4"],
        limit=12
    )

    for heading in headings:

        track = detect_track(
            heading.get_text(" ", strip=True)
        )

        if track:
            return track

    previous_text = table.find_previous(
        string=re.compile(
            r"Adana|Ankara|Antalya|Bursa|İstanbul|İzmir|Kocaeli",
            re.I
        )
    )

    if previous_text:

        track = detect_track(
            str(previous_text)
        )

        if track:
            return track

    return None


# ============================================================
# TABLO BASLIKLARI
# ============================================================

def find_column(headers, alternatives):

    normalized_headers = [
        normalize(header)
        for header in headers
    ]

    for alternative in alternatives:

        alternative = normalize(alternative)

        for index, header in enumerate(normalized_headers):

            if header == alternative:
                return index

    return None


def parse_horse_table(table):

    rows = table.find_all("tr")

    if len(rows) < 2:
        return []

    header_row = None
    headers = []

    for row in rows[:4]:

        cells = row.find_all(
            ["th", "td"],
            recursive=False
        )

        values = [
            clean_text(cell.get_text(" ", strip=True))
            for cell in cells
        ]

        normalized = normalize(" ".join(values))

        if (
            ("NO" in normalized or "AT" in normalized)
            and ("HND" in normalized or "SON 6" in normalized)
        ):
            header_row = row
            headers = values
            break

    if not header_row:
        return []

    columns = {
        "number": find_column(
            headers,
            ["No", "At No", "Numara"]
        ),
        "name": find_column(
            headers,
            ["At Ismi", "At", "Safkan"]
        ),
        "age": find_column(
            headers,
            ["Yas", "Yas Grubu"]
        ),
        "weight": find_column(
            headers,
            ["Kilo", "Agirlik"]
        ),
        "jockey": find_column(
            headers,
            ["Jokey", "Binici"]
        ),
        "form": find_column(
            headers,
            ["Son 6", "Son6", "Form"]
        ),
        "hp": find_column(
            headers,
            ["Hnd", "HP", "Handikap"]
        ),
        "agf": find_column(
            headers,
            ["AGF"]
        ),
        "kgs": find_column(
            headers,
            ["KGS"]
        )
    }

    if (
        columns["number"] is None
        or columns["name"] is None
    ):
        return []

    horses = []

    header_index = rows.index(header_row)

    for row in rows[header_index + 1:]:

        cells = row.find_all(
            ["td", "th"],
            recursive=False
        )

        values = [
            clean_text(cell.get_text(" ", strip=True))
            for cell in cells
        ]

        if len(values) < len(headers):
            continue

        def get_value(key):

            index = columns.get(key)

            if index is None or index >= len(values):
                return ""

            return values[index]

        number = safe_int(
            get_value("number")
        )

        name = get_value("name")

        if (
            number is None
            or number < 1
            or number > 30
            or not name
        ):
            continue

        horse = {
            "number": number,
            "name": name,
            "age": get_value("age"),
            "weight": safe_float(
                get_value("weight")
            ),
            "jockey": get_value("jockey"),
            "form": get_value("form"),
            "hp": safe_float(
                get_value("hp")
            ),
            "agf": safe_float(
                get_value("agf")
            ),
            "kgs": safe_int(
                get_value("kgs")
            ),
            "galop": None,
            "jockey_score": None
        }

        horses.append(horse)

    return horses


# ============================================================
# KOSU BILGILERI
# ============================================================

def get_race_info(table, race_number):

    heading = table.find_previous(
        ["h2", "h3", "h4"]
    )

    heading_text = (
        clean_text(heading.get_text(" ", strip=True))
        if heading else ""
    )

    context_parts = []

    current = table

    for _ in range(5):

        current = current.find_previous(
            ["p", "div", "h2", "h3", "h4"]
        )

        if current is None:
            break

        text = clean_text(
            current.get_text(" ", strip=True)
        )

        if text and len(text) < 1000:
            context_parts.append(text)

    context = " ".join(
        reversed(context_parts)
    )

    full_text = normalize(
        heading_text + " " + context
    )

    distance_match = re.search(
        r"(\d{3,4})\s*M",
        full_text
    )

    distance = (
        int(distance_match.group(1))
        if distance_match else None
    )

    if "SENTETIK" in full_text:
        surface = "Sentetik"
    elif "CIM" in full_text:
        surface = "Çim"
    elif "KUM" in full_text:
        surface = "Kum"
    else:
        surface = "Belirtilmedi"

    return {
        "number": race_number,
        "heading": heading_text,
        "distance": distance,
        "surface": surface
    }


# ============================================================
# GUNLUK YARISLARI PARSE ET
# ============================================================

def parse_program(soup):

    races = []
    race_counts = {}

    tables = soup.find_all("table")

    for table in tables:

        track = get_track_from_table(table)

        if not track:
            continue

        if track not in TRACKS:
            continue

        horses = parse_horse_table(table)

        if not horses:
            continue

        race_counts[track] = (
            race_counts.get(track, 0) + 1
        )

        race_number = race_counts[track]

        info = get_race_info(
            table,
            race_number
        )

        race = {
            "track": track,
            "number": race_number,
            "distance": info["distance"],
            "surface": info["surface"],
            "heading": info["heading"],
            "horses": horses
        }

        races.append(race)

    return races


# ============================================================
# FORM PUANLAMASI
# ============================================================

FORM_POINTS = {
    1: 100,
    2: 88,
    3: 76,
    4: 64,
    5: 52,
    6: 40,
    7: 28,
    8: 18,
    9: 8,
    0: 3
}


def calculate_form_score(form):

    if not form:
        return None

    numbers = re.findall(
        r"(?<!\d)\d{1,2}(?!\d)",
        str(form)
    )

    if not numbers:
        return None

    results = []

    for number in numbers[-6:]:

        position = int(number)

        if position > 9:
            points = 0
        else:
            points = FORM_POINTS.get(
                position,
                3
            )

        results.append(points)

    if not results:
        return None

    # Son yarış daha yüksek ağırlık alır.
    weights = list(
        range(1, len(results) + 1)
    )

    total_weight = sum(weights)

    score = sum(
        point * weight
        for point, weight in zip(
            results,
            weights
        )
    ) / total_weight

    return round(score, 2)


# ============================================================
# HP PUANLAMA
# ============================================================

def calculate_hp_scores(horses):

    values = [
        horse["hp"]
        for horse in horses
        if horse["hp"] is not None
    ]

    if not values:
        return

    minimum = min(values)
    maximum = max(values)

    for horse in horses:

        hp = horse["hp"]

        if hp is None:
            horse["hp_score"] = None
            continue

        if maximum == minimum:
            horse["hp_score"] = 75
        else:
            horse["hp_score"] = round(
                50 + (
                    (hp - minimum)
                    / (maximum - minimum)
                ) * 50,
                2
            )


# ============================================================
# KILO PUANLAMA
# ============================================================

def calculate_weight_scores(horses):

    values = [
        horse["weight"]
        for horse in horses
        if horse["weight"] is not None
    ]

    if not values:
        return

    minimum = min(values)
    maximum = max(values)

    for horse in horses:

        weight = horse["weight"]

        if weight is None:
            horse["weight_score"] = None
            continue

        if maximum == minimum:
            horse["weight_score"] = 75
        else:
            horse["weight_score"] = round(
                100 - (
                    (weight - minimum)
                    / (maximum - minimum)
                ) * 40,
                2
            )


# ============================================================
# JOKEY VE GALOP PUANLARI
# ============================================================

def calculate_extra_scores(horses):

    for horse in horses:

        # Jokey istatistikleri dogrulanmis veri
        # olmadan puanlanmaz.
        horse["jockey_score"] = None

        # Galop derecesi elde edilmediyse
        # tahmini galop puani uretilmez.
        horse["galop_score"] = None


# ============================================================
# BIRLESIK PUANLAMA
# ============================================================

def calculate_total_score(horse):

    components = [
        (horse.get("form_score"), FORM_WEIGHT),
        (horse.get("hp_score"), HP_WEIGHT),
        (horse.get("weight_score"), WEIGHT_WEIGHT),
        (horse.get("galop_score"), GALOP_WEIGHT),
        (horse.get("jockey_score"), JOCKEY_WEIGHT)
    ]

    available = [
        (score, weight)
        for score, weight in components
        if score is not None
    ]

    if not available:
        return 0

    total_weight = sum(
        weight for _, weight in available
    )

    if total_weight <= 0:
        return 0

    score = sum(
        value * weight
        for value, weight in available
    ) / total_weight

    return round(score, 2)


def analyze_race(race):

    horses = race["horses"]

    calculate_hp_scores(horses)
    calculate_weight_scores(horses)
    calculate_extra_scores(horses)

    for horse in horses:

        horse["form_score"] = (
            calculate_form_score(
                horse["form"]
            )
        )

        horse["score"] = calculate_total_score(
            horse
        )

        horse["data_count"] = sum(
            1
            for key in [
                "form_score",
                "hp_score",
                "weight_score"
            ]
            if horse.get(key) is not None
        )

    horses.sort(
        key=lambda item: (
            item["score"],
            item["data_count"],
            item["number"]
        ),
        reverse=True
    )

    for index, horse in enumerate(horses):

        if index == 0:
            horse["category"] = "EN GUCLU ADAY"
        elif index == 1:
            horse["category"] = "GUCLU RAKIP"
        elif index == 2:
            horse["category"] = "ALTERNATIF"
        elif (
            horse["score"] >= 60
            and horse["data_count"] >= 2
        ):
            horse["category"] = "SURPRIZ ADAY"
        else:
            horse["category"] = "DIGER"

    return race


# ============================================================
# ALTILI GANYAN KUPONU
# ============================================================

def create_six_race_coupon(races):

    if len(races) < 6:
        return None

    selected_races = races[:6]

    selections = []

    for race in selected_races:

        horses = race["horses"]

        if not horses:
            return None

        selections.append([
            horses[0]
        ])

    # Once tek atli temel kupon.
    combinations = 1

    # En guclu aday ile ikinci aday arasindaki
    # farki kucuk olan ayaklara oncelik ver.
    priorities = []

    for index, race in enumerate(selected_races):

        horses = race["horses"]

        if len(horses) < 2:
            continue

        gap = (
            horses[0]["score"]
            - horses[1]["score"]
        )

        priorities.append(
            (gap, index)
        )

    priorities.sort()

    for _, index in priorities:

        if len(selections[index]) >= 5:
            continue

        current_count = combinations

        new_combinations = (
            current_count
            * 2
        )

        if new_combinations > MAX_COMBINATIONS:
            continue

        second = selected_races[index]["horses"][1]

        selections[index].append(second)

        combinations = new_combinations

    amount = combinations * UNIT_PRICE

    return {
        "races": selected_races,
        "selections": selections,
        "combinations": combinations,
        "amount": round(amount, 2)
    }


# ============================================================
# SIRALI IKILI
# ============================================================

def find_best_ordered_pair(races):

    candidates = []

    for race in races:

        horses = race["horses"]

        if len(horses) < 2:
            continue

        first = horses[0]
        second = horses[1]

        confidence = (
            first["score"] * 0.60
            + second["score"] * 0.40
        )

        candidates.append({
            "race": race,
            "first": first,
            "second": second,
            "confidence": confidence
        })

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: item["confidence"],
        reverse=True
    )

    return candidates[0]


# ============================================================
# RAPOR OLUSTUR
# ============================================================

def build_report(races):

    lines = []

    lines.append(
        "🏇 TJK AT YARISI ANALIZI v" + VERSION
    )

    lines.append(
        "Tarih: " + now_text()
    )

    lines.append(
        "Kaynak: tjkbulten.com"
    )

    lines.append(
        "Analiz edilen hipodrom: "
        + str(len(set(r["track"] for r in races)))
    )

    lines.append(
        "Toplam kosu: " + str(len(races))
    )

    lines.append(
        "Toplam at: "
        + str(sum(len(r["horses"]) for r in races))
    )

    lines.append("")

    lines.append(
        "PUANLAMA: Form %45 | HP %25 | Kilo %10"
    )

    lines.append(
        "Galop %20 ve jokey %10: Dogrulanmis "
        "istatistik bulunmadiginda puana katilmaz."
    )

    lines.append(
        "Eksik veriler mevcut agirliklar "
        "yeniden dagitilarak hesaplanir."
    )

    lines.append(
        "Puanlar kazanma olasiligi degildir."
    )

    lines.append(
        "Gercek bahis oynanmaz."
    )

    lines.append("")
    lines.append("━━━━━━━━━━━━━━━━━━")

    for race in races:

        lines.append("")

        lines.append(
            "🏁 "
            + race["track"]
            + " - "
            + str(race["number"])
            + ". KOSU"
        )

        lines.append(
            "Mesafe: "
            + (
                str(race["distance"]) + " m"
                if race["distance"]
                else "Belirtilmedi"
            )
            + " | Pist: "
            + race["surface"]
        )

        lines.append(
            "At sayisi: "
            + str(len(race["horses"]))
        )

        lines.append("")

        for index, horse in enumerate(
            race["horses"][:5],
            start=1
        ):

            lines.append(
                str(index)
                + ". "
                + str(horse["number"])
                + " - "
                + horse["name"]
            )

            lines.append(
                "   Puan: "
                + str(horse["score"])
                + " | HP: "
                + (
                    str(horse["hp"])
                    if horse["hp"] is not None
                    else "-"
                )
                + " | Kilo: "
                + (
                    str(horse["weight"])
                    if horse["weight"] is not None
                    else "-"
                )
            )

            lines.append(
                "   Jokey: "
                + (horse["jockey"] or "-")
            )

            lines.append(
                "   Son 6: "
                + (horse["form"] or "-")
            )

            lines.append(
                "   Durum: "
                + horse["category"]
            )

        surprises = [
            horse
            for horse in race["horses"]
            if horse["category"] == "SURPRIZ ADAY"
        ]

        if surprises:

            lines.append(
                "🎯 Surpriz aday: "
                + ", ".join(
                    str(h["number"])
                    + " "
                    + h["name"]
                    for h in surprises[:2]
                )
            )

        lines.append(
            "━━━━━━━━━━━━━━━━━━"
        )

    # ALTILI
    coupon = create_six_race_coupon(races)

    lines.append("")
    lines.append("🎟 100 TL ORNEK ALTILI GANYAN")

    if coupon:

        for index, (
            race,
            selected
        ) in enumerate(
            zip(
                coupon["races"],
                coupon["selections"]
            ),
            start=1
        ):

            numbers = " - ".join(
                str(horse["number"])
                for horse in selected
            )

            lines.append(
                str(index)
                + ". Ayak ("
                + race["track"]
                + " "
                + str(race["number"])
                + ". kosu): "
                + numbers
            )

        lines.append("")

        lines.append(
            "Kombinasyon: "
            + str(coupon["combinations"])
        )

        lines.append(
            "Birim: "
            + str(UNIT_PRICE)
            + " TL"
        )

        lines.append(
            "Ornek tutar: "
            + str(coupon["amount"])
            + " TL"
        )

        lines.append(
            "Kullanilmayan butce: "
            + str(round(
                STARTING_BUDGET - coupon["amount"],
                2
            ))
            + " TL"
        )

    else:

        lines.append(
            "Yeterli kosu verisi bulunmadigi "
            "icin altılı olusturulamadi."
        )

    # SIRALI IKILI
    pair = find_best_ordered_pair(races)

    lines.append("")
    lines.append("🥇 EN GUCLU SIRALI IKILI")

    if pair:

        lines.append(
            pair["race"]["track"]
            + " - "
            + str(pair["race"]["number"])
            + ". kosu"
        )

        lines.append(
            "1. "
            + str(pair["first"]["number"])
            + " - "
            + pair["first"]["name"]
        )

        lines.append(
            "2. "
            + str(pair["second"]["number"])
            + " - "
            + pair["second"]["name"]
        )

        if len(pair["race"]["horses"]) >= 3:

            alternative = pair["race"]["horses"][2]

            lines.append(
                "Alternatif: "
                + str(alternative["number"])
                + " - "
                + alternative["name"]
            )

    else:

        lines.append(
            "Yeterli veri bulunamadi."
        )

    lines.append("")
    lines.append(
        "UYARI: Bu rapor istatistiksel "
        "degerlendirmedir. Kazanma garantisi "
        "veya kesin tahmin icermez."
    )

    return "\n".join(lines)


# ============================================================
# ANA PROGRAM
# ============================================================

def main():

    logging.info(
        "TJK analiz botu baslatildi."
    )

    try:

        soup = fetch_program()

        races = parse_program(soup)

        if not races:

            error_message = (
                "⚠️ TJK ANALIZ UYARISI\n\n"
                "Program sayfasi acildi ancak "
                "desteklenen hipodromlarda "
                "kosu tabloları okunamadi.\n\n"
                "Yanlis tahmin uretilmedi.\n"
                "Sayfa yapisi kontrol edilmeli."
            )

            telegram_send(error_message)

            raise RuntimeError(
                "Okunabilir kosu tablosu bulunamadi."
            )

        for race in races:
            analyze_race(race)

        report = build_report(races)

        sent = telegram_send(report)

        if not sent:
            raise RuntimeError(
                "Telegram raporu gonderilemedi."
            )

        state = load_state()

        state["last_run"] = now_text()
        state["version"] = VERSION
        state["race_count"] = len(races)
        state["horse_count"] = sum(
            len(race["horses"])
            for race in races
        )
        state["tracks"] = sorted(
            list(
                set(
                    race["track"]
                    for race in races
                )
            )
        )

        state["last_report"] = report

        save_state(state)

        logging.info(
            "Analiz basariyla tamamlandi."
        )

    except Exception as error:

        logging.exception(
            "TJK analiz sistemi hata verdi."
        )

        if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:

            telegram_send(
                "⚠️ TJK ANALIZ BOTU HATASI\n\n"
                + str(error)[:2500]
                + "\n\nYanlis tahmin uretilmedi."
            )

        sys.exit(1)


if __name__ == "__main__":
    main()
