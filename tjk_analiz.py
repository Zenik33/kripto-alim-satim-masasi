
# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZI v1.1
# COKLU HIPODROM TARAMASI
# TEMIZ AT ISMI OKUMA
# VERI KALITESI KONTROLU
# 100 TL ORNEK ALTILI GANYAN
# TEK EN GUCLU SIRALI IKILI
# GERCEK BAHIS YAPMAZ
# ============================================================

import os
import re
import json
import time
import unicodedata
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup


VERSION = "1.1"

BASE_URL = "https://tjkbulten.com/"
STATE_FILE = "tjk_state.json"

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

TRACKS = {
    "ADANA": ["ADANA", "YESILOBA"],
    "ANKARA": ["ANKARA", "75 YIL"],
    "ANTALYA": ["ANTALYA"],
    "BURSA": ["BURSA", "OSMANGAZI"],
    "ISTANBUL": ["ISTANBUL", "VELIEFENDI"],
    "IZMIR": ["IZMIR", "SIRINYER"],
    "KOCAELI": ["KOCAELI", "KARTEPE"],
}

EXCLUDED_TRACKS = [
    "DIYARBAKIR",
    "ELAZIG",
    "SANLIURFA",
]

TOTAL_BUDGET = 100.0
UNIT_PRICE = 1.25
MAX_COMBINATIONS = int(TOTAL_BUDGET / UNIT_PRICE)

FORM_WEIGHT = 55
HP_WEIGHT = 35
WEIGHT_WEIGHT = 10

REQUEST_TIMEOUT = 25
MAX_TELEGRAM_LENGTH = 3900

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}


# ------------------------------------------------------------
# GENEL YARDIMCILAR
# ------------------------------------------------------------

def normalize(value):
    value = str(value or "").strip().upper()

    replacements = {
        "İ": "I",
        "İ": "I",
        "Ş": "S",
        "Ğ": "G",
        "Ü": "U",
        "Ö": "O",
        "Ç": "C",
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
    return re.sub(r"\s+", " ", str(value or "")).strip()


def safe_float(value):
    if value is None:
        return None

    value = str(value).strip()
    if not value or value in ("-", "--", "---", "—"):
        return None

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

    try:
        return int(number)
    except Exception:
        return None


def load_state():
    if not os.path.exists(STATE_FILE):
        return {
            "version": VERSION,
            "last_run": None,
            "runs": 0,
            "last_races": 0,
            "last_horses": 0,
        }

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)

        if not isinstance(data, dict):
            raise ValueError("Durum dosyasi sozluk degil")

        return data

    except Exception:
        return {
            "version": VERSION,
            "last_run": None,
            "runs": 0,
            "last_races": 0,
            "last_horses": 0,
        }


def save_state(state):
    temp_file = STATE_FILE + ".tmp"

    with open(temp_file, "w", encoding="utf-8") as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2,
        )

    os.replace(temp_file, STATE_FILE)


# ------------------------------------------------------------
# TELEGRAM
# ------------------------------------------------------------

def telegram_send(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram bilgileri bulunamadi.")
        print(message)
        return False

    url = (
        "https://api.telegram.org/bot"
        + TELEGRAM_TOKEN
        + "/sendMessage"
    )

    chunks = []

    while len(message) > MAX_TELEGRAM_LENGTH:
        split_at = message.rfind(
            "\n",
            0,
            MAX_TELEGRAM_LENGTH,
        )

        if split_at < 500:
            split_at = MAX_TELEGRAM_LENGTH

        chunks.append(message[:split_at])
        message = message[split_at:].lstrip()

    if message:
        chunks.append(message)

    success = True

    for chunk in chunks:
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": chunk,
            "disable_web_page_preview": True,
        }

        try:
            response = requests.post(
                url,
                json=payload,
                timeout=20,
            )

            if response.status_code != 200:
                print("Telegram hatasi:", response.text)
                success = False

            time.sleep(0.5)

        except Exception as error:
            print("Telegram gonderim hatasi:", error)
            success = False

    return success


# ------------------------------------------------------------
# HIPODROM TANIMA
# ------------------------------------------------------------

def detect_track(text):
    normalized = normalize(text)

    for track, aliases in TRACKS.items():
        for alias in aliases:
            if normalize(alias) in normalized:
                return track

    for excluded in EXCLUDED_TRACKS:
        if normalize(excluded) in normalized:
            return "EXCLUDED"

    return None


def track_from_url(url):
    path = normalize(urlparse(url).path)

    for track, aliases in TRACKS.items():
        if normalize(track.lower()) in path:
            return track

        for alias in aliases:
            alias_path = normalize(alias.lower()).replace(" ", "-")

            if alias_path and alias_path in path:
                return track

    return None


# ------------------------------------------------------------
# SAYFA INDIRME VE HIPODROM LINKLERI
# ------------------------------------------------------------

def fetch_page(url):
    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=REQUEST_TIMEOUT,
        )

        response.raise_for_status()

        response.encoding = response.apparent_encoding or "utf-8"

        return BeautifulSoup(
            response.text,
            "html.parser",
        )

    except Exception as error:
        print("Sayfa indirilemedi:", url, error)
        return None


def discover_track_pages(home_soup):
    pages = {
        "ADANA": BASE_URL,
    }

    for link in home_soup.find_all("a", href=True):
        href = urljoin(BASE_URL, link.get("href", ""))

        parsed = urlparse(href)
        base_parsed = urlparse(BASE_URL)

        if parsed.netloc != base_parsed.netloc:
            continue

        text = clean_text(link.get_text(" ", strip=True))
        combined = text + " " + parsed.path

        track = detect_track(combined)

        if track and track != "EXCLUDED":
            if track not in pages:
                pages[track] = href

    return pages


# ------------------------------------------------------------
# TABLO BASLIKLARI
# ------------------------------------------------------------

COLUMN_ALIASES = {
    "number": [
        "NO",
        "SIRA",
        "AT NO",
        "NUMARA",
    ],
    "name": [
        "AT ISMI",
        "AT ADI",
        "AT",
        "ISIM",
        "ADI",
    ],
    "age": [
        "YAS",
        "YAS GR",
        "YAS GRUBU",
    ],
    "weight": [
        "KILO",
        "KG",
        "SIKLET",
    ],
    "jockey": [
        "JOKEY",
        "JOKEYI",
        "BINICI",
    ],
    "form": [
        "SON 6",
        "SON6",
        "FORM",
        "SONUC",
    ],
    "hp": [
        "HND",
        "HP",
        "HANDIKAP",
        "HANDIKAP PUANI",
    ],
    "agf": [
        "AGF",
    ],
    "kgs": [
        "KGS",
    ],
}


def identify_header(row):
    cells = row.find_all(["th", "td"], recursive=False)

    if not cells:
        return None

    labels = [
        normalize(cell.get_text(" ", strip=True))
        for cell in cells
    ]

    found = {}

    for key, aliases in COLUMN_ALIASES.items():
        for index, label in enumerate(labels):
            for alias in aliases:
                if label == normalize(alias):
                    found[key] = index
                    break

            if key in found:
                break

    if "name" in found and (
        "number" in found or "form" in found or "hp" in found
    ):
        return found

    return None


def get_cell_text(cells, column_map, key):
    index = column_map.get(key)

    if index is None or index >= len(cells):
        return ""

    return clean_text(cells[index].get_text(" ", strip=True))


# ------------------------------------------------------------
# AT ISMI TEMIZLEME
# ------------------------------------------------------------

def get_clean_horse_name(cell):
    if cell is None:
        return ""

    # Önce at ismi hücresindeki ilk bağlantının metnini kullan.
    first_link = cell.find("a")

    if first_link:
        name = clean_text(
            first_link.get_text(" ", strip=True)
        )
    else:
        name = clean_text(
            cell.get_text(" ", strip=True)
        )

    # Satış bedeli, soy bilgisi ve ek açıklamaları temizle.
    stop_patterns = [
        r"₺",
        r"TL\b",
        r"SATIS BEDELI",
        r"SATIŞ BEDELİ",
        r"SAHIBI",
        r"SAHİBİ",
        r"ANTRENOR",
        r"ANTRENÖR",
        r"TURBO\s*[-–]",
        r"TAKI",
        r"EKIPMAN",
    ]

    for pattern in stop_patterns:
        match = re.search(
            pattern,
            name,
            flags=re.IGNORECASE,
        )

        if match:
            name = name[:match.start()].strip()

    name = re.sub(r"\s+", " ", name).strip(" -–|")

    return name[:70]


# ------------------------------------------------------------
# FORM VE PUANLAMA
# ------------------------------------------------------------

def parse_form(value):
    value = normalize(value)

    if not value or value in ("-", "--", "---", "------"):
        return None

    digits = re.findall(r"[0-9]", value)

    if not digits:
        return None

    points = {
        "1": 100,
        "2": 88,
        "3": 76,
        "4": 64,
        "5": 52,
        "6": 40,
        "7": 28,
        "8": 16,
        "9": 8,
        "0": 3,
    }

    values = [
        points[digit]
        for digit in digits[-6:]
    ]

    if not values:
        return None

    # Sağ taraftaki son yarış sonuçlarına daha fazla ağırlık.
    weights = list(range(1, len(values) + 1))

    total = sum(
        value * weight
        for value, weight in zip(values, weights)
    )

    return round(total / sum(weights), 2)


def normalize_hp_scores(horses):
    valid = [
        horse["hp"]
        for horse in horses
        if horse.get("hp") is not None
    ]

    if not valid:
        return

    minimum = min(valid)
    maximum = max(valid)

    for horse in horses:
        hp = horse.get("hp")

        if hp is None:
            horse["hp_score"] = None

        elif maximum == minimum:
            horse["hp_score"] = 75.0

        else:
            horse["hp_score"] = round(
                50 + (
                    (hp - minimum) /
                    (maximum - minimum)
                ) * 50,
                2,
            )


def calculate_weight_score(weight):
    if weight is None:
        return None

    # Kilo tek başına performans ölçüsü değildir.
    # Sadece küçük ve sınırlı bir yardımcı puandır.
    score = 100 - ((weight - 50) * 2)

    return round(
        max(50, min(100, score)),
        2,
    )


def analyze_horses(horses):
    normalize_hp_scores(horses)

    for horse in horses:
        form_score = horse.get("form_score")
        hp_score = horse.get("hp_score")
        weight_score = horse.get("weight_score")

        components = []

        if form_score is not None:
            components.append(
                (form_score, FORM_WEIGHT)
            )

        if hp_score is not None:
            components.append(
                (hp_score, HP_WEIGHT)
            )

        if weight_score is not None:
            components.append(
                (weight_score, WEIGHT_WEIGHT)
            )

        if not components:
            horse["score"] = None
            horse["eligible"] = False
            horse["quality"] = "VERI YOK"
            continue

        total_weight = sum(
            weight
            for _, weight in components
        )

        score = sum(
            value * weight
            for value, weight in components
        ) / total_weight

        horse["score"] = round(score, 2)

        # Güçlü aday olabilmek için form ve en az bir
        # destekleyici veri gerekir.
        if form_score is not None and (
            hp_score is not None or weight_score is not None
        ):
            horse["eligible"] = True
            horse["quality"] = "YETERLI VERI"

        elif form_score is not None:
            horse["eligible"] = False
            horse["quality"] = "SINIRLI VERI"

        else:
            horse["eligible"] = False
            horse["quality"] = "FORM VERISI YOK"


def rank_race(horses):
    analyze_horses(horses)

    return sorted(
        horses,
        key=lambda horse: (
            horse.get("score") is not None,
            horse.get("score") or 0,
        ),
        reverse=True,
    )


# ------------------------------------------------------------
# YARIS BILGISI
# ------------------------------------------------------------

def get_nearby_text(table):
    parts = []

    parent = table.parent

    for _ in range(4):
        if parent is None:
            break

        text = clean_text(
            parent.get_text(" ", strip=True)
        )

        if text:
            parts.append(text[:2500])

        parent = parent.parent

    return " ".join(parts)


def extract_race_number(text, fallback):
    patterns = [
        r"(\d+)\s*\.?\s*KOŞU",
        r"(\d+)\s*\.?\s*KOSU",
        r"KOŞU\s*(\d+)",
        r"KOSU\s*(\d+)",
        r"RACE\s*(\d+)",
    ]

    normalized = normalize(text)

    for pattern in patterns:
        match = re.search(pattern, normalized)

        if match:
            number = safe_int(match.group(1))

            if number and 1 <= number <= 20:
                return number, "baslik"

    return fallback, "sirali_yedek"


def extract_distance(text):
    normalized = normalize(text)

    match = re.search(
        r"(\d{3,4})\s*(?:M|METRE)",
        normalized,
    )

    if match:
        return int(match.group(1))

    return None


def extract_surface(text):
    normalized = normalize(text)

    if "SENTETIK" in normalized:
        return "Sentetik"

    if "CIM" in normalized:
        return "Çim"

    if "KUM" in normalized:
        return "Kum"

    return "Belirtilmedi"


def find_track_for_table(table, page_track):
    # En yakin basliklari incele.
    for heading in table.find_all_previous(
        ["h1", "h2", "h3", "h4"],
        limit=8,
    ):
        track = detect_track(
            heading.get_text(" ", strip=True)
        )

        if track:
            return track

    # Sayfa basliginda hipodrom varsa onu kullan.
    return page_track


# ------------------------------------------------------------
# TABLO PARSE
# ------------------------------------------------------------

def parse_horse_table(table):
    rows = table.find_all("tr")

    column_map = None
    header_index = None

    for index, row in enumerate(rows[:6]):
        detected = identify_header(row)

        if detected:
            column_map = detected
            header_index = index
            break

    if not column_map:
        return []

    horses = []

    for row in rows[header_index + 1:]:
        cells = row.find_all(
            ["td", "th"],
            recursive=False,
        )

        if not cells:
            continue

        if len(cells) <= max(column_map.values()):
            continue

        name_index = column_map.get("name")

        if name_index is None or name_index >= len(cells):
            continue

        name = get_clean_horse_name(
            cells[name_index]
        )

        if not name or len(name) < 2:
            continue

        number = safe_int(
            get_cell_text(cells, column_map, "number")
        )

        # Baslik satiri veya bos satir kontrolu.
        if normalize(name) in (
            "AT ISMI",
            "AT ADI",
            "ISIM",
            "ADI",
        ):
            continue

        form_text = get_cell_text(
            cells,
            column_map,
            "form",
        )

        hp = safe_float(
            get_cell_text(cells, column_map, "hp")
        )

        weight = safe_float(
            get_cell_text(cells, column_map, "weight")
        )

        age = get_cell_text(
            cells,
            column_map,
            "age",
        )

        jockey = get_cell_text(
            cells,
            column_map,
            "jockey",
        )

        agf = get_cell_text(
            cells,
            column_map,
            "agf",
        )

        kgs = get_cell_text(
            cells,
            column_map,
            "kgs",
        )

        horse = {
            "number": number,
            "name": name,
            "age": age,
            "weight": weight,
            "jockey": jockey,
            "form_text": form_text,
            "form_score": parse_form(form_text),
            "hp": hp,
            "hp_score": None,
            "weight_score": calculate_weight_score(weight),
            "agf": agf,
            "kgs": kgs,
            "score": None,
            "eligible": False,
            "quality": "ISLENMEDI",
        }

        horses.append(horse)

    # Aynı atın yinelenmesini önle.
    unique = {}
    for horse in horses:
        key = (
            horse.get("number"),
            normalize(horse.get("name")),
        )

        unique[key] = horse

    return list(unique.values())


# ------------------------------------------------------------
# PROGRAM PARSE
# ------------------------------------------------------------

def parse_program_page(soup, page_track):
    races = []
    race_counter = 0

    tables = soup.find_all("table")

    for table in tables:
        horses = parse_horse_table(table)

        if not horses:
            continue

        track = find_track_for_table(
            table,
            page_track,
        )

        if not track or track == "EXCLUDED":
            continue

        race_counter += 1

        nearby = get_nearby_text(table)

        race_number, number_source = extract_race_number(
            nearby,
            race_counter,
        )

        distance = extract_distance(nearby)
        surface = extract_surface(nearby)

        horses = rank_race(horses)

        races.append({
            "track": track,
            "race_number": race_number,
            "number_source": number_source,
            "distance": distance,
            "surface": surface,
            "horses": horses,
            "horse_count": len(horses),
            "context": nearby[:1500],
        })

    return races


def parse_all_programs():
    home_soup = fetch_page(BASE_URL)

    if not home_soup:
        raise RuntimeError(
            "Ana program sayfasi indirilemedi."
        )

    pages = discover_track_pages(home_soup)

    all_races = []
    track_status = {}

    for track in TRACKS:
        url = pages.get(track)

        if not url:
            track_status[track] = "LINK BULUNAMADI"
            continue

        soup = (
            home_soup
            if url.rstrip("/") == BASE_URL.rstrip("/")
            else fetch_page(url)
        )

        if not soup:
            track_status[track] = "SAYFA ACILAMADI"
            continue

        races = parse_program_page(
            soup,
            track,
        )

        # Sayfada başka hipodrom başlığına ait tablolar
        # bulunmuşsa yalnızca istenen hipodromu al.
        races = [
            race
            for race in races
            if race["track"] == track
        ]

        if races:
            existing = {
                (
                    race["track"],
                    race["race_number"],
                )
                for race in all_races
            }

            for race in races:
                key = (
                    race["track"],
                    race["race_number"],
                )

                if key not in existing:
                    all_races.append(race)
                    existing.add(key)

            track_status[track] = (
                str(len(races)) + " KOSU OKUNDU"
            )

        else:
            track_status[track] = "VERI BULUNAMADI"

        time.sleep(0.4)

    all_races.sort(
        key=lambda race: (
            list(TRACKS.keys()).index(race["track"]),
            race["race_number"],
        )
    )

    return all_races, track_status


# ------------------------------------------------------------
# ALTILI GANYAN BASLANGICINI BULMA
# ------------------------------------------------------------

def find_sixfold_start(races):
    """
    Sayfa metninde 1. 6'li Ganyan benzeri bir isaret
    bulunursa baslangic kosusunu tespit etmeye calisir.

    Isaret bulunamazsa gercek Altılı baslangici
    dogrulanmis sayilmaz.
    """

    for race in races:
        context = normalize(race.get("context", ""))

        patterns = [
            r"1\s*\.?\s*6\s*LI\s*GANYAN",
            r"1\s*\.?\s*ALTILI",
            r"6\s*LI\s*GANYAN.*?(\d+)\s*\.?\s*KOSU",
        ]

        for pattern in patterns:
            match = re.search(pattern, context)

            if match:
                if match.lastindex:
                    number = safe_int(match.group(1))
                    if number:
                        return number, True

                return race["race_number"], True

    return None, False


# ------------------------------------------------------------
# ORNEK ALTILI KUPONU
# ------------------------------------------------------------

def create_six_race_coupon(races):
    by_track = {}

    for race in races:
        by_track.setdefault(
            race["track"],
            [],
        ).append(race)

    selected_track = None
    selected_races = None
    verified_start = False

    # Once gercek Altılı baslangici tespit edilebilen
    # hipodromu tercih et.
    for track, track_races in by_track.items():
        start, verified = find_sixfold_start(
            track_races
        )

        if verified:
            candidate = [
                race
                for race in track_races
                if race["race_number"] >= start
            ]

            candidate.sort(
                key=lambda race: race["race_number"]
            )

            if len(candidate) >= 6:
                selected_track = track
                selected_races = candidate[:6]
                verified_start = True
                break

    # Gercek Altılı isareti bulunamazsa ayni
    # hipodromun ilk alti kosusu ornek olarak kullanilir.
    if selected_races is None:
        for track, track_races in by_track.items():
            track_races = sorted(
                track_races,
                key=lambda race: race["race_number"],
            )

            if len(track_races) >= 6:
                selected_track = track
                selected_races = track_races[:6]
                verified_start = False
                break

    if not selected_races:
        return None

    legs = []

    for race in selected_races:
        eligible = [
            horse
            for horse in race["horses"]
            if horse.get("eligible")
            and horse.get("score") is not None
        ]

        eligible.sort(
            key=lambda horse: horse["score"],
            reverse=True,
        )

        if not eligible:
            return {
                "error": (
                    selected_track
                    + " "
                    + str(race["race_number"])
                    + ". kosuda yeterli verili aday yok."
                ),
                "track": selected_track,
            }

        # Ilk at temel secim.
        selections = [eligible[0]]

        # Ikinci at ancak kombinasyon butcesi
        # elveriyorsa eklenecek.
        legs.append({
            "race": race,
            "eligible": eligible,
            "selections": selections,
        })

    # Butce icinde en fazla alternatif ekle.
    combinations = 1

    while True:
        best_leg = None
        best_gap = None

        for leg in legs:
            if len(leg["selections"]) >= 2:
                continue

            if len(leg["eligible"]) < 2:
                continue

            second = leg["eligible"][1]
            first = leg["eligible"][0]

            gap = first["score"] - second["score"]

            new_combinations = combinations * 2

            if new_combinations > MAX_COMBINATIONS:
                continue

            if best_gap is None or gap < best_gap:
                best_gap = gap
                best_leg = leg

        if best_leg is None:
            break

        best_leg["selections"].append(
            best_leg["eligible"][1]
        )

        combinations *= 2

    cost = combinations * UNIT_PRICE

    return {
        "track": selected_track,
        "legs": legs,
        "combinations": combinations,
        "cost": round(cost, 2),
        "remaining": round(
            TOTAL_BUDGET - cost,
            2,
        ),
        "verified_start": verified_start,
    }


# ------------------------------------------------------------
# TEK EN GUCLU SIRALI IKILI
# ------------------------------------------------------------

def create_best_ordered_pair(races):
    candidates = []

    for race in races:
        eligible = [
            horse
            for horse in race["horses"]
            if horse.get("eligible")
            and horse.get("score") is not None
        ]

        eligible.sort(
            key=lambda horse: horse["score"],
            reverse=True,
        )

        if len(eligible) < 2:
            continue

        first = eligible[0]
        second = eligible[1]

        gap = first["score"] - second["score"]

        # Iki at arasindaki fark cok yuksekse
        # sirali ikili guveni azalir.
        if gap > 25:
            continue

        # Her iki at da yeterli veri tasimali.
        if not first.get("eligible") or not second.get("eligible"):
            continue

        # Yakın puanli ve yeterli verili kosular tercih edilir.
        combined_score = (
            first["score"] * 0.55
            + second["score"] * 0.45
            - gap * 0.15
        )

        candidates.append({
            "race": race,
            "first": first,
            "second": second,
            "combined_score": round(
                combined_score,
                2,
            ),
            "gap": round(gap, 2),
            "alternatives": eligible[2:],
        })

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: item["combined_score"],
        reverse=True,
    )

    best = candidates[0]

    # Yalnizca bir alternatif at goster.
    alternative = (
        best["alternatives"][0]
        if best["alternatives"]
        else None
    )

    best["alternative"] = alternative

    return best


# ------------------------------------------------------------
# RAPOR
# ------------------------------------------------------------

def format_horse(horse):
    number = horse.get("number")

    if number is None:
        number_text = "?"
    else:
        number_text = str(number)

    score = horse.get("score")

    if score is None:
        score_text = "Puan yok"
    else:
        score_text = str(score)

    return (
        number_text
        + " - "
        + horse["name"]
        + " | "
        + score_text
    )


def build_race_report(race):
    lines = []

    distance = (
        str(race["distance"]) + " m"
        if race.get("distance")
        else "Mesafe belirtilmedi"
    )

    lines.append(
        "🏇 "
        + race["track"]
        + " "
        + str(race["race_number"])
        + ". KOŞU"
    )

    lines.append(
        distance
        + " | "
        + race["surface"]
        + " | "
        + str(race["horse_count"])
        + " at"
    )

    ranked = race["horses"]

    for index, horse in enumerate(ranked[:5], 1):
        if horse.get("eligible"):
            label = "Yeterli veri"
        else:
            label = horse.get("quality", "Veri az")

        lines.append(
            str(index)
            + ") "
            + format_horse(horse)
            + " ("
            + label
            + ")"
        )

    if ranked:
        eligible_count = sum(
            1
            for horse in ranked
            if horse.get("eligible")
        )

        lines.append(
            "Veri yeterliliği: "
            + str(eligible_count)
            + "/"
            + str(len(ranked))
            + " at"
        )

    return "\n".join(lines)


def build_coupon_report(coupon):
    lines = [
        "",
        "🎟️ 100 TL ORNEK ALTILI GANYAN",
    ]

    if not coupon:
        lines.append(
            "En az 6 kosuluk uygun bir hipodrom programi bulunamadi."
        )
        return "\n".join(lines)

    if coupon.get("error"):
        lines.append(coupon["error"])
        return "\n".join(lines)

    lines.append(
        "Hipodrom: " + coupon["track"]
    )

    if coupon["verified_start"]:
        lines.append(
            "Altılı başlangıcı: Sayfa işaretinden tespit edildi."
        )
    else:
        lines.append(
            "UYARI: Resmi Altılı başlangıcı doğrulanamadı. "
            "Aynı hipodromun ilk 6 analiz koşusu örnek olarak seçildi."
        )

    for index, leg in enumerate(coupon["legs"], 1):
        race = leg["race"]

        selections = leg["selections"]

        names = " / ".join(
            format_horse(horse)
            for horse in selections
        )

        lines.append(
            str(index)
            + ". Ayak ("
            + str(race["race_number"])
            + ". Koşu): "
            + names
        )

    lines.extend([
        "",
        "Kombinasyon: "
        + str(coupon["combinations"]),
        "Birim: "
        + str(UNIT_PRICE)
        + " TL",
        "Toplam: "
        + str(coupon["cost"])
        + " TL",
        "Kalan bütçe: "
        + str(coupon["remaining"])
        + " TL",
    ])

    return "\n".join(lines)


def build_pair_report(pair):
    lines = [
        "",
        "🥇 EN GÜÇLÜ 1 ADET SIRALI İKİLİ",
    ]

    if not pair:
        lines.append(
            "Yeterli veriyle desteklenen uygun bir sıralı ikili bulunamadı."
        )
        return "\n".join(lines)

    race = pair["race"]

    lines.append(
        race["track"]
        + " "
        + str(race["race_number"])
        + ". Koşu"
    )

    lines.append(
        "1. At: "
        + format_horse(pair["first"])
    )

    lines.append(
        "2. At: "
        + format_horse(pair["second"])
    )

    if pair.get("alternative"):
        lines.append(
            "Alternatif: "
            + format_horse(pair["alternative"])
        )
    else:
        lines.append(
            "Alternatif: Yeterli verili başka aday yok."
        )

    lines.append(
        "Not: Sıralama puanlamaya dayalı tahmindir; garanti değildir."
    )

    return "\n".join(lines)


def build_report(races, track_status, state):
    now = datetime.now(
        timezone.utc
    ).strftime("%Y-%m-%d %H:%M UTC")

    total_horses = sum(
        race["horse_count"]
        for race in races
    )

    eligible_horses = sum(
        1
        for race in races
        for horse in race["horses"]
        if horse.get("eligible")
    )

    lines = [
        "🏇 TJK AT YARIŞI ANALİZİ v" + VERSION,
        "Saat: " + now,
        "",
        "Kaynak: tjkbulten.com",
        "TJK verilerinden yararlanan bağımsız kaynaktır; resmi TJK sitesi değildir.",
        "",
        "Taranan hipodrom durumu:",
    ]

    for track in TRACKS:
        lines.append(
            "• "
            + track
            + ": "
            + track_status.get(
                track,
                "DURUM BILINMIYOR",
            )
        )

    lines.extend([
        "",
        "Toplam analiz edilen koşu: "
        + str(len(races)),
        "Toplam analiz edilen at: "
        + str(total_horses),
        "Yeterli veri bulunan at: "
        + str(eligible_horses),
        "",
        "📋 KOŞU ANALİZLERİ",
        "",
    ])

    for race in races:
        lines.append(
            build_race_report(race)
        )
        lines.append("")

    coupon = create_six_race_coupon(races)
    pair = create_best_ordered_pair(races)

    lines.append(
        build_coupon_report(coupon)
    )

    lines.append(
        build_pair_report(pair)
    )

    lines.extend([
        "",
        "⚠️ ÖNEMLİ AÇIKLAMA",
        "Puanlar kazanma olasılığı değildir.",
        "Eksik form, HP, galop veya jokey verileri uydurulmaz.",
        "Galop ve jokey performansı bu sürümde puanlamaya dahil değildir.",
        "Bulunamayan hipodromlar tamamlanmış kabul edilmez.",
        "Altılı kupon yalnızca örnek hesaplamadır.",
        "Gerçek bahis veya para transferi yapılmaz.",
    ])

    return "\n".join(lines)


# ------------------------------------------------------------
# ANA ISLEM
# ------------------------------------------------------------

def main():
    print("=" * 60)
    print("TJK ANALIZ BOTU v" + VERSION)
    print("=" * 60)

    state = load_state()

    try:
        races, track_status = parse_all_programs()

        if not races:
            message = (
                "TJK ANALİZ BOTU HATASI\n\n"
                "Hiçbir hipodromda okunabilir yarış tablosu bulunamadı.\n"
                "Kaynak sayfa veya tablo yapısı değişmiş olabilir."
            )

            telegram_send(message)
            raise RuntimeError(
                "Analiz edilebilir yaris bulunamadi."
            )

        report = build_report(
            races,
            track_status,
            state,
        )

        print(report)

        telegram_send(report)

        total_horses = sum(
            race["horse_count"]
            for race in races
        )

        state["version"] = VERSION
        state["last_run"] = datetime.now(
            timezone.utc
        ).isoformat()

        state["runs"] = int(
            state.get("runs", 0)
        ) + 1

        state["last_races"] = len(races)
        state["last_horses"] = total_horses
        state["last_track_status"] = track_status

        save_state(state)

        print("Analiz tamamlandi.")
        print("Kosular:", len(races))
        print("Atlar:", total_horses)

    except Exception as error:
        print("ANA HATA:", repr(error))

        try:
            telegram_send(
                "TJK ANALİZ BOTU HATASI\n\n"
                + str(error)[:2500]
            )
        except Exception:
            pass

        raise


if __name__ == "__main__":
    main()
