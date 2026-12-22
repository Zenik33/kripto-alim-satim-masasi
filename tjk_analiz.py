# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZI v6.6
# SON 5 YIL GECMIS YARIS KARSILASTIRMASI
# AYNI HIPODROM + KOSU NO + YARIS SARTI + MESAFE + PIST
# DISI / ERKEK AYRI DEGERLENDIRME
# 100 TL ORNEK ALTILI + SIRALI IKILI TAHMINI
# STANDART PYTHON KUTUPHANESI - BS4 GEREKTIRMEZ
# GERCEK BAHIS OYNANMAZ
# ============================================================

import os
import re
import json
import time
import math
import hashlib
import urllib.request
import urllib.parse
import urllib.error
from html.parser import HTMLParser
from datetime import datetime, timedelta, timezone
from itertools import product

VERSION = "6.6"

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

EXCLUDED_TRACKS = {
    "Diyarbakır",
    "Elazığ",
    "Şanlıurfa",
}

YEARS_BACK = 5
MAX_HISTORY_REQUESTS = 35
REQUEST_TIMEOUT = 20
REQUEST_DELAY = 0.25

# ------------------------------------------------------------
# GENEL YARDIMCILAR
# ------------------------------------------------------------

def now_tr():
    return datetime.now(ISTANBUL_TZ)


def normalize_text(value):
    value = str(value or "")
    value = value.replace("\xa0", " ")
    value = value.replace("&nbsp;", " ")
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize_key(value):
    value = normalize_text(value).lower()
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
    return value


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


def safe_int(value, default=None):
    number = clean_number(value)
    if number is None:
        return default
    try:
        return int(number)
    except (ValueError, TypeError):
        return default


def date_slug(date_value):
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
    return (
        f"{date_value.day}-"
        f"{months[date_value.month]}-"
        f"{date_value.year}"
    )


def parse_date_text(value):
    value = normalize_key(value)
    months = {
        "ocak": 1,
        "subat": 2,
        "mart": 3,
        "nisan": 4,
        "mayis": 5,
        "haziran": 6,
        "temmuz": 7,
        "agustos": 8,
        "eylul": 9,
        "ekim": 10,
        "kasim": 11,
        "aralik": 12,
    }

    match = re.search(
        r"(\d{1,2})[\s./-]+"
        r"(ocak|subat|mart|nisan|mayis|haziran|temmuz|"
        r"agustos|eylul|ekim|kasim|aralik)[\s./-]+"
        r"(\d{4})",
        value,
    )

    if not match:
        return None

    try:
        return datetime(
            int(match.group(3)),
            months[match.group(2)],
            int(match.group(1)),
        ).date()
    except ValueError:
        return None


def request_url(url):
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
        ),
        "Accept": (
            "text/html,application/xhtml+xml,"
            "application/xml;q=0.9,*/*;q=0.8"
        ),
        "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.7",
        "Connection": "close",
    }

    request = urllib.request.Request(url, headers=headers)

    try:
        with urllib.request.urlopen(
            request,
            timeout=REQUEST_TIMEOUT,
        ) as response:
            raw = response.read()

            charset = response.headers.get_content_charset()
            if not charset:
                charset = "utf-8"

            try:
                return raw.decode(charset, errors="replace")
            except LookupError:
                return raw.decode("utf-8", errors="replace")

    except Exception as exc:
        print(f"Baglanti hatasi: {url} | {exc}")
        return ""


# ------------------------------------------------------------
# HTML TABLO OKUYUCU
# ------------------------------------------------------------

class TableParser(HTMLParser):

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.current_table = None
        self.current_row = None
        self.current_cell = None
        self.headings = []
        self.current_heading = None
        self.page_text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag in ("h1", "h2", "h3", "h4", "caption"):
            self.current_heading = {
                "tag": tag,
                "text": "",
            }

        if tag == "table":
            self.current_table = {
                "rows": [],
                "caption": "",
            }

        elif tag == "tr" and self.current_table is not None:
            self.current_row = []

        elif tag in ("td", "th") and self.current_row is not None:
            self.current_cell = {
                "text": "",
                "tag": tag,
            }

    def handle_data(self, data):
        text = normalize_text(data)
        if not text:
            return

        self.page_text.append(text)

        if self.current_heading is not None:
            self.current_heading["text"] += " " + text

        if self.current_cell is not None:
            self.current_cell["text"] += " " + text

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.current_cell is not None:
            self.current_cell["text"] = normalize_text(
                self.current_cell["text"]
            )
            self.current_row.append(self.current_cell)
            self.current_cell = None

        elif tag == "tr" and self.current_row is not None:
            if self.current_table is not None and self.current_row:
                self.current_table["rows"].append(
                    self.current_row
                )
            self.current_row = None

        elif tag == "table" and self.current_table is not None:
            if self.current_table["rows"]:
                self.tables.append(self.current_table)
            self.current_table = None

        elif tag in ("h1", "h2", "h3", "h4", "caption"):
            if self.current_heading is not None:
                heading = normalize_text(
                    self.current_heading["text"]
                )
                if heading:
                    self.headings.append(heading)
                self.current_heading = None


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


# ------------------------------------------------------------
# YARIS BILGISI TESPITI
# ------------------------------------------------------------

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
            number = safe_int(match.group(1))
            if number and 1 <= number <= 20:
                return number

    return fallback


def detect_distance(text):
    text = normalize_text(text)
    match = re.search(r"(\d{3,4})\s*(?:m|metre)", text, re.I)

    if match:
        return int(match.group(1))

    match = re.search(r"\b(\d{3,4})\b", text)
    if match:
        value = int(match.group(1))
        if 800 <= value <= 4000:
            return value

    return None


def detect_surface(text):
    text = normalize_key(text)

    if any(x in text for x in ("sentetik", "synthetic")):
        return "sentetik"

    if any(x in text for x in ("cim", "grass")):
        return "cim"

    if any(x in text for x in ("kum", "dirt")):
        return "kum"

    return "bilinmiyor"


def detect_condition(text):
    text = normalize_key(text)

    patterns = [
        r"handikap\s*\d+",
        r"satis\s*\d+",
        r"maiden",
        r"kv\s*-?\s*\d+",
        r"kosulu\s*\d+",
        r"acik\s*\d+",
        r"grup\s*[1-3]",
        r"ingiliz\s*ati",
        r"arap\s*ati",
    ]

    found = []

    for pattern in patterns:
        for match in re.finditer(pattern, text):
            item = normalize_text(match.group(0))
            if item and item not in found:
                found.append(item)

    return " ".join(found) if found else "belirtilmedi"


def detect_age_category(text):
    text = normalize_key(text)

    match = re.search(
        r"\b([3-9])\s*(?:yasli|yas|y\.?o\.?)\b",
        text,
    )

    if match:
        return match.group(1) + " yas"

    return "belirtilmedi"


def detect_gender(text):
    text = normalize_key(text)

    if re.search(r"\bdisi\b|\bdisiler\b", text):
        return "disi"

    if re.search(r"\berkek\b|\berkekler\b", text):
        return "erkek"

    # Cinsiyet bilgisi kesin degilse tahmin edilmez.
    return "belirtilmedi"


# ------------------------------------------------------------
# TABLODAN AT BILGISI CIKARMA
# ------------------------------------------------------------

def get_cell_texts(row):
    return [
        normalize_text(cell.get("text", ""))
        for cell in row
    ]


def find_header_map(rows):
    aliases = {
        "horse": [
            "at adi", "at", "adi", "horse",
            "horse name", "isim",
        ],
        "jockey": [
            "jokey", "binici", "jockey",
        ],
        "weight": [
            "kilo", "kg", "weight",
        ],
        "hp": [
            "hp", "handikap puani",
            "handikap puan", "rating",
        ],
        "age": [
            "yas", "age",
        ],
        "odds": [
            "ganyan", "oran", "odds",
        ],
        "form": [
            "son 6", "son6", "form",
            "son kosular", "son kosu",
        ],
    }

    for row_index, row in enumerate(rows[:8]):
        texts = [
            normalize_key(x)
            for x in get_cell_texts(row)
        ]

        mapping = {}

        for field, names in aliases.items():
            for index, cell in enumerate(texts):
                if any(name in cell for name in names):
                    mapping[field] = index
                    break

        if "horse" in mapping:
            return row_index, mapping

    return None, {}


def looks_like_horse_name(value):
    value = normalize_text(value)

    if len(value) < 3:
        return False

    key = normalize_key(value)

    excluded = [
        "at adi", "jokey", "binici", "kilo",
        "handikap", "ganyan", "sira",
        "program", "kosu", "tarih",
        "hp", "yas", "son 6",
    ]

    if any(item == key for item in excluded):
        return False

    if re.fullmatch(r"[\d.,:/\-]+", value):
        return False

    if len(value) > 45:
        return False

    return True


def parse_horse_row(row, mapping):
    cells = get_cell_texts(row)

    if not cells:
        return None

    horse_index = mapping.get("horse", 0)

    if horse_index >= len(cells):
        return None

    horse_name = cells[horse_index]

    if not looks_like_horse_name(horse_name):
        return None

    def get_value(field):
        index = mapping.get(field)
        if index is None or index >= len(cells):
            return ""
        return cells[index]

    hp = clean_number(get_value("hp"))
    weight = clean_number(get_value("weight"))
    odds = clean_number(get_value("odds"))

    form = get_value("form")
    jockey = get_value("jockey")
    age = get_value("age")

    if not age:
        for cell in cells:
            if re.search(r"\b[3-9]\b", cell):
                age = cell
                break

    return {
        "name": horse_name,
        "jockey": jockey or "-",
        "weight": weight,
        "hp": hp,
        "odds": odds,
        "form": form,
        "age": age,
        "gender": detect_gender(age + " " + horse_name),
    }


def parse_races_from_page(html, track, date_value):
    parsed = parse_html(html)
    tables = parsed["tables"]
    headings = parsed["headings"]
    races = []

    heading_text = " ".join(headings)
    page_text = parsed["text"]

    default_condition = detect_condition(
        heading_text + " " + page_text[:1200]
    )
    default_distance = detect_distance(
        heading_text + " " + page_text[:1200]
    )
    default_surface = detect_surface(
        heading_text + " " + page_text[:1200]
    )
    default_age = detect_age_category(
        heading_text + " " + page_text[:1200]
    )
    default_gender = detect_gender(
        heading_text + " " + page_text[:1200]
    )

    for table_index, table in enumerate(tables):
        rows = table.get("rows", [])

        if len(rows) < 2:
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

        context = " ".join(headings)

        # Tablo metninden kosu sartini ve mesafeyi de ara.
        table_text = " ".join(
            " ".join(get_cell_texts(row))
            for row in rows[:4]
        )

        combined_context = context + " " + table_text

        race_number = detect_race_number(
            combined_context,
            fallback=None,
        )

        if race_number is None:
            race_number = len(races) + 1

        condition = detect_condition(combined_context)
        if condition == "belirtilmedi":
            condition = default_condition

        distance = detect_distance(combined_context)
        if distance is None:
            distance = default_distance

        surface = detect_surface(combined_context)
        if surface == "bilinmiyor":
            surface = default_surface

        age_category = detect_age_category(combined_context)
        if age_category == "belirtilmedi":
            age_category = default_age

        gender = detect_gender(combined_context)
        if gender == "belirtilmedi":
            gender = default_gender

        races.append({
            "track": track,
            "date": date_value.isoformat(),
            "race_no": race_number,
            "condition": condition,
            "distance": distance,
            "surface": surface,
            "age_category": age_category,
            "gender": gender,
            "horses": horses,
        })

    # Ayni kosu numarasiyla tekrar eden tablolar birlestirilmez.
    # Muhtemel tekrarlar temizlenir.
    unique = {}

    for race in races:
        key = (
            race["race_no"],
            tuple(
                normalize_key(h["name"])
                for h in race["horses"]
            ),
        )
        unique[key] = race

    result = list(unique.values())
    result.sort(key=lambda x: x["race_no"])

    return result


# ------------------------------------------------------------
# GUNLUK PROGRAMI CEK
# ------------------------------------------------------------

def fetch_track_program(track, slug, date_value):
    url = (
        f"{BASE_URL}/"
        f"{urllib.parse.quote(slug)}/"
        f"{date_slug(date_value)}"
    )

    print(f"Kontrol ediliyor: {track} | {url}")

    html = request_url(url)

    if not html:
        return []

    if len(html) < 500:
        print(f"{track}: Sayfa icerigi yetersiz.")
        return []

    races = parse_races_from_page(
        html,
        track,
        date_value,
    )

    if not races:
        print(
            f"{track}: Sayfa acildi ancak "
            "tanimlanan at tablosu bulunamadi."
        )

    time.sleep(REQUEST_DELAY)
    return races


def fetch_today_program(date_value):
    all_races = []

    for track, slug in TRACKS.items():
        if track in EXCLUDED_TRACKS:
            continue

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


# ------------------------------------------------------------
# FORM VE PUANLAMA
# ------------------------------------------------------------

def parse_form_score(form):
    form = normalize_text(form).upper()

    if not form:
        return None

    values = re.findall(r"[1-9]", form)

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

    scores = [points.get(value, 0) for value in values[-6:]]

    if not scores:
        return None

    # Son kosulara daha fazla agirlik.
    weights = list(range(1, len(scores) + 1))

    total_weight = sum(weights)

    return sum(
        score * weight
        for score, weight in zip(scores, weights)
    ) / total_weight


def calculate_base_score(horse):
    components = []

    hp = horse.get("hp")
    if hp is not None:
        # HP puani 0-100 araligina normalize edilir.
        components.append(
            (min(max(hp, 0), 100), 0.45)
        )

    form_score = parse_form_score(
        horse.get("form", "")
    )

    if form_score is not None:
        components.append(
            (min(max(form_score * 10, 0), 100), 0.55)
        )

    if not components:
        return 35.0

    total_weight = sum(weight for _, weight in components)

    return sum(
        value * weight
        for value, weight in components
    ) / total_weight


# ------------------------------------------------------------
# GECMIS YARIS SONUCLARI
# ------------------------------------------------------------

def history_url(track_slug, date_value, race_no):
    return (
        f"{BASE_URL}/sonuclar/"
        f"{date_slug(date_value)}/"
        f"{track_slug}/"
        f"{race_no}-kosu"
    )


def extract_winning_horses(html):
    parsed = parse_html(html)
    winners = []

    for table in parsed["tables"]:
        rows = table.get("rows", [])

        for row in rows:
            cells = get_cell_texts(row)

            if not cells:
                continue

            joined = " ".join(cells)
            key = normalize_key(joined)

            # Sonuc tablosunda birinci gelen at.
            first_place = (
                re.search(r"(^|\s)1(\.|\s|$)", joined)
                or "birinci" in key
                or "kazanan" in key
            )

            if first_place:
                for cell in cells:
                    if looks_like_horse_name(cell):
                        if normalize_key(cell) not in {
                            normalize_key(x) for x in winners
                        }:
                            winners.append(cell)
                        break

    return winners


def history_race_matches(race, history_html):
    parsed = parse_html(history_html)

    text = normalize_key(
        parsed["text"] + " " + " ".join(parsed["headings"])
    )

    distance = race.get("distance")
    surface = normalize_key(race.get("surface", ""))
    condition = normalize_key(race.get("condition", ""))
    age_category = normalize_key(
        race.get("age_category", "")
    )

    if distance:
        if str(distance) not in text:
            return False

    if surface and surface != "bilinmiyor":
        if surface not in text:
            # Pist bilgisi sayfada yoksa eslesme onaylanmaz.
            return False

    if condition and condition != "belirtilmedi":
        condition_terms = [
            item for item in condition.split()
            if len(item) > 2
        ]

        if condition_terms and not all(
            item in text for item in condition_terms
        ):
            return False

    if age_category and age_category != "belirtilmedi":
        if age_category not in text:
            return False

    return True


def get_historical_dates(today):
    dates = []

    for year_offset in range(1, YEARS_BACK + 1):
        try:
            candidate = today.replace(
                year=today.year - year_offset
            )
        except ValueError:
            candidate = today.replace(
                year=today.year - year_offset,
                day=28,
            )

        dates.append(candidate)

    return dates


def collect_historical_results(races, today):
    history = {}
    request_count = 0

    for race in races:
        track = race["track"]
        slug = TRACKS.get(track)

        if not slug:
            continue

        key = str(race["race_no"])

        history.setdefault(key, {
            "matched_years": 0,
            "winners": [],
            "checked": 0,
        })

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
                continue

            history[key]["checked"] += 1

            if not history_race_matches(race, html):
                continue

            winners = extract_winning_horses(html)

            if winners:
                history[key]["matched_years"] += 1

                for winner in winners:
                    normalized = normalize_key(winner)

                    if normalized not in {
                        normalize_key(x)
                        for x in history[key]["winners"]
                    }:
                        history[key]["winners"].append(winner)

            time.sleep(REQUEST_DELAY)

    return history


def apply_historical_score(race, history_data):
    winners = {
        normalize_key(name)
        for name in history_data.get("winners", [])
    }

    for horse in race["horses"]:
        score = calculate_base_score(horse)

        # Yalnizca ayni at adi gecmis sonuc sayfasinda
        # kazanan olarak eslesirse ek puan verilir.
        # Baska atlarin istatistigi bu ata aktarilmaz.
        if normalize_key(horse["name"]) in winners:
            score += 8.0

        horse["historical_match"] = (
            normalize_key(horse["name"]) in winners
        )

        horse["score"] = round(
            min(max(score, 0), 100),
            1,
        )

    race["horses"].sort(
        key=lambda item: item["score"],
        reverse=True,
    )


# ------------------------------------------------------------
# CINSIYET AYRI RAPORLAMA
# ------------------------------------------------------------

def gender_group(horse):
    value = normalize_key(
        horse.get("gender", "belirtilmedi")
    )

    if value == "disi":
        return "disi"

    if value == "erkek":
        return "erkek"

    return "belirtilmedi"


def get_gender_group_horses(horses, group):
    return [
        horse
        for horse in horses
        if gender_group(horse) == group
    ]


# ------------------------------------------------------------
# TAHMINLER
# ------------------------------------------------------------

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

    first = horses[0]
    second = horses[1]
    alternative = horses[2] if len(horses) > 2 else None

    return {
        "first": first["name"],
        "second": second["name"],
        "alternative": (
            alternative["name"]
            if alternative else None
        ),
    }


def build_alt_sin(races):
    # Ornek kupon: ilk alti kosu kullanilir.
    ordered = sorted(
        races,
        key=lambda race: (
            race.get("track", ""),
            race.get("race_no", 99),
        ),
    )

    if len(ordered) < 6:
        return {
            "available": False,
            "reason": "Altılı için en az 6 analiz edilmiş koşu gerekli.",
        }

    selected_races = ordered[:6]
    selections = []

    for race in selected_races:
        horses = race_top_horses(race, 5)

        if not horses:
            selections.append([])
            continue

        scores = [horse["score"] for horse in horses]
        leader = scores[0]

        picks = [horses[0]["name"]]

        # Birinci atla puan farki az olan atlar eklenir.
        for horse in horses[1:]:
            if leader - horse["score"] <= 8:
                picks.append(horse["name"])

            if len(picks) >= 3:
                break

        selections.append(picks)

    if any(not item for item in selections):
        return {
            "available": False,
            "reason": "Altılı için yeterli at verisi bulunamadı.",
        }

    combinations = 1
    for selection in selections:
        combinations *= len(selection)

    # Ornek kupon 100 TL'yi asmayacak sekilde daraltilir.
    # 1 TL birim varsayimi yalnizca ornek hesap icindir.
    while combinations > 100:
        largest_index = max(
            range(len(selections)),
            key=lambda i: len(selections[i]),
        )

        if len(selections[largest_index]) <= 1:
            break

        selections[largest_index] = (
            selections[largest_index][:-1]
        )

        combinations = 1
        for selection in selections:
            combinations *= len(selection)

    budget = 100.0
    unit_assumption = 1.0
    estimated_cost = combinations * unit_assumption

    return {
        "available": True,
        "races": [
            {
                "track": race["track"],
                "race_no": race["race_no"],
                "horses": selections[index],
            }
            for index, race in enumerate(selected_races)
        ],
        "combinations": combinations,
        "budget": budget,
        "unit_assumption": unit_assumption,
        "estimated_cost": estimated_cost,
        "remaining": max(0, budget - estimated_cost),
    }


# ------------------------------------------------------------
# RAPOR
# ------------------------------------------------------------

def format_race(race, history_data):
    lines = []

    lines.append(
        f"\n{race['track']} - {race['race_no']}. KOSU"
    )

    lines.append(
        f"Sart: {race['condition']} | "
        f"Mesafe: {race['distance'] or '?'} m | "
        f"Pist: {race['surface']}"
    )

    lines.append(
        f"Yas grubu: {race['age_category']} | "
        f"Cinsiyet: {race['gender']}"
    )

    lines.append(
        "Gecmis eslesen yil: "
        f"{history_data.get('matched_years', 0)}"
    )

    lines.append("Ilk 5 at:")

    for index, horse in enumerate(
        race_top_horses(race, 5),
        start=1,
    ):
        historical = (
            " | Gecmis kazanan eslesmesi"
            if horse.get("historical_match")
            else ""
        )

        lines.append(
            f"{index}. {horse['name']} "
            f"| Puan: {horse['score']:.1f} "
            f"| HP: {horse.get('hp') if horse.get('hp') is not None else '-'} "
            f"| Kilo: {horse.get('weight') if horse.get('weight') is not None else '-'} "
            f"| Jokey: {horse.get('jockey', '-')} "
            f"{historical}"
        )

    # Cinsiyet gruplari birbirine karistirilmaz.
    for group in ("disi", "erkek"):
        group_horses = get_gender_group_horses(
            race["horses"],
            group,
        )

        if group_horses:
            group_horses.sort(
                key=lambda item: item.get("score", 0),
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
    today_text = now_tr().strftime("%d.%m.%Y")

    lines = [
        f"TJK AT YARISI ANALIZI v{VERSION}",
        f"Tarih: {today_text}",
        "Veri kaynagi: tjkbulten.com",
        "Gecmis karsilastirma: Son 5 yil",
        "Cinsiyet gruplari: Ayrı değerlendirilir",
        "",
        f"Analiz edilen kosu: {len(races)}",
        f"Kontrol edilen hipodrom: {len(TRACKS)}",
        "",
    ]

    if not races:
        lines.extend([
            "PROGRAM VERISI OKUNAMADI.",
            "At veya kosu bilgisi uydurulmadi.",
            "Sayfalar kontrol edildi ancak taninan "
            "bir at tablosu bulunamadi.",
        ])

    for race in races:
        history_data = history.get(
            str(race["race_no"]),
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
        for item in coupon["races"]:
            lines.append(
                f"{item['track']} {item['race_no']}. kosu: "
                + " - ".join(item["horses"])
            )

        lines.append(
            f"Kolon sayisi: {coupon['combinations']}"
        )

        lines.append(
            "Ornek butce: 100.00 TL"
        )

        lines.append(
            "Hesap varsayimi: 1 TL/kolon"
        )

        lines.append(
            f"Ornek tutar: {coupon['estimated_cost']:.2f} TL"
        )

        lines.append(
            f"Kalan butce: {coupon['remaining']:.2f} TL"
        )

    else:
        lines.append(coupon["reason"])

    lines.append("\n" + "=" * 35)
    lines.append("GENEL NOTLAR")
    lines.append("=" * 35)
    lines.append(
        "Puanlar kazanma olasiligi degildir."
    )
    lines.append(
        "Gecmis yaris verisi gelecek sonucu garanti etmez."
    )
    lines.append(
        "Siralı ikili tahmini yalnızca analiz sonucudur."
    )
    lines.append(
        "Gercek bahis oynanmaz."
    )

    return "\n".join(lines)


# ------------------------------------------------------------
# TELEGRAM
# ------------------------------------------------------------

def telegram_send(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(
            "Telegram bilgileri bulunamadi. "
            "Rapor konsola yazdirildi."
        )
        return False

    url = (
        f"https://api.telegram.org/"
        f"bot{TELEGRAM_BOT_TOKEN}/sendMessage"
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
                        "Telegram API yaniti:",
                        result[:500],
                    )

        except Exception as exc:
            success = False
            print(f"Telegram gonderim hatasi: {exc}")

        time.sleep(0.4)

    return success


# ------------------------------------------------------------
# DURUM DOSYASI
# ------------------------------------------------------------

def load_state():
    if not os.path.exists(STATE_FILE):
        return {
            "version": VERSION,
            "last_report_hash": "",
            "last_run": "",
        }

    try:
        with open(
            STATE_FILE,
            "r",
            encoding="utf-8",
        ) as file:
            state = json.load(file)

        if not isinstance(state, dict):
            raise ValueError("Durum dosyasi sozluk degil.")

        return state

    except Exception as exc:
        print(
            "Durum dosyasi okunamadi; "
            f"yeni tahmin kaydi olusturuluyor: {exc}"
        )

        return {
            "version": VERSION,
            "last_report_hash": "",
            "last_run": "",
        }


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


# ------------------------------------------------------------
# ANA PROGRAM
# ------------------------------------------------------------

def main():
    print("=" * 55)
    print(f"TJK AT YARISI ANALIZI v{VERSION}")
    print("=" * 55)

    today = now_tr().date()

    print(
        "Analiz tarihi:",
        today.strftime("%d.%m.%Y"),
    )

    print("Hipodromlar:")
    for track in TRACKS:
        print("-", track)

    print("Haric tutulan hipodromlar:")
    for track in sorted(EXCLUDED_TRACKS):
        print("-", track)

    print("\nGunluk program indiriliyor...")

    races = fetch_today_program(today)

    print(
        f"\nToplam bulunan kosu: {len(races)}"
    )

    if races:
        print("\nGecmis yaris verileri kontrol ediliyor...")
        history = collect_historical_results(
            races,
            today,
        )

        for race in races:
            history_data = history.get(
                str(race["race_no"]),
                {
                    "matched_years": 0,
                    "winners": [],
                    "checked": 0,
                },
            )

            apply_historical_score(
                race,
                history_data,
            )

    else:
        history = {}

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

    save_state(state)

    print("\nTelegram raporu gonderiliyor...")

    sent = telegram_send(report)

    if sent:
        print("Telegram gonderimi tamamlandi.")
    else:
        print(
            "Telegram gonderilemedi veya "
            "Telegram bilgileri tanimli degil."
        )

    print("\nAnaliz tamamlandi.")


if __name__ == "__main__":
    main()
