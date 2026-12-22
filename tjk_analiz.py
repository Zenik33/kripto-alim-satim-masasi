# ============================================================
# TJK AT YARIŞI ANALİZİ v5.4
# Yapılandırılmış yarış verisi + geçmiş 5 yıl karşılaştırması
# Gerçek bahis işlemi yapmaz.
# ============================================================

import os
import re
import json
import time
import html
import logging
import requests
from bs4 import BeautifulSoup
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlparse
from collections import defaultdict

VERSION = "5.4"
BASE_URL = "https://tjkbulten.com"
STATE_FILE = "tjk_history_cache.json"

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

TRACKS = [
    "Adana",
    "Ankara",
    "Antalya",
    "Bursa",
    "İstanbul",
    "İzmir",
    "Kocaeli",
]

EXCLUDED_TRACKS = ["Diyarbakır", "Elazığ", "Şanlıurfa"]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}

TIMEOUT = 25
REQUEST_DELAY = 0.35
HISTORY_YEARS = 5
MAX_HORSES_PER_RACE = 5
NEAR_GAP = 3.0

WEIGHTS = {
    "form": 35.0,
    "hp": 20.0,
    "jockey": 15.0,
    "track_distance": 20.0,
    "weight": 10.0,
}

HISTORY_BONUS_MAX = 15.0

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)


def normalize(value):
    value = html.unescape(str(value or "")).strip().lower()
    replacements = {
        "ı": "i", "İ": "i", "ş": "s", "ğ": "g",
        "ü": "u", "ö": "o", "ç": "c",
    }
    for old, new in replacements.items():
        value = value.replace(old, new)
    value = re.sub(r"\s+", " ", value)
    return value


def clean_text(value):
    return re.sub(r"\s+", " ", html.unescape(str(value or ""))).strip()


def number(value):
    if value is None:
        return None
    value = clean_text(value)
    if not value:
        return None
    value = value.replace("%", "").replace(",", ".")
    match = re.search(r"-?\d+(?:\.\d+)?", value)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def parse_distance(value):
    value = normalize(value)
    match = re.search(r"(\d{3,4})\s*m", value)
    if match:
        return int(match.group(1))
    match = re.search(r"\b(\d{3,4})\b", value)
    if match:
        distance = int(match.group(1))
        if 800 <= distance <= 4000:
            return distance
    return None


def parse_date(value):
    value = clean_text(value)
    formats = [
        "%d.%m.%Y",
        "%d/%m/%Y",
        "%Y-%m-%d",
        "%d-%m-%Y",
    ]
    for fmt in formats:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    match = re.search(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", value)
    if match:
        try:
            return datetime(
                int(match.group(3)),
                int(match.group(2)),
                int(match.group(1)),
            ).date()
        except ValueError:
            return None
    return None


def get_session():
    session = requests.Session()
    session.headers.update(HEADERS)
    return session


SESSION = get_session()


def fetch(url):
    try:
        response = SESSION.get(url, timeout=TIMEOUT)
        response.raise_for_status()
        if not response.encoding or response.encoding.lower() == "iso-8859-1":
            response.encoding = response.apparent_encoding
        time.sleep(REQUEST_DELAY)
        return response.text
    except Exception as exc:
        logging.warning("Sayfa alınamadı: %s | %s", url, exc)
        return None


def soup_from_url(url):
    source = fetch(url)
    if not source:
        return None
    return BeautifulSoup(source, "html.parser")


def get_page_links(soup, base_url=BASE_URL):
    links = []
    if not soup:
        return links
    for anchor in soup.select("a[href]"):
        href = anchor.get("href", "").strip()
        label = clean_text(anchor.get_text(" ", strip=True))
        if not href or href.startswith("#") or href.startswith("javascript:"):
            continue
        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)
        if parsed.netloc and "tjkbulten.com" not in parsed.netloc:
            continue
        links.append((label, absolute))
    return links


def discover_date_urls(target_date):
    date_text = target_date.strftime("%d.%m.%Y")
    iso_date = target_date.strftime("%Y-%m-%d")
    candidates = [
        f"{BASE_URL}/",
        f"{BASE_URL}/program",
        f"{BASE_URL}/yaris-programi",
        f"{BASE_URL}/gunluk-program",
        f"{BASE_URL}/program/{iso_date}",
        f"{BASE_URL}/program/{date_text}",
        f"{BASE_URL}/yaris-programi/{iso_date}",
        f"{BASE_URL}/yaris-programi/{date_text}",
    ]

    found = []
    seen = set()

    for url in candidates:
        source = fetch(url)
        if not source:
            continue

        page = BeautifulSoup(source, "html.parser")
        for label, link in get_page_links(page, url):
            combined = normalize(label + " " + link)
            if (
                iso_date in combined
                or date_text in combined
                or "program" in combined
                or "yaris" in combined
                or "bulten" in combined
            ):
                if link not in seen:
                    seen.add(link)
                    found.append(link)

        if target_date.strftime("%d.%m.%Y") in clean_text(page.get_text(" ", strip=True)):
            if url not in seen:
                seen.add(url)
                found.append(url)

    return found


def identify_track(text):
    normalized = normalize(text)
    for track in TRACKS:
        if normalize(track) in normalized:
            return track
    return None


def identify_surface(text):
    normalized = normalize(text)
    if "sentetik" in normalized:
        return "Sentetik"
    if "kum" in normalized:
        return "Kum"
    if "cim" in normalized or "çim" in text.lower():
        return "Çim"
    return None


def identify_gender(text):
    normalized = normalize(text)
    if re.search(r"\bdisi\b", normalized):
        return "Dişi"
    if re.search(r"\berkek\b", normalized):
        return "Erkek"
    if "disi" in normalized:
        return "Dişi"
    if "erkek" in normalized:
        return "Erkek"
    return None


def extract_race_number(text):
    normalized = normalize(text)
    patterns = [
        r"\b(\d{1,2})\s*\.?\s*kosu\b",
        r"\bkosu\s*(\d{1,2})\b",
        r"\brace\s*(\d{1,2})\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, normalized)
        if match:
            return int(match.group(1))
    return None


def extract_race_condition(text):
    normalized = normalize(text)
    patterns = [
        r"\bhandikap\s*[- ]?\s*\d+\b",
        r"\bsatis\s*[- ]?\s*\d+\b",
        r"\bmaiden\b",
        r"\bkv\s*[- ]?\s*\d+\b",
        r"\bgrup\s*[- ]?\s*[1-3]\b",
        r"\bşartli\s*[- ]?\s*\d+\b",
        r"\bsartli\s*[- ]?\s*\d+\b",
        r"\bkosu\s*[- ]?\s*\d+\b",
    ]
    found = []
    for pattern in patterns:
        match = re.search(pattern, normalized)
        if match:
            found.append(clean_text(match.group(0)))
    return " / ".join(dict.fromkeys(found)) if found else None


def extract_age_category(text):
    normalized = normalize(text)
    patterns = [
        r"\b(\d+)\s*yasli\b",
        r"\b(\d+)\s*yas ve yukari\b",
        r"\b(\d+)\s*yasindan buyuk\b",
        r"\b(\d+)\s*yas\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, normalized)
        if match:
            return match.group(0)
    if "3 yas ve yukari" in normalized:
        return "3 yaş ve yukarı"
    return None


def classify_race(text):
    return {
        "condition": extract_race_condition(text),
        "surface": identify_surface(text),
        "distance": parse_distance(text),
        "age_category": extract_age_category(text),
        "gender": identify_gender(text),
    }


def table_rows(table):
    rows = []
    for tr in table.select("tr"):
        cells = [
            clean_text(cell.get_text(" ", strip=True))
            for cell in tr.select("th,td")
        ]
        if cells:
            rows.append(cells)
    return rows


def find_header_index(rows):
    for index, row in enumerate(rows[:5]):
        joined = normalize(" ".join(row))
        if any(word in joined for word in [
            "at adi", "adi", "horse", "hp", "jokey", "kilo", "form"
        ]):
            return index
    return 0


def map_columns(header):
    columns = {}
    for index, label in enumerate(header):
        key = normalize(label)
        if any(x in key for x in ["at adi", "adi", "at"]):
            columns.setdefault("horse", index)
        if key == "hp" or "handikap puani" in key:
            columns.setdefault("hp", index)
        if "jokey" in key or "binici" in key:
            columns.setdefault("jockey", index)
        if "kilo" in key:
            columns.setdefault("weight", index)
        if "form" in key or "sonuclari" in key or "son 6" in key:
            columns.setdefault("form", index)
        if "yas" in key:
            columns.setdefault("age", index)
        if "kulvar" in key:
            columns.setdefault("draw", index)
        if "sahip" in key:
            columns.setdefault("owner", index)
    return columns


def safe_cell(row, columns, key):
    index = columns.get(key)
    if index is None or index >= len(row):
        return None
    value = clean_text(row[index])
    return value or None


def parse_form(value):
    if not value:
        return None
    value = normalize(value)
    digits = re.findall(r"[1-9]", value)
    if not digits:
        return None

    scores = []
    for digit in digits[-6:]:
        place = int(digit)
        if place == 1:
            scores.append(10.0)
        elif place == 2:
            scores.append(8.0)
        elif place == 3:
            scores.append(6.5)
        elif place == 4:
            scores.append(5.0)
        elif place == 5:
            scores.append(4.0)
        else:
            scores.append(2.5)

    return sum(scores) / len(scores)


def parse_horses_from_table(table):
    rows = table_rows(table)
    if len(rows) < 2:
        return []

    header_index = find_header_index(rows)
    header = rows[header_index]
    columns = map_columns(header)

    if "horse" not in columns:
        columns["horse"] = 1 if len(header) > 1 else 0

    horses = []
    for row in rows[header_index + 1:]:
        if len(row) <= columns["horse"]:
            continue

        horse_name = safe_cell(row, columns, "horse")
        if not horse_name:
            continue

        normalized_name = normalize(horse_name)
        if normalized_name in ["at adi", "adi", "horse", "isim"]:
            continue

        hp = number(safe_cell(row, columns, "hp"))
        weight = number(safe_cell(row, columns, "weight"))
        form_raw = safe_cell(row, columns, "form")
        jockey = safe_cell(row, columns, "jockey")
        age = safe_cell(row, columns, "age")
        draw = safe_cell(row, columns, "draw")

        horses.append({
            "name": horse_name,
            "hp": hp,
            "weight": weight,
            "form_raw": form_raw,
            "form_score": parse_form(form_raw),
            "jockey": jockey,
            "age": age,
            "draw": draw,
        })

    return horses


def extract_races_from_page(url, target_date):
    soup = soup_from_url(url)
    if not soup:
        return [], "Sayfa alınamadı"

    page_text = clean_text(soup.get_text(" ", strip=True))
    page_track = identify_track(page_text) or identify_track(url)

    if not page_track:
        return [], "Hipodrom adı belirlenemedi"

    races = []
    tables = soup.find_all("table")

    if not tables:
        return [], "Sayfada HTML tablo bulunamadı"

    current_race_number = None
    current_metadata = {}
    race_candidates = []

    for element in soup.find_all(["h1", "h2", "h3", "h4", "div", "table"]):
        if element.name == "table":
            horses = parse_horses_from_table(element)
            if not horses:
                continue

            context_parts = []
            for previous in element.find_all_previous(["h1", "h2", "h3", "h4", "p", "div"], limit=12):
                text = clean_text(previous.get_text(" ", strip=True))
                if text and len(text) < 500:
                    context_parts.append(text)

            context = " ".join(reversed(context_parts))
            race_number = extract_race_number(context)

            if not race_number:
                race_number = current_race_number

            if not race_number:
                race_number = len(race_candidates) + 1

            metadata = classify_race(context)
            race_candidates.append({
                "track": page_track,
                "date": target_date.isoformat(),
                "race_number": race_number,
                "metadata": metadata,
                "metadata_raw": context[:600],
                "horses": horses,
                "source_url": url,
            })

        else:
            text = clean_text(element.get_text(" ", strip=True))
            race_number = extract_race_number(text)
            if race_number:
                current_race_number = race_number
                current_metadata = classify_race(text)

    seen = set()
    for race in race_candidates:
        key = (race["track"], race["race_number"])
        if key in seen:
            continue
        seen.add(key)
        races.append(race)

    return races, None if races else "At listesi çıkarılamadı"


def discover_programs(target_date):
    urls = discover_date_urls(target_date)
    results = []
    seen = set()

    for url in urls:
        if url in seen:
            continue
        seen.add(url)

        track = identify_track(url)
        if track and track not in TRACKS:
            continue

        page = soup_from_url(url)
        if not page:
            continue

        text = clean_text(page.get_text(" ", strip=True))
        if target_date.strftime("%d.%m.%Y") not in text:
            if target_date.strftime("%Y-%m-%d") not in url:
                continue

        detected_track = identify_track(text) or track
        if detected_track in TRACKS:
            results.append((detected_track, url))

        for label, link in get_page_links(page, url):
            combined = normalize(label + " " + link)
            linked_track = identify_track(combined)
            if linked_track in TRACKS and link not in seen:
                seen.add(link)
                results.append((linked_track, link))

    unique = {}
    for track, url in results:
        unique.setdefault(track, url)
    return unique


def fetch_daily_program(target_date):
    programs = discover_programs(target_date)
    all_races = []
    track_status = {}

    for track in TRACKS:
        url = programs.get(track)
        if not url:
            track_status[track] = "Program bağlantısı bulunamadı"
            continue

        races, error = extract_races_from_page(url, target_date)
        if races:
            all_races.extend(races)
            track_status[track] = f"{len(races)} koşu okundu"
        else:
            track_status[track] = error or "Veri okunamadı"

    return all_races, track_status


def load_history_cache():
    if not os.path.exists(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            return json.load(file)
    except Exception:
        return {}


def save_history_cache(cache):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as file:
            json.dump(cache, file, ensure_ascii=False, indent=2)
    except Exception as exc:
        logging.warning("Geçmiş önbelleği kaydedilemedi: %s", exc)


def historical_search_urls(target_date):
    urls = [
        f"{BASE_URL}/arsiv",
        f"{BASE_URL}/arsiv/",
        f"{BASE_URL}/yaris-arsivi",
        f"{BASE_URL}/gecmis-yarislar",
        f"{BASE_URL}/sonuclar",
    ]

    for year in range(target_date.year - 1, target_date.year - HISTORY_YEARS - 1, -1):
        urls.extend([
            f"{BASE_URL}/arsiv/{year}",
            f"{BASE_URL}/sonuclar/{year}",
        ])

    return urls


def find_archive_links(target_date):
    links = []
    seen = set()

    for url in historical_search_urls(target_date):
        soup = soup_from_url(url)
        if not soup:
            continue

        for label, link in get_page_links(soup, url):
            combined = normalize(label + " " + link)
            date_match = (
                target_date.strftime("%d.%m") in combined
                or target_date.strftime("%d-%m") in combined
                or target_date.strftime("%m-%d") in combined
            )
            archive_match = any(word in combined for word in [
                "arsiv", "sonuc", "yaris", "program", "bulten"
            ])

            if archive_match or date_match:
                if link not in seen:
                    seen.add(link)
                    links.append(link)

    return links


def historical_race_match(candidate, target):
    if candidate.get("track") != target.get("track"):
        return False, "Hipodrom farklı"

    if candidate.get("race_number") != target.get("race_number"):
        return False, "Koşu numarası farklı"

    cm = candidate.get("metadata", {})
    tm = target.get("metadata", {})

    required_fields = [
        "condition",
        "surface",
        "distance",
        "age_category",
    ]

    for field in required_fields:
        if not cm.get(field) or not tm.get(field):
            return False, f"{field} bilgisi eksik"
        if normalize(cm[field]) != normalize(tm[field]):
            return False, f"{field} farklı"

    # Cinsiyet karşılaştırması ayrı tutulur.
    # Dişi ve erkek yarışlarının istatistikleri birbirine karıştırılmaz.
    if not cm.get("gender") or not tm.get("gender"):
        return False, "Cinsiyet bilgisi eksik"

    if normalize(cm["gender"]) != normalize(tm["gender"]):
        return False, "Cinsiyet farklı"

    return True, "Tam eşleşme"


def extract_winner_from_page(url):
    soup = soup_from_url(url)
    if not soup:
        return None

    text = clean_text(soup.get_text(" ", strip=True))
    tables = soup.find_all("table")

    for table in tables:
        rows = table_rows(table)
        if len(rows) < 2:
            continue

        header_index = find_header_index(rows)
        columns = map_columns(rows[header_index])

        winner_index = None
        for index, label in enumerate(rows[header_index]):
            key = normalize(label)
            if any(word in key for word in ["sira", "derece", "sonuc", "bitis"]):
                winner_index = index
                break

        horse_index = columns.get("horse")
        if horse_index is None:
            continue

        for row in rows[header_index + 1:]:
            if horse_index >= len(row):
                continue

            horse = clean_text(row[horse_index])
            if not horse:
                continue

            if winner_index is not None and winner_index < len(row):
                position = number(row[winner_index])
                if position == 1:
                    return horse

            joined = normalize(" ".join(row))
            if re.search(r"\b1\b", joined) and any(
                word in joined for word in ["birinci", "kazanan", "1."]
            ):
                return horse

    winner_patterns = [
        r"kazanan\s*[:\-]\s*([A-ZÇĞİÖŞÜa-zçğıöşü0-9 ]+)",
        r"birinci\s*[:\-]\s*([A-ZÇĞİÖŞÜa-zçğıöşü0-9 ]+)",
    ]
    for pattern in winner_patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return clean_text(match.group(1))

    return None


def historical_archive_audit(target_race, target_date, cache):
    key = (
        f"{target_date.isoformat()}|{target_race['track']}|"
        f"{target_race['race_number']}|"
        f"{json.dumps(target_race.get('metadata', {}), ensure_ascii=False, sort_keys=True)}"
    )

    if key in cache:
        return cache[key]

    result = {
        "checked": 0,
        "matched": 0,
        "winner_missing": 0,
        "winner_counts": {},
        "gender": target_race.get("metadata", {}).get("gender"),
        "reason": None,
    }

    archive_links = find_archive_links(target_date)

    if not archive_links:
        result["reason"] = "Geçmiş yarış arşiv bağlantısı bulunamadı"
        cache[key] = result
        return result

    matched_winners = defaultdict(int)
    start_date = target_date - timedelta(days=HISTORY_YEARS * 365)

    for url in archive_links:
        soup = soup_from_url(url)
        if not soup:
            continue

        page_text = clean_text(soup.get_text(" ", strip=True))
        archive_date = parse_date(page_text)

        if archive_date and not (start_date <= archive_date < target_date):
            continue

        track = identify_track(page_text) or identify_track(url)
        if not track:
            continue

        race_number = extract_race_number(page_text)
        if not race_number:
            continue

        metadata = classify_race(page_text)

        candidate = {
            "track": track,
            "race_number": race_number,
            "metadata": metadata,
        }

        result["checked"] += 1
        matched, reason = historical_race_match(candidate, target_race)
        if not matched:
            continue

        result["matched"] += 1
        winner = extract_winner_from_page(url)

        if winner:
            matched_winners[normalize(winner)] += 1
        else:
            result["winner_missing"] += 1

    result["winner_counts"] = dict(matched_winners)

    if result["matched"] == 0:
        result["reason"] = "Aynı hipodrom, koşu numarası ve tüm şartlarla tam eşleşme bulunamadı"
    elif not matched_winners:
        result["reason"] = "Eşleşen arşiv sayfalarında kazanan bilgisi okunamadı"

    cache[key] = result
    return result


def score_form(horse):
    value = horse.get("form_score")
    if value is None:
        return None
    return max(0.0, min(100.0, value * 10.0))


def score_hp(horse, field_horses):
    hp = horse.get("hp")
    if hp is None:
        return None

    values = [h.get("hp") for h in field_horses if h.get("hp") is not None]
    if len(values) < 2:
        return None

    minimum = min(values)
    maximum = max(values)
    if maximum == minimum:
        return 70.0

    return 40.0 + ((hp - minimum) / (maximum - minimum)) * 60.0


def score_weight(horse, field_horses):
    weight = horse.get("weight")
    values = [
        h.get("weight")
        for h in field_horses
        if h.get("weight") is not None
    ]

    if weight is None or len(values) < 2:
        return None

    minimum = min(values)
    maximum = max(values)
    if maximum == minimum:
        return 70.0

    # Daha düşük kilo tek başına kesin avantaj değildir.
    # Sadece aynı koşudaki göreli farkı sınırlı ölçüde puanlar.
    return 60.0 + ((maximum - weight) / (maximum - minimum)) * 20.0


def get_jockey_statistics(jockey, track, surface, distance, target_date):
    # Kaynakta jokey geçmiş performansı okunabilir biçimde yoksa
    # istatistik üretilmez. Tahmini veriyle doldurulmaz.
    return {
        "available": False,
        "races": 0,
        "wins": 0,
        "score": None,
        "reason": "Son 30 yarışlık jokey geçmişi doğrulanabilir biçimde alınamadı",
    }


def get_track_distance_statistics(horse_name, track, surface, distance, target_date):
    # Aynı pist ve aynı zeminde, mesafe farkı en fazla 200 metre
    # olacak şekilde doğrulanmış geçmiş sonuçlar gerekir.
    # Bu veriler alınamadığında puan verilmez.
    return {
        "available": False,
        "starts": 0,
        "wins": 0,
        "score": None,
        "reason": "Aynı pist/zemin ve ±200 m mesafe geçmişi okunamadı",
    }


def history_score_for_horse(horse, audit):
    if not audit or audit.get("matched", 0) <= 0:
        return None

    counts = audit.get("winner_counts", {})
    if not counts:
        return None

    total = sum(counts.values())
    if total <= 0:
        return None

    wins = counts.get(normalize(horse["name"]), 0)
    rate = wins / total
    return min(HISTORY_BONUS_MAX, rate * HISTORY_BONUS_MAX)


def weighted_score(scores, weights):
    available = []
    for key, weight in weights.items():
        value = scores.get(key)
        if value is not None:
            available.append((value, weight))

    if not available:
        return None, 0.0

    total_weight = sum(weight for _, weight in available)
    if total_weight <= 0:
        return None, 0.0

    result = sum(value * weight for value, weight in available) / total_weight
    coverage = total_weight / sum(weights.values()) * 100.0
    return round(result, 2), round(coverage, 1)


def score_race(race, cache):
    horses = race.get("horses", [])

    # Form ve HP yoksa at puanlamaya alınmaz.
    ranked = []
    excluded = 0

    audit = historical_archive_audit(
        race,
        datetime.fromisoformat(race["date"]).date(),
        cache,
    )

    for horse in horses:
        form_score = score_form(horse)
        hp_score = score_hp(horse, horses)

        if form_score is None or hp_score is None:
            excluded += 1
            continue

        jockey_stats = get_jockey_statistics(
            horse.get("jockey"),
            race["track"],
            race["metadata"].get("surface"),
            race["metadata"].get("distance"),
            datetime.fromisoformat(race["date"]).date(),
        )

        track_stats = get_track_distance_statistics(
            horse["name"],
            race["track"],
            race["metadata"].get("surface"),
            race["metadata"].get("distance"),
            datetime.fromisoformat(race["date"]).date(),
        )

        scores = {
            "form": form_score,
            "hp": hp_score,
            "jockey": jockey_stats.get("score"),
            "track_distance": track_stats.get("score"),
            "weight": score_weight(horse, horses),
        }

        base_score, coverage = weighted_score(scores, WEIGHTS)
        if base_score is None:
            excluded += 1
            continue

        history_bonus = history_score_for_horse(horse, audit)
        if history_bonus is not None:
            final_score = min(100.0, base_score * 0.90 + history_bonus)
            history_used = True
        else:
            final_score = base_score
            history_used = False

        available_count = sum(value is not None for value in scores.values())

        if coverage >= 85 and available_count >= 4:
            confidence = "Yüksek veri"
        elif coverage >= 60 and available_count >= 3:
            confidence = "Orta veri"
        else:
            confidence = "Düşük veri"

        ranked.append({
            **horse,
            "scores": scores,
            "base_score": round(base_score, 2),
            "final_score": round(final_score, 2),
            "coverage": coverage,
            "confidence": confidence,
            "jockey_stats": jockey_stats,
            "track_stats": track_stats,
            "history_bonus": history_bonus,
            "history_used": history_used,
        })

    ranked.sort(key=lambda item: item["final_score"], reverse=True)

    for index, horse in enumerate(ranked, 1):
        horse["rank"] = index

    return {
        **race,
        "ranked": ranked,
        "excluded": excluded,
        "history_audit": audit,
    }


def format_horse(horse):
    name = horse["name"]
    score = horse["final_score"]
    confidence = horse["confidence"]

    details = []
    if horse.get("jockey"):
        details.append(f"Jokey: {horse['jockey']}")
    if horse.get("hp") is not None:
        details.append(f"HP: {horse['hp']:g}")
    if horse.get("weight") is not None:
        details.append(f"Kilo: {horse['weight']:g}")
    if horse.get("form_raw"):
        details.append(f"Form: {horse['form_raw']}")

    detail_text = " | ".join(details)
    return f"{horse['rank']}. {name} — {score:.1f} puan ({confidence})\n   {detail_text}"


def race_metadata_text(race):
    metadata = race.get("metadata", {})
    parts = [
        f"Şart: {metadata.get('condition') or 'Bilinmiyor'}",
        f"Zemin: {metadata.get('surface') or 'Bilinmiyor'}",
        f"Mesafe: {str(metadata.get('distance')) + ' m' if metadata.get('distance') else 'Bilinmiyor'}",
        f"Yaş: {metadata.get('age_category') or 'Bilinmiyor'}",
        f"Cinsiyet: {metadata.get('gender') or 'Bilinmiyor'}",
    ]
    return " | ".join(parts)


def make_race_report(race):
    lines = [
        f"🏇 {race['track']} — {race['race_number']}. Koşu",
        race_metadata_text(race),
    ]

    ranked = race.get("ranked", [])
    if not ranked:
        lines.append("Yeterli doğrulanmış form ve HP verisi bulunamadı; sıralama üretilmedi.")
        return "\n".join(lines)

    lines.append("İlk sıralama:")
    for horse in ranked[:MAX_HORSES_PER_RACE]:
        lines.append(format_horse(horse))

    if len(ranked) > 1:
        leader = ranked[0]["final_score"]
        close = [
            horse for horse in ranked[1:]
            if leader - horse["final_score"] <= NEAR_GAP
        ]
        if close:
            names = ", ".join(horse["name"] for horse in close)
            lines.append(f"Yakın rakipler (fark ≤ {NEAR_GAP:.1f}): {names}")

    audit = race.get("history_audit", {})
    lines.append(
        "Geçmiş eşleşme: "
        f"{audit.get('matched', 0)} tam eşleşme / "
        f"{audit.get('checked', 0)} kontrol"
    )

    if audit.get("reason"):
        lines.append(f"Geçmiş notu: {audit['reason']}")
    elif audit.get("matched", 0) > 0:
        lines.append("Geçmiş puanı yalnızca tam eşleşen kayıt varsa uygulanmıştır.")

    for horse in ranked[:3]:
        jockey = horse.get("jockey_stats", {})
        track_stats = horse.get("track_stats", {})
        lines.append(
            f"Veri kontrolü — {horse['name']}: "
            f"Jokey istatistiği: {'Var' if jockey.get('available') else 'Yok'}; "
            f"Pist/mesafe istatistiği: {'Var' if track_stats.get('available') else 'Yok'}"
        )

    return "\n".join(lines)


def generate_six_leg_ticket(scored_races, budget=100.0):
    # Günün ilk uygun hipodromundaki ardışık 6 koşu seçilir.
    by_track = defaultdict(list)
    for race in scored_races:
        if race.get("ranked"):
            by_track[race["track"]].append(race)

    selected_track = None
    selected_races = None

    for track in TRACKS:
        races = sorted(by_track.get(track, []), key=lambda x: x["race_number"])
        if len(races) >= 6:
            selected_track = track
            selected_races = races[:6]
            break

    if not selected_races:
        return (
            "Örnek Altılı Ganyan: Aynı hipodromda 6 uygun koşu bulunamadı.",
            None,
        )

    legs = []
    for race in selected_races:
        ranked = race["ranked"]
        # Birinci tercih ve puan farkı yakın olan adaylar.
        picks = [ranked[0]["name"]]
        for horse in ranked[1:]:
            if ranked[0]["final_score"] - horse["final_score"] <= 5.0:
                picks.append(horse["name"])
            if len(picks) >= 3:
                break
        legs.append(picks)

    combinations = 1
    for leg in legs:
        combinations *= len(leg)

    if combinations <= 0:
        return "Örnek Altılı Ganyan oluşturulamadı.", None

    per_combination = budget / combinations
    exact_total = per_combination * combinations

    lines = [
        f"🎟️ ÖRNEK ALTILI GANYAN — {selected_track}",
        "Gerçek bahis değildir; yalnızca model örneğidir.",
    ]

    for index, (race, picks) in enumerate(zip(selected_races, legs), 1):
        lines.append(
            f"{index}. ayak ({race['race_number']}. koşu): "
            + " - ".join(picks)
        )

    lines.extend([
        f"Kolon sayısı: {combinations}",
        f"Kolon başı teorik tutar: {per_combination:.6f} TL",
        f"Toplam örnek bütçe: {exact_total:.2f} TL",
        "Not: Tutar matematiksel örnektir; bahis oynanmaz.",
    ])

    return "\n".join(lines), {
        "track": selected_track,
        "legs": legs,
        "combinations": combinations,
        "per_combination": per_combination,
        "total": exact_total,
    }


def generate_ordered_double(scored_races):
    candidates = []

    for race in scored_races:
        ranked = race.get("ranked", [])
        if len(ranked) < 2:
            continue

        first = ranked[0]
        second = ranked[1]
        alternative = ranked[2] if len(ranked) > 2 else None

        gap = first["final_score"] - second["final_score"]
        candidates.append((gap, race, first, second, alternative))

    if not candidates:
        return "Sıralı İkili: Yeterli veri bulunan koşu yok."

    # En yakın ilk iki atın bulunduğu koşu seçilir.
    candidates.sort(key=lambda item: item[0])
    _, race, first, second, alternative = candidates[0]

    lines = [
        "🥇 EN GÜÇLÜ SIRALI İKİLİ TAHMİNİ",
        f"{race['track']} — {race['race_number']}. Koşu",
        f"1. sıra: {first['name']}",
        f"2. sıra: {second['name']}",
    ]

    if alternative:
        lines.append(f"Alternatif at: {alternative['name']}")

    lines.append("Bu bir model tahminidir; garanti veya gerçek bahis değildir.")
    return "\n".join(lines)


def build_report(target_date, races, track_status, cache):
    scored_races = [score_race(race, cache) for race in races]

    total_horses = sum(len(race.get("horses", [])) for race in races)
    ranked_horses = sum(len(race.get("ranked", [])) for race in scored_races)
    excluded_horses = sum(race.get("excluded", 0) for race in scored_races)

    lines = [
        f"TJK AT YARIŞI ANALİZİ v{VERSION}",
        f"Tarih: {target_date.strftime('%d.%m.%Y')}",
        "Veri kaynağı: tjkbulten.com yapılandırılmış yarış sayfaları",
        "Puanlar kazanma olasılığı değildir.",
        "Gerçek bahis işlemi yapılmaz; sonuç garantisi verilmez.",
        "Geçmiş analiz: Son 5 yıl, aynı hipodrom, aynı koşu numarası ve aynı yarış şartları.",
        "Cinsiyet istatistikleri ayrı değerlendirilir.",
        "Form ve HP verisi olmayan at sıralamaya alınmaz.",
        "Eksik jokey/pist verisi tahmin edilmez veya uydurulmaz.",
        "-" * 35,
        f"Okunan koşu: {len(scored_races)}",
        f"Okunan at: {total_horses}",
        f"Sıralanan at: {ranked_horses}",
        f"Yeterli veri olmadığı için dışarıda kalan at: {excluded_horses}",
        "",
        "HİPODROM VERİ DURUMU",
    ]

    for track in TRACKS:
        lines.append(f"{track}: {track_status.get(track, 'Veri yok')}")

    lines.extend(["", "KOŞU ANALİZLERİ"])

    for race in sorted(
        scored_races,
        key=lambda item: (TRACKS.index(item["track"]), item["race_number"]),
    ):
        lines.append("")
        lines.append(make_race_report(race))

    ticket_text, ticket_data = generate_six_leg_ticket(scored_races, 100.0)
    lines.extend(["", ticket_text, "", generate_ordered_double(scored_races)])

    lines.extend([
        "",
        "-" * 35,
        "ÖNEMLİ UYARI",
        "Puanlar istatistiksel sıralama değeridir; kazanma yüzdesi değildir.",
        "Eksik veri bulunan koşulda güven düzeyi düşürülür.",
        "Geçmiş yarış eşleşmesi tam değilse geçmiş puanı verilmez.",
        "Bu rapor bilgilendirme ve örnek analiz amaçlıdır.",
    ])

    report = "\n".join(lines)
    return report, scored_races, ticket_data


def split_telegram_message(text, limit=3900):
    chunks = []
    current = ""

    for line in text.splitlines():
        candidate = current + ("\n" if current else "") + line
        if len(candidate) > limit:
            if current:
                chunks.append(current)
            current = line
        else:
            current = candidate

    if current:
        chunks.append(current)

    return chunks


def send_telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        logging.warning("Telegram bilgileri eksik; rapor konsola yazılacak.")
        print(message)
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"

    success = True
    for chunk in split_telegram_message(message):
        try:
            response = requests.post(
                url,
                data={
                    "chat_id": TELEGRAM_CHAT_ID,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )
            response.raise_for_status()
            data = response.json()
            if not data.get("ok"):
                success = False
                logging.error("Telegram gönderim hatası: %s", data)
        except Exception as exc:
            success = False
            logging.error("Telegram mesajı gönderilemedi: %s", exc)

    return success


def main():
    target_date = datetime.now().date()

    logging.info("TJK analiz başlıyor: %s", target_date)

    cache = load_history_cache()
    races, track_status = fetch_daily_program(target_date)

    if not races:
        report = (
            f"TJK AT YARIŞI ANALİZİ v{VERSION}\n"
            f"Tarih: {target_date.strftime('%d.%m.%Y')}\n"
            "Program verisi okunamadı.\n"
            "Tahmin üretilmedi; eksik veri uydurulmadı.\n\n"
            "Hipodrom durumları:\n"
            + "\n".join(
                f"{track}: {track_status.get(track, 'Veri yok')}"
                for track in TRACKS
            )
        )
        send_telegram(report)
        save_history_cache(cache)
        return

    report, scored_races, ticket_data = build_report(
        target_date,
        races,
        track_status,
        cache,
    )

    save_history_cache(cache)
    send_telegram(report)

    logging.info(
        "Analiz tamamlandı. Koşu=%s At=%s",
        len(scored_races),
        sum(len(race.get("horses", [])) for race in scored_races),
    )


if __name__ == "__main__":
    main()
