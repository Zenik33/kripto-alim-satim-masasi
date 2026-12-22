
# -*- coding: utf-8 -*-
# ============================================================
# TJK ANALIZ BOTU v2.1
# GUNLUK YARIS PROGRAMI | TABLO TABANLI VERI OKUMA
# YEREL KOSU BILGISI OKUMA
# AT ISMI / TAKI / SOY BILGISI AYIRMA
# HP + SON 6 FORM PUANLAMASI
# 100 TL ORNEK ALTILI GANYAN
# TEK EN GUCLU SIRALI IKILI
# TELEGRAM GONDERIMI VE HATA TOLERANSI
# GERCEK BAHIS YOKTUR
# ============================================================

import os
import re
import json
import time
import requests
from datetime import datetime
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup

VERSION = "2.1"
BASE_URL = "https://tjkbulten.com"

TRACKS = {
    "ADANA": "adana",
    "ANKARA": "ankara",
    "ANTALYA": "antalya",
    "BURSA": "bursa",
    "ISTANBUL": "istanbul",
    "IZMIR": "izmir",
    "KOCAELI": "kocaeli",
}

BUDGET = 100.0
UNIT_PRICE = 1.25
MAX_COMBINATIONS = int(BUDGET / UNIT_PRICE)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}

session = requests.Session()
session.headers.update(HEADERS)


# ============================================================
# TEMEL YARDIMCILAR
# ============================================================

def normalize(text):
    text = str(text or "").strip()

    replacements = {
        "İ": "I", "ı": "i",
        "Ş": "S", "ş": "s",
        "Ğ": "G", "ğ": "g",
        "Ü": "U", "ü": "u",
        "Ö": "O", "ö": "o",
        "Ç": "C", "ç": "c",
    }

    for old, new in replacements.items():
        text = text.replace(old, new)

    return re.sub(r"\s+", " ", text).strip()


def clean_text(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def parse_number(value):
    value = clean_text(value)

    if not value or value in ("-", "—", "–", "None"):
        return None

    value = value.replace(",", ".")

    match = re.search(r"-?\d+(?:\.\d+)?", value)

    if not match:
        return None

    try:
        return float(match.group(0))
    except (ValueError, TypeError):
        return None


def normalize_header(value):
    return normalize(value).lower().replace(".", "").strip()


def find_column(headers, alternatives):
    normalized_headers = [
        normalize_header(value)
        for value in headers
    ]

    # Önce tam eşleşme.
    for alternative in alternatives:
        target = normalize_header(alternative)

        for index, header in enumerate(normalized_headers):
            if header == target:
                return index

    # Sonra kontrollü kısmi eşleşme.
    for alternative in alternatives:
        target = normalize_header(alternative)

        for index, header in enumerate(normalized_headers):
            if target and target in header:
                return index

    return None


# ============================================================
# FORM VE PUANLAMA
# ============================================================

def parse_form(value):
    value = clean_text(value)

    if not value:
        return []

    # -9 gibi değerleri de tek sonuç olarak ele al.
    matches = re.findall(r"(?<!\d)-?\d+(?!\d)", value)

    results = []

    for item in matches[-6:]:
        try:
            number = abs(int(item))
            results.append(number)
        except ValueError:
            continue

    return results


def form_score(form):
    if not form:
        return None

    weights = list(range(1, len(form) + 1))

    points_map = {
        1: 100,
        2: 82,
        3: 68,
        4: 55,
        5: 43,
        6: 32,
        7: 22,
        8: 12,
    }

    total = 0
    weight_total = 0

    for result, weight in zip(form, weights):
        points = points_map.get(result, 5)

        total += points * weight
        weight_total += weight

    if weight_total == 0:
        return None

    return total / weight_total


def score_race(horses):
    hp_values = [
        horse["hp"]
        for horse in horses
        if horse["hp"] is not None
    ]

    point_values = [
        horse["point"]
        for horse in horses
        if horse["point"] is not None
    ]

    max_hp = max(hp_values) if hp_values else None
    min_hp = min(hp_values) if hp_values else None

    max_point = max(point_values) if point_values else None
    min_point = min(point_values) if point_values else None

    for horse in horses:
        components = []

        # Form puanı.
        fs = form_score(horse["form"])

        if fs is not None:
            components.append((fs, 0.60))

        # Handikap puanı.
        hp = horse["hp"]

        if hp is not None and max_hp is not None:
            if max_hp == min_hp:
                hp_normalized = 70.0
            else:
                hp_normalized = (
                    50.0
                    + 50.0 * (hp - min_hp) / (max_hp - min_hp)
                )

            components.append((hp_normalized, 0.40))

        # Kaynak puanı varsa sınırlı yardımcı katkı.
        if (
            horse["point"] is not None
            and max_point is not None
            and components
        ):
            if max_point == min_point:
                point_normalized = 70.0
            else:
                point_normalized = (
                    50.0
                    + 50.0
                    * (horse["point"] - min_point)
                    / (max_point - min_point)
                )

            components.append((point_normalized, 0.10))

        if not components:
            horse["score"] = None
            continue

        total_weight = sum(
            weight for _, weight in components
        )

        if total_weight <= 0:
            horse["score"] = None
            continue

        horse["score"] = round(
            sum(
                value * weight
                for value, weight in components
            ) / total_weight,
            2
        )

    horses.sort(
        key=lambda horse: (
            horse["score"] is not None,
            horse["score"]
            if horse["score"] is not None
            else -1
        ),
        reverse=True
    )

    return horses


# ============================================================
# AT ISMI TEMIZLEME
# ============================================================

def parse_horse_name(value):
    value = clean_text(value)

    # Hücre içinde at adına ait bağlantı metni varsa
    # mümkün olduğunca önce onu kullan.
    value = re.sub(
        r"^\s*\d+\s*[.)-]?\s*",
        "",
        value
    )

    # Takı açıklaması başladığında devamını at.
    gear_patterns = [
        r"(?:KG|DB|SKG|SK|GKR)\s*(?="
        r"Kapalı|Dil Bağı|Starta|K Kulaklık|"
        r"Göz Koruyucu|Önden Giriş"
        r")",

        r"Kapalı Gözlük",
        r"Dil Bağı",
        r"Starta Kadar",
        r"K Kulaklık",
        r"Göz Koruyucu",
        r"Önden Giriş",
        r"\bÖG\b",
    ]

    cut_positions = []

    for pattern in gear_patterns:
        match = re.search(
            pattern,
            value,
            flags=re.IGNORECASE
        )

        if match:
            cut_positions.append(match.start())

    if cut_positions:
        value = value[:min(cut_positions)]

    # Bazı sayfalarda takı kısaltmaları doğrudan at adına bitişik.
    value = re.sub(
        r"(?:KG|DB|SKG|SK|GKR)$",
        "",
        value,
        flags=re.IGNORECASE
    )

    # Pedigri bilgisi genellikle tire ile ayrılır.
    # At adında boşluklu isimleri korumak için yalnızca
    # tireden sonraki soy bilgisini temizle.
    if "-" in value:
        value = value.split("-", 1)[0]

    value = re.sub(r"₺.*$", "", value)

    return clean_text(value)


def get_horse_name_from_cell(cell):
    # At adına ait bağlantı varsa bağlantı metnini tercih et.
    # Böylece takı ve soy bilgisi at adına karışmaz.
    links = cell.find_all("a")

    for link in links:
        link_text = clean_text(
            link.get_text(" ", strip=True)
        )

        link_text = re.sub(
            r"^\s*\d+\s*[.)-]?\s*",
            "",
            link_text
        )

        if len(link_text) >= 2:
            cleaned = parse_horse_name(link_text)

            if cleaned:
                return cleaned

    return parse_horse_name(
        cell.get_text(" ", strip=True)
    )


# ============================================================
# AT SATIRI OKUMA
# ============================================================

def parse_horse_row(row, headers):
    cells = row.find_all(
        ["td", "th"],
        recursive=False
    )

    if not cells:
        return None

    values = [
        clean_text(cell.get_text(" ", strip=True))
        for cell in cells
    ]

    no_col = find_column(
        headers,
        ["No", "Forma No", "At No"]
    )

    name_col = find_column(
        headers,
        ["At İsmi", "At Adı", "At"]
    )

    age_col = find_column(
        headers,
        ["Yaş"]
    )

    weight_col = find_column(
        headers,
        ["Kilo", "Siklet"]
    )

    jockey_col = find_column(
        headers,
        ["Jokey"]
    )

    start_col = find_column(
        headers,
        ["St", "Start"]
    )

    form_col = find_column(
        headers,
        ["Son 6", "Son 6 Y.", "Form"]
    )

    hp_col = find_column(
        headers,
        ["Hnd", "HP", "Handikap"]
    )

    point_col = find_column(
        headers,
        ["Puan"]
    )

    if name_col is None or name_col >= len(cells):
        return None

    name = get_horse_name_from_cell(
        cells[name_col]
    )

    if not name or len(name) < 2:
        return None

    number = None

    if no_col is not None and no_col < len(values):
        number = parse_number(values[no_col])

    if number is None:
        match = re.match(
            r"^\s*(\d+)",
            values[name_col]
        )

        if match:
            number = float(match.group(1))

    if number is None:
        return None

    if number < 1 or number > 30:
        return None

    weight = (
        parse_number(values[weight_col])
        if weight_col is not None
        and weight_col < len(values)
        else None
    )

    hp = (
        parse_number(values[hp_col])
        if hp_col is not None
        and hp_col < len(values)
        else None
    )

    point = (
        parse_number(values[point_col])
        if point_col is not None
        and point_col < len(values)
        else None
    )

    start = (
        clean_text(values[start_col])
        if start_col is not None
        and start_col < len(values)
        else ""
    )

    form = (
        parse_form(values[form_col])
        if form_col is not None
        and form_col < len(values)
        else []
    )

    jockey = (
        clean_text(values[jockey_col])
        if jockey_col is not None
        and jockey_col < len(values)
        else ""
    )

    age = (
        clean_text(values[age_col])
        if age_col is not None
        and age_col < len(values)
        else ""
    )

    return {
        "number": int(number),
        "name": name,
        "age": age,
        "weight": weight,
        "jockey": jockey,
        "start": start,
        "hp": hp,
        "form": form,
        "point": point,
        "score": None,
    }


# ============================================================
# SAYFA ERISIMI
# ============================================================

def get_page(track_slug, date_slug):
    urls = [
        f"{BASE_URL}/{track_slug}/{date_slug}",
        f"{BASE_URL}/{track_slug}",
    ]

    last_error = "Sayfa bulunamadı"

    for url in urls:
        try:
            response = session.get(
                url,
                timeout=25
            )

            if response.status_code == 404:
                last_error = (
                    "Bu tarihte program sayfası bulunamadı"
                )
                continue

            response.raise_for_status()

            if len(response.text) < 1000:
                last_error = "Sayfa içeriği yetersiz"
                continue

            return response.text, url

        except requests.RequestException as exc:
            last_error = str(exc)

    raise RuntimeError(last_error)


# ============================================================
# KOSU BILGISI
# ============================================================

def get_race_context(table):
    """
    Yalnızca mevcut yarış tablosundan önceki metni alır.
    Önceki yarışın at tablosuna ulaştığında durur.
    Böylece sayfanın tamamındaki pist bilgileri birbirine karışmaz.
    """

    context_parts = []

    for element in table.previous_elements:
        # Önceki tabloya gelindiğinde dur.
        if getattr(element, "name", None) == "table":
            break

        if isinstance(element, str):
            value = clean_text(element)

            if value:
                context_parts.append(value)

        elif getattr(element, "name", None) in (
            "h1", "h2", "h3", "h4", "p", "div", "span"
        ):
            value = clean_text(
                element.get_text(" ", strip=True)
            )

            if value:
                context_parts.append(value)

    # En yakın metinlerin sırası korunur.
    context_parts.reverse()

    return clean_text(" ".join(context_parts))


def get_race_info(table, race_number):
    info = {
        "number": race_number,
        "time": "",
        "distance": "",
        "surface": "",
        "race_type": "",
        "expected_horses": None,
        "sixfold_start": False,
        "horses": [],
        "source": "",
        "data_warning": "",
    }

    context = get_race_context(table)
    normalized = normalize(context).lower()

    # Saat: mevcut yarışın yerel metnindeki son saat.
    time_matches = re.findall(
        r"\b(\d{1,2}:\d{2})\b",
        context
    )

    if time_matches:
        info["time"] = time_matches[-1]

    # Mesafe: mevcut yarışın yerel metnindeki son mesafe.
    distance_matches = re.findall(
        r"\b(\d{3,4})\s*m\b",
        normalized,
        flags=re.IGNORECASE
    )

    if distance_matches:
        info["distance"] = (
            distance_matches[-1] + " m"
        )

    # Pist bilgisi: metinde en son geçen pist türü.
    surface_matches = list(
        re.finditer(
            r"\b(sentetik|kum|cim)\b",
            normalized,
            flags=re.IGNORECASE
        )
    )

    if surface_matches:
        surface = surface_matches[-1].group(1)

        if surface == "cim":
            info["surface"] = "Çim"
        elif surface == "kum":
            info["surface"] = "Kum"
        elif surface == "sentetik":
            info["surface"] = "Sentetik"

    # Beklenen at sayısı.
    # Örnek: "15:00 · 545.000 ikramiye · 8 at"
    count_matches = re.findall(
        r"[·|]\s*(\d{1,2})\s*at\b",
        normalized
    )

    if count_matches:
        info["expected_horses"] = int(
            count_matches[-1]
        )

    # Altılı başlangıcı yalnızca bu koşunun
    # kendi bağlamında açıkça bulunuyorsa işaretlenir.
    if re.search(
        r"6\s*['’]?\s*li\s*ganyan\s*bu\s*kosudan\s*baslar",
        normalized
    ):
        info["sixfold_start"] = True

    info["race_type"] = context[-220:]

    return info


# ============================================================
# YARIS TABLOLARINI BULMA
# ============================================================

def is_horse_table(table):
    header_row = table.find("tr")

    if not header_row:
        return False

    headers = [
        clean_text(cell.get_text(" ", strip=True))
        for cell in header_row.find_all(
            ["th", "td"],
            recursive=False
        )
    ]

    normalized_headers = [
        normalize_header(value)
        for value in headers
    ]

    has_name = any(
        header in ("at ismi", "at adi")
        for header in normalized_headers
    )

    has_number = any(
        header == "no"
        for header in normalized_headers
    )

    return has_name and has_number


def parse_races(html, track_name, source_url):
    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    races = []

    tables = soup.find_all("table")

    for table in tables:
        if not is_horse_table(table):
            continue

        header_row = table.find("tr")

        headers = [
            clean_text(cell.get_text(" ", strip=True))
            for cell in header_row.find_all(
                ["th", "td"],
                recursive=False
            )
        ]

        horses = []

        for row in table.find_all("tr")[1:]:
            horse = parse_horse_row(
                row,
                headers
            )

            if horse:
                horses.append(horse)

        if not horses:
            continue

        # Aynı at numarası tekrar ederse tek kayıt tut.
        unique = {}

        for horse in horses:
            unique[horse["number"]] = horse

        horses = list(unique.values())

        if len(horses) < 2:
            continue

        race_number = len(races) + 1

        info = get_race_info(
            table,
            race_number
        )

        info["horses"] = score_race(horses)
        info["source"] = source_url
        info["track"] = track_name

        if info["expected_horses"] is not None:
            if info["expected_horses"] != len(horses):
                info["data_warning"] = (
                    f"Beklenen {info['expected_horses']} at, "
                    f"okunan {len(horses)} at"
                )

        races.append(info)

    # Sayfa sırasına göre koşu numarası ver.
    for index, race in enumerate(races, start=1):
        race["number"] = index

    return races


# ============================================================
# ALTILI BASLANGICI
# ============================================================

def find_sixfold_start(html, races):
    """
    Altılı başlangıcını tüm sayfada kelime sayarak tahmin etmez.
    Her koşunun kendi yerel metninde açık Altılı işareti arar.
    """

    marked_races = [
        race["number"]
        for race in races
        if race.get("sixfold_start")
    ]

    if not marked_races:
        return None

    return min(marked_races)


# ============================================================
# ALTILI KUPON HESAPLAMA
# ============================================================

def build_coupon(races, start_number):
    if start_number is None:
        return None

    selected_races = [
        race
        for race in races
        if race["number"] >= start_number
    ][:6]

    if len(selected_races) != 6:
        return None

    # Veri uyuşmazlığı olan koşuyla kupon üretme.
    if any(
        race.get("data_warning")
        for race in selected_races
    ):
        return None

    # Puanı olmayan at varsa kupon üretme.
    for race in selected_races:
        if not race["horses"]:
            return None

        if any(
            horse["score"] is None
            for horse in race["horses"]
        ):
            return None

    # Her ayaktan başlangıçta en güçlü at.
    picks = [
        [race["horses"][0]]
        for race in selected_races
    ]

    # Bütçe sınırına kadar en yakın puanlı alternatifleri ekle.
    while True:
        combinations = 1

        for leg in picks:
            combinations *= len(leg)

        if combinations >= MAX_COMBINATIONS:
            break

        best_choice = None
        best_gap = None

        for index, race in enumerate(selected_races):
            if len(picks[index]) >= min(
                5,
                len(race["horses"])
            ):
                continue

            candidate_index = len(picks[index])

            candidate = race["horses"][
                candidate_index
            ]

            previous = picks[index][-1]

            gap = (
                previous["score"]
                - candidate["score"]
            )

            trial_counts = [
                len(leg)
                for leg in picks
            ]

            trial_counts[index] += 1

            trial_combinations = 1

            for count in trial_counts:
                trial_combinations *= count

            if trial_combinations > MAX_COMBINATIONS:
                continue

            if (
                best_gap is None
                or gap < best_gap
            ):
                best_gap = gap
                best_choice = (
                    index,
                    candidate
                )

        if best_choice is None:
            break

        index, candidate = best_choice

        picks[index].append(candidate)

    combinations = 1

    for leg in picks:
        combinations *= len(leg)

    cost = combinations * UNIT_PRICE

    if cost > BUDGET:
        return None

    return {
        "races": selected_races,
        "picks": picks,
        "combinations": combinations,
        "cost": round(cost, 2),
        "remaining": round(
            BUDGET - cost,
            2
        ),
    }


# ============================================================
# EN GUCLU SIRALI IKILI
# ============================================================

def strongest_ordered_pair(races):
    candidates = []

    for race in races:
        valid = [
            horse
            for horse in race["horses"]
            if horse["score"] is not None
        ]

        if len(valid) < 3:
            continue

        first = valid[0]
        second = valid[1]
        alternative = valid[2]

        confidence = (
            first["score"] * 0.45
            + second["score"] * 0.35
            + alternative["score"] * 0.20
        )

        candidates.append({
            "race": race,
            "first": first,
            "second": second,
            "alternative": alternative,
            "confidence": confidence,
        })

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: item["confidence"],
        reverse=True
    )

    return candidates[0]


# ============================================================
# RAPOR OLUSTURMA
# ============================================================

def format_report(
    track_name,
    races,
    sixfold_start,
    coupon,
    pair
):
    lines = []

    lines.append(
        f"🏇 TJK AT YARIŞI ANALİZİ v{VERSION}"
    )

    lines.append(
        f"Hipodrom: {track_name}"
    )

    lines.append(
        f"Okunan koşu: {len(races)}"
    )

    if sixfold_start:
        lines.append(
            f"Altılı başlangıcı: {sixfold_start}. koşu"
        )
    else:
        lines.append(
            "Altılı başlangıcı: Doğrulanamadı"
        )

    lines.append("")

    for race in races:
        heading = (
            f"🏁 {race['number']}. KOŞU"
        )

        if race["time"]:
            heading += f" | {race['time']}"

        lines.append(heading)

        details = []

        if race["distance"]:
            details.append(
                race["distance"]
            )

        if race["surface"]:
            details.append(
                race["surface"]
            )

        if details:
            lines.append(
                " | ".join(details)
            )
        else:
            lines.append(
                "Mesafe/pist bilgisi okunamadı."
            )

        if race.get("data_warning"):
            lines.append(
                "⚠️ " + race["data_warning"]
            )

        valid = [
            horse
            for horse in race["horses"]
            if horse["score"] is not None
        ]

        if not valid:
            lines.append(
                "Puanlama için yeterli veri bulunamadı."
            )
            lines.append("")
            continue

        for index, horse in enumerate(
            valid[:5],
            start=1
        ):
            hp_text = (
                str(int(horse["hp"]))
                if horse["hp"] is not None
                else "Veri yok"
            )

            form_text = (
                "".join(
                    map(str, horse["form"])
                )
                if horse["form"]
                else "Veri yok"
            )

            lines.append(
                f"{index}) {horse['number']} - "
                f"{horse['name']} "
                f"| Puan: {horse['score']:.1f} "
                f"| HP: {hp_text} "
                f"| Form: {form_text}"
            )

        lines.append("")

    # Altılı kupon.
    if coupon:
        lines.append(
            "🎟️ ÖRNEK ALTILI GANYAN"
        )

        lines.append(
            "Gerçek bahis değildir."
        )

        for index, (race, picks) in enumerate(
            zip(
                coupon["races"],
                coupon["picks"]
            ),
            start=1
        ):
            names = ", ".join(
                f"{horse['number']}-{horse['name']}"
                for horse in picks
            )

            lines.append(
                f"{index}. Ayak "
                f"({race['number']}. koşu): {names}"
            )

        lines.append(
            f"Kombinasyon: {coupon['combinations']}"
        )

        lines.append(
            f"Birim fiyat: {UNIT_PRICE:.2f} TL"
        )

        lines.append(
            f"Örnek tutar: {coupon['cost']:.2f} TL"
        )

        lines.append(
            f"Kullanılmayan bütçe: "
            f"{coupon['remaining']:.2f} TL"
        )

        lines.append("")

    else:
        lines.append(
            "🎟️ ALTILI: Güvenilir veriyle kupon oluşturulamadı."
        )

        lines.append(
            "Altılı başlangıcı veya altı koşunun verisi doğrulanamadı."
        )

        lines.append("")

    # Tek sıralı ikili.
    if pair:
        lines.append(
            "🥇 EN GÜÇLÜ SIRALI İKİLİ"
        )

        lines.append(
            f"Koşu: {pair['race']['number']}. koşu"
        )

        lines.append(
            f"1. At: {pair['first']['number']} "
            f"{pair['first']['name']}"
        )

        lines.append(
            f"2. At: {pair['second']['number']} "
            f"{pair['second']['name']}"
        )

        lines.append(
            f"Alternatif: "
            f"{pair['alternative']['number']} "
            f"{pair['alternative']['name']}"
        )

        lines.append("")

    lines.append(
        "📌 Puanlar kazanma olasılığı değildir."
    )

    lines.append(
        "📌 Gerçek bahis oynanmaz; sonuç garantisi yoktur."
    )

    lines.append(
        "📌 Eksik veriler için puan uydurulmamıştır."
    )

    lines.append(
        "📌 Kaynak: tjkbulten.com yarış programı tabloları."
    )

    return "\n".join(lines)


# ============================================================
# TELEGRAM GONDERIMI
# ============================================================

def telegram_send(message):
    token = os.getenv(
        "TELEGRAM_BOT_TOKEN",
        ""
    ).strip()

    chat_id = os.getenv(
        "TELEGRAM_CHAT_ID",
        ""
    ).strip()

    if not token or not chat_id:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN veya TELEGRAM_CHAT_ID eksik."
        )

    url = (
        f"https://api.telegram.org/bot{token}/sendMessage"
    )

    chunks = []

    while len(message) > 3900:
        split_at = message.rfind(
            "\n",
            0,
            3900
        )

        if split_at < 1000:
            split_at = 3900

        chunks.append(
            message[:split_at]
        )

        message = message[split_at:].lstrip()

    chunks.append(message)

    for chunk in chunks:
        last_error = None

        for attempt in range(3):
            try:
                response = session.post(
                    url,
                    data={
                        "chat_id": chat_id,
                        "text": chunk,
                        "disable_web_page_preview": True,
                    },
                    timeout=30,
                )

                response.raise_for_status()

                data = response.json()

                if not data.get("ok"):
                    raise RuntimeError(
                        "Telegram mesaj hatası: "
                        + str(data)
                    )

                last_error = None
                break

            except (
                requests.RequestException,
                ValueError,
                RuntimeError
            ) as exc:
                last_error = exc

                if attempt < 2:
                    time.sleep(2 ** attempt)

        if last_error is not None:
            raise RuntimeError(
                f"Telegram gönderimi başarısız: {last_error}"
            )


# ============================================================
# TARIH
# ============================================================

def make_date_slug(date_obj):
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
        f"{date_obj.day}-"
        f"{months[date_obj.month]}-"
        f"{date_obj.year}"
    )


# ============================================================
# ANA ISLEM
# ============================================================

def main():
    now = datetime.now(
        ZoneInfo("Europe/Istanbul")
    )

    date_slug = make_date_slug(now)

    report_parts = [
        f"🏇 TJK ANALİZ BOTU v{VERSION}",
        f"Tarih: {now.strftime('%d.%m.%Y %H:%M')}",
        "",
    ]

    all_races = []
    status = {}

    for track_name, track_slug in TRACKS.items():
        try:
            print(
                f"{track_name}: program sayfası okunuyor..."
            )

            html, page_url = get_page(
                track_slug,
                date_slug
            )

            races = parse_races(
                html,
                track_name,
                page_url
            )

            if not races:
                status[track_name] = (
                    "Bugün okunabilir yarış tablosu yok."
                )

                time.sleep(1)
                continue

            # Koşu ve at numarası kontrolü.
            valid_races = []

            for race in races:
                numbers = [
                    horse["number"]
                    for horse in race["horses"]
                ]

                if len(numbers) != len(set(numbers)):
                    race["data_warning"] = (
                        "Tekrarlanan at numarası"
                    )

                if len(race["horses"]) < 2:
                    continue

                valid_races.append(race)

            if not valid_races:
                status[track_name] = (
                    "Koşular doğrulanamadı."
                )

                time.sleep(1)
                continue

            sixfold_start = find_sixfold_start(
                html,
                valid_races
            )

            coupon = build_coupon(
                valid_races,
                sixfold_start
            )

            pair = strongest_ordered_pair(
                valid_races
            )

            report = format_report(
                track_name,
                valid_races,
                sixfold_start,
                coupon,
                pair
            )

            report_parts.append(report)
            report_parts.append("")

            all_races.extend(valid_races)

            horse_count = sum(
                len(race["horses"])
                for race in valid_races
            )

            status[track_name] = (
                f"{len(valid_races)} koşu, "
                f"{horse_count} at okundu."
            )

            print(
                f"{track_name}: "
                f"{len(valid_races)} koşu, "
                f"{horse_count} at."
            )

            time.sleep(1)

        except Exception as exc:
            status[track_name] = (
                "Okuma hatası: "
                + str(exc)[:180]
            )

            print(
                f"{track_name} HATA: {exc}"
            )

    report_parts.append(
        "📋 HİPODROM DURUMU"
    )

    for track, result in status.items():
        report_parts.append(
            f"{track}: {result}"
        )

    report_parts.append("")

    report_parts.append(
        f"Toplam doğrulanan koşu: {len(all_races)}"
    )

    report_parts.append(
        "Toplam okunan at: "
        + str(
            sum(
                len(race["horses"])
                for race in all_races
            )
        )
    )

    report_parts.append("")

    report_parts.append(
        "Bu rapor otomatik veri okumasına dayanır. "
        "Programda değişiklik veya koşmaz at bilgisi olabilir."
    )

    final_report = "\n".join(report_parts)

    print("")
    print(final_report)

    # Telegram gönderimi.
    telegram_send(final_report)

    # Son çalışma durumunu kaydet.
    state = {
        "version": VERSION,
        "date": now.isoformat(),
        "status": status,
        "race_count": len(all_races),
        "horse_count": sum(
            len(race["horses"])
            for race in all_races
        ),
    }

    with open(
        "tjk_state.json",
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    print("")
    print(
        "TJK ANALİZ BOTU TAMAMLANDI."
    )


if __name__ == "__main__":
    main()
