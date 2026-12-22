
# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZI v6.7
# SON 5 YIL GECMIS YARIS KARSILASTIRMASI
# AYNI HIPODROM + KOSU NO + SART + MESAFE + PIST
# DISI / ERKEK AYRI DEGERLENDIRME
# 100 TL ORNEK ALTILI + SIRALI IKILI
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

VERSION = "6.7"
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
MAX_HISTORY_REQUESTS = 350
REQUEST_TIMEOUT = 25
REQUEST_DELAY = 0.20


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
    value = normalize_text(value).lower()

    replacements = {
        "ı": "i", "İ": "i", "ş": "s", "ğ": "g",
        "ü": "u", "ö": "o", "ç": "c",
        "â": "a", "î": "i", "û": "u",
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


def date_slug(value):
    months = {
        1: "ocak", 2: "subat", 3: "mart",
        4: "nisan", 5: "mayis", 6: "haziran",
        7: "temmuz", 8: "agustos", 9: "eylul",
        10: "ekim", 11: "kasim", 12: "aralik",
    }

    return (
        f"{value.day}-{months[value.month]}-{value.year}"
    )


def request_url(url):
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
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
            charset = response.headers.get_content_charset() or "utf-8"

            try:
                return raw.decode(charset, errors="replace")
            except LookupError:
                return raw.decode("utf-8", errors="replace")

    except Exception as exc:
        print(f"Baglanti hatasi: {url} | {exc}")
        return ""


# ============================================================
# HTML OKUYUCU
# Tablo oncesindeki kosu bilgisini ve baglantilari da yakalar.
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

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag in ("h1", "h2", "h3", "h4"):
            self.current_heading = ""

        if tag == "table":
            self.current_table = {
                "rows": [],
                "context_before": normalize_text(
                    " ".join(self.outside_text[-150:])
                ),
            }
            self.outside_text = []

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
            if self.current_table["rows"]:
                self.tables.append(self.current_table)

            self.current_table = None

        elif tag in ("h1", "h2", "h3", "h4"):
            if self.current_heading:
                self.headings.append(
                    normalize_text(self.current_heading)
                )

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

            if 1 <= number <= 20:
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

    if "cim" in text or "grass" in text:
        return "cim"

    if "kum" in text or "dirt" in text:
        return "kum"

    return "bilinmiyor"


def detect_condition(text):
    text = normalize_key(text)

    patterns = [
        r"handikap\s*\d+",
        r"satis\s*\d+",
        r"maiden",
        r"kv\s*-?\s*\d+",
        r"sartli\s*\d+",
        r"acik\s*\d+",
        r"grup\s*[1-3]",
        r"g\s*[1-3]",
    ]

    found = []

    for pattern in patterns:
        for match in re.finditer(pattern, text):
            value = normalize_text(match.group(0))

            if value not in found:
                found.append(value)

    # Koşu şartının tamamını korumak için ayrıca
    # başlık metnindeki özgün ifade de kullanılır.
    if found:
        return " ".join(found)

    return "belirtilmedi"


def detect_age_category(text):
    text = normalize_key(text)

    patterns = [
        r"\b([2-9])\s*(?:yasli|yas)\b",
        r"\b([2-9])\s*\+\s*(?:yasli|yas)\b",
    ]

    for pattern in patterns:
        match = re.search(pattern, text)

        if match:
            return match.group(1) + " yas"

    if "4 ve yukari" in text or "4+ yasli" in text:
        return "4+ yas"

    if "3 ve yukari" in text or "3+ yasli" in text:
        return "3+ yas"

    return "belirtilmedi"


def detect_race_gender(text):
    text = normalize_key(text)

    if re.search(r"\bdisi\b|\bdisiler\b", text):
        return "disi"

    if re.search(r"\berkek\b|\berkekler\b", text):
        return "erkek"

    return "karisik veya belirtilmedi"


def detect_horse_gender(age_text):
    """
    TJK yas kodlarinda d = disi, e = erkek.
    Kod anlasilamiyorsa cinsiyet tahmin edilmez.
    """

    value = normalize_key(age_text)
    compact = re.sub(r"\s+", "", value)

    match = re.search(r"\d+\s*y\s*[a-z]*?([de])$", compact)

    if match:
        return "disi" if match.group(1) == "d" else "erkek"

    match = re.search(r"\b[2-9]\s*y\s*[a-z]*\s+([de])\b", value)

    if match:
        return "disi" if match.group(1) == "d" else "erkek"

    # Bazı sonuç sayfalarında yaş kodu boşluklu gelir:
    # "3y d e" gibi.
    if re.search(r"\b[2-9]y\s+[a-z]\s+d\b", value):
        return "disi"

    if re.search(r"\b[2-9]y\s+[a-z]\s+e\b", value):
        return "erkek"

    return "belirtilmedi"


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
        "horse": ["at ismi", "at adi", "horse name"],
        "number": ["no", "numara"],
        "jockey": ["jokey", "jockey", "binici"],
        "weight": ["kilo", "kg", "weight"],
        "hp": ["hnd", "hp", "handikap puani", "handikap"],
        "age": ["yas", "age"],
        "odds": ["ganyan", "oran", "odds"],
        "form": ["son 6", "son6", "form", "son kosular"],
    }

    for row_index, row in enumerate(rows[:10]):
        cells = [normalize_key(x) for x in get_cell_texts(row)]
        mapping = {}

        for field, names in aliases.items():
            for index, cell in enumerate(cells):
                if any(name == cell or name in cell for name in names):
                    mapping[field] = index
                    break

        if "horse" in mapping:
            return row_index, mapping

    return None, {}


def looks_like_horse_name(value):
    value = normalize_text(value)
    key = normalize_key(value)

    if len(value) < 3 or len(value) > 80:
        return False

    if re.fullmatch(r"[\d.,:/\-]+", value):
        return False

    excluded = {
        "at ismi", "at adi", "jokey", "kilo",
        "handikap", "ganyan", "program", "kosu",
        "yas", "son 6", "hp", "no",
    }

    return key not in excluded


def parse_horse_row(row, mapping):
    cells = get_cell_texts(row)

    if not cells:
        return None

    horse_index = mapping.get("horse")

    if horse_index is None or horse_index >= len(cells):
        return None

    horse_cell = row[horse_index]

    links = horse_cell.get("links", [])
    horse_name = links[0] if links else cells[horse_index]

    # At bağlantısındaki ilk metin at adıdır.
    # Ekipman ve soy bilgileri at adına eklenmez.
    horse_name = normalize_text(horse_name)

    if not looks_like_horse_name(horse_name):
        return None

    def value(field):
        index = mapping.get(field)

        if index is None or index >= len(cells):
            return ""

        return cells[index]

    age = value("age")
    form = value("form")
    jockey = value("jockey")

    return {
        "name": horse_name,
        "number": value("number"),
        "age": age,
        "gender": detect_horse_gender(age),
        "weight": clean_number(value("weight")),
        "hp": clean_number(value("hp")),
        "odds": clean_number(value("odds")),
        "form": form,
        "jockey": jockey or "-",
    }


# ============================================================
# PROGRAM SAYFASINI COZUMLE
# ============================================================

def parse_races_from_page(html, track, date_value):
    parsed = parse_html(html)
    races = []

    for table_index, table in enumerate(parsed["tables"]):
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
            for row in rows[:3]
        )

        context = normalize_text(
            table.get("context_before", "") + " " + table_text
        )

        race_number = detect_race_number(
            context,
            fallback=None,
        )

        # Sayfadaki gerçek koşu başlığı bulunamazsa,
        # yalnızca at tablosu sırasına göre numara verilir.
        if race_number is None:
            race_number = len(races) + 1

        condition = detect_condition(context)
        distance = detect_distance(context)
        surface = detect_surface(context)
        age_category = detect_age_category(context)
        race_gender = detect_race_gender(context)

        race = {
            "track": track,
            "date": date_value.isoformat(),
            "race_no": race_number,
            "condition": condition,
            "distance": distance,
            "surface": surface,
            "age_category": age_category,
            "race_gender": race_gender,
            "horses": horses,
        }

        races.append(race)

    # Aynı koşunun aynı at listesini içeren tekrarlarını temizle.
    unique = {}

    for race in races:
        identity = (
            race["track"],
            race["race_no"],
            tuple(
                normalize_key(horse["name"])
                for horse in race["horses"]
            ),
        )

        unique[identity] = race

    result = list(unique.values())
    result.sort(key=lambda item: item["race_no"])

    return result


# ============================================================
# GUNLUK PROGRAM
# ============================================================

def fetch_track_program(track, slug, date_value):
    url = (
        f"{BASE_URL}/"
        f"{urllib.parse.quote(slug)}/"
        f"{date_slug(date_value)}"
    )

    print(f"Kontrol ediliyor: {track} | {url}")

    html = request_url(url)

    if not html or len(html) < 500:
        print(f"{track}: Sayfa okunamadi veya bos.")
        return []

    races = parse_races_from_page(
        html,
        track,
        date_value,
    )

    if not races:
        print(
            f"{track}: Sayfa acildi ancak "
            "at tablosu ayrıştırılamadı."
        )

    time.sleep(REQUEST_DELAY)
    return races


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

            print(
                f"{track}: {len(races)} kosu bulundu."
            )

        except Exception as exc:
            print(f"{track} program hatasi: {exc}")

    return all_races


# ============================================================
# FORM VE PUANLAMA
# ============================================================

def parse_form_score(form):
    values = re.findall(r"[1-9]", normalize_text(form))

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

    scores = [points[x] for x in values[-6:]]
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

    form_score = parse_form_score(horse.get("form", ""))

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
        rows = table.get("rows", [])

        if not rows:
            continue

        for row in rows:
            cells = get_cell_texts(row)

            if len(cells) < 3:
                continue

            rank = cells[0].strip().upper()

            if not re.fullmatch(r"\d+", rank):
                continue

            horse_cell_index = 1

            if horse_cell_index >= len(row):
                continue

            links = row[horse_cell_index].get("links", [])
            horse_name = links[0] if links else cells[horse_cell_index]

            horse_name = normalize_text(horse_name)

            if not looks_like_horse_name(horse_name):
                continue

            results.append({
                "rank": int(rank),
                "name": horse_name,
                "age": cells[2] if len(cells) > 2 else "",
                "gender": detect_horse_gender(
                    cells[2] if len(cells) > 2 else ""
                ),
            })

    return results


def history_race_matches(race, html):
    parsed = parse_html(html)

    text = normalize_key(
        parsed["text"] + " " + " ".join(parsed["headings"])
    )

    distance = race.get("distance")
    surface = race.get("surface")
    condition = race.get("condition")
    age_category = race.get("age_category")
    race_gender = race.get("race_gender")

    # Mesafe bilgisi varsa birebir aranır.
    if distance:
        if not re.search(
            rf"\b{int(distance)}\s*m\b",
            text,
        ):
            return False

    # Pist bilgisi kesin eşleşmelidir.
    if surface and surface != "bilinmiyor":
        if surface not in text:
            return False

    # Koşu şartı belirtilmişse geçmiş sayfada aranır.
    if condition and condition != "belirtilmedi":
        terms = [
            item for item in normalize_key(condition).split()
            if len(item) > 2
        ]

        if terms and not all(term in text for term in terms):
            return False

    if age_category and age_category != "belirtilmedi":
        if age_category not in text:
            return False

    if race_gender in ("disi", "erkek"):
        if race_gender not in text:
            return False

    return True


def get_historical_dates(today):
    dates = []

    for offset in range(1, YEARS_BACK + 1):
        try:
            past = today.replace(year=today.year - offset)
        except ValueError:
            past = today.replace(
                year=today.year - offset,
                day=28,
            )

        dates.append(past)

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
        }

        for past_date in get_historical_dates(today):
            if request_count >= MAX_HISTORY_REQUESTS:
                print("Gecmis veri istek sinirina ulasildi.")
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
                time.sleep(REQUEST_DELAY)
                continue

            results = extract_result_rows(html)

            if not results:
                time.sleep(REQUEST_DELAY)
                continue

            winners = [
                item for item in results
                if item["rank"] == 1
            ]

            if winners:
                history[key]["matched_years"] += 1

                for winner in winners:
                    record = {
                        "date": past_date.isoformat(),
                        "name": winner["name"],
                    }

                    history[key]["winner_records"].append(record)

                    normalized = normalize_key(winner["name"])

                    if normalized not in {
                        normalize_key(x)
                        for x in history[key]["winners"]
                    }:
                        history[key]["winners"].append(
                            winner["name"]
                        )

            time.sleep(REQUEST_DELAY)

    print(
        f"Gecmis sonuc istegi: {request_count}"
    )

    return history


def apply_historical_score(race, history_data):
    winners = {
        normalize_key(name)
        for name in history_data.get("winners", [])
    }

    for horse in race["horses"]:
        score = calculate_base_score(horse)

        # Yalnızca aynı isimli at geçmişte kazanan olarak
        # bulunursa sınırlı ek puan verilir.
        matched = normalize_key(horse["name"]) in winners

        if matched:
            score += 8.0

        horse["historical_match"] = matched

        horse["score"] = round(
            min(max(score, 0), 100),
            1,
        )

    race["horses"].sort(
        key=lambda item: item["score"],
        reverse=True,
    )


# ============================================================
# CINSIYET GRUPLARI
# ============================================================

def get_gender_group_horses(horses, group):
    return [
        horse for horse in horses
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
            if len(horses) > 2 else None
        ),
    }


def build_alt_sin(races):
    """
    Örnek altılı:
    Aynı hipodromdaki altı ardışık koşu kullanılır.
    Altı koşu bulunamazsa kupon oluşturulmaz.
    """

    by_track = {}

    for race in races:
        by_track.setdefault(race["track"], []).append(race)

    candidate = None

    for track, track_races in by_track.items():
        track_races.sort(key=lambda x: x["race_no"])

        for start in range(len(track_races) - 5):
            block = track_races[start:start + 6]

            numbers = [
                item["race_no"] for item in block
            ]

            if numbers == list(
                range(numbers[0], numbers[0] + 6)
            ):
                candidate = block
                break

        if candidate:
            break

    if not candidate:
        return {
            "available": False,
            "reason": (
                "Ayni hipodromda ardisik 6 analiz edilmis "
                "kosu bulunamadi."
            ),
        }

    selections = []

    for race in candidate:
        horses = race_top_horses(race, 5)

        if not horses:
            return {
                "available": False,
                "reason": "Altılı için yeterli at verisi bulunamadı.",
            }

        leader = horses[0]["score"]
        picks = [horses[0]["name"]]

        for horse in horses[1:]:
            if leader - horse["score"] <= 8:
                picks.append(horse["name"])

            if len(picks) >= 3:
                break

        selections.append(picks)

    def column_count():
        total = 1

        for selection in selections:
            total *= len(selection)

        return total

    # 1 TL/kolon örnek varsayımıyla 100 TL sınırı.
    while column_count() > 100:
        largest = max(
            range(6),
            key=lambda index: len(selections[index]),
        )

        if len(selections[largest]) <= 1:
            break

        selections[largest].pop()

    combinations = column_count()

    return {
        "available": True,
        "track": candidate[0]["track"],
        "races": [
            {
                "race_no": candidate[index]["race_no"],
                "horses": selections[index],
            }
            for index in range(6)
        ],
        "combinations": combinations,
        "estimated_cost": float(combinations),
        "budget": 100.0,
        "remaining": max(0.0, 100.0 - combinations),
    }


# ============================================================
# RAPOR
# ============================================================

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
        f"Kosunun cinsiyet sartı: {race['race_gender']}"
    )

    lines.append(
        "Gecmis yillarda eslesen kosu: "
        f"{history_data.get('matched_years', 0)}"
    )

    lines.append("ILK 5 AT:")

    for index, horse in enumerate(
        race_top_horses(race, 5),
        start=1,
    ):
        historical = (
            " | Ayni isimli gecmis kazanan"
            if horse.get("historical_match")
            else ""
        )

        lines.append(
            f"{index}. {horse['name']} "
            f"| Puan: {horse['score']:.1f} "
            f"| Cinsiyet: {horse.get('gender', '-')} "
            f"| HP: {horse.get('hp') if horse.get('hp') is not None else '-'} "
            f"| Kilo: {horse.get('weight') if horse.get('weight') is not None else '-'} "
            f"| Jokey: {horse.get('jockey', '-')} "
            f"{historical}"
        )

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
    lines = [
        f"TJK AT YARISI ANALIZI v{VERSION}",
        f"Tarih: {now_tr().strftime('%d.%m.%Y')}",
        "Veri kaynagi: tjkbulten.com",
        "Gecmis karsilastirma: Son 5 yil",
        "Eslesme: Hipodrom + kosu no + sart + mesafe + pist",
        "Cinsiyet gruplari: Disi / erkek ayri",
        "",
        f"Analiz edilen kosu: {len(races)}",
        f"Kontrol edilen hipodrom: {len(TRACKS)}",
        "",
    ]

    if not races:
        lines.extend([
            "PROGRAM VERISI OKUNAMADI.",
            "At veya kosu bilgisi uydurulmadi.",
            "Web sayfasi kontrol edildi ancak at tabloları "
            "ayristirilamadi.",
        ])

    for race in races:
        key = race_history_key(race)

        history_data = history.get(
            key,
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
        lines.append(
            f"Hipodrom: {coupon['track']}"
        )

        for item in coupon["races"]:
            lines.append(
                f"{item['race_no']}. kosu: "
                + " - ".join(item["horses"])
            )

        lines.append(
            f"Kolon sayisi: {coupon['combinations']}"
        )

        lines.append("Ornek butce: 100.00 TL")
        lines.append("Hesap varsayimi: 1 TL / kolon")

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
    lines.append("Puanlar kazanma olasiligi degildir.")
    lines.append("Gecmis yaris verisi gelecek sonucu garanti etmez.")
    lines.append("Gecmis eslesme, ayni isimli atin kesin ayni at oldugunu kanitlamaz.")
    lines.append("Siralı ikili tahmini yalnızca analiz sonucudur.")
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
                "Content-Type": "application/x-www-form-urlencoded"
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
                    print("Telegram API hatasi:", result[:500])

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
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        return state if isinstance(state, dict) else {}

    except Exception as exc:
        print(f"Durum dosyasi okunamadi: {exc}")
        return {}


def save_state(state):
    temporary = STATE_FILE + ".tmp"

    with open(temporary, "w", encoding="utf-8") as file:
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

    print("Analiz tarihi:", today.strftime("%d.%m.%Y"))

    print("\nHipodromlar:")
    for track in TRACKS:
        print("-", track)

    print("\nGunluk program indiriliyor...")

    races = fetch_today_program(today)

    print(f"\nToplam bulunan kosu: {len(races)}")

    history = {}

    if races:
        print("\nGecmis yaris verileri kontrol ediliyor...")

        history = collect_historical_results(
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

    report = build_report(races, history)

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
        print("Telegram gonderilemedi veya bilgiler tanimli degil.")

    print("\nAnaliz tamamlandi.")


if __name__ == "__main__":
    main()
