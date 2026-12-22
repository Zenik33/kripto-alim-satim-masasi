
# -*- coding: utf-8 -*-
# ============================================================
# TJK ANALIZ BOTU v2.1
# GUNLUK PROGRAM | ADANA - ANTALYA VE DIGER HIPODROMLAR
# ALTILI BASLANGICINI KOSU BASLIGINDAN BULMA
# KOSU BAZLI PIST VE MESAFE OKUMA
# AT ISMI TEMIZLEME
# 100 TL ORNEK ALTILI
# TEK SIRALI IKILI
# GERCEK BAHIS YOK
# ============================================================

import os
import re
import json
import time
import requests
import unicodedata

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


def normalize(text):
    text = str(text or "")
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

    text = unicodedata.normalize("NFKC", text)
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
    except Exception:
        return None


def parse_form(value):
    value = normalize(value)

    # Form alanında yalnızca rakamları al.
    digits = re.findall(r"[0-9]", value)

    if not digits:
        return []

    return [int(x) for x in digits[-6:]]


def form_score(form):
    if not form:
        return None

    points_map = {
        1: 100,
        2: 82,
        3: 68,
        4: 55,
        5: 43,
        6: 32,
        7: 22,
        8: 12,
        9: 5,
        0: 5,
    }

    weights = list(range(1, len(form) + 1))

    total = 0
    weight_total = 0

    for result, weight in zip(form, weights):
        total += points_map.get(result, 5) * weight
        weight_total += weight

    if not weight_total:
        return None

    return total / weight_total


def normalize_header(value):
    return normalize(value).lower().replace(".", "").strip()


def find_column(headers, alternatives):
    normalized = [normalize_header(x) for x in headers]

    for alternative in alternatives:
        target = normalize_header(alternative)

        for index, header in enumerate(normalized):
            if header == target:
                return index

    for alternative in alternatives:
        target = normalize_header(alternative)

        for index, header in enumerate(normalized):
            if target in header:
                return index

    return None


def clean_horse_name(value):
    value = clean_text(value)

    value = re.sub(
        r"^\s*\d+\s*[.)-]?\s*",
        "",
        value
    )

    # Takı ve ekipman açıklamalarını temizle.
    equipment_patterns = [
        r"\bKG\b",
        r"\bDB\b",
        r"\bSK\b",
        r"\bGKR\b",
        r"\bKULAKLIK\b",
        r"\bDIL BAGI\b",
        r"\bKAPALI GOZLUK\b",
        r"\bSTARTA KADAR\b",
    ]

    for pattern in equipment_patterns:
        value = re.split(
            pattern,
            value,
            maxsplit=1,
            flags=re.IGNORECASE
        )[0]

    value = re.sub(r"₺.*$", "", value)
    value = re.sub(r"\s+", " ", value)

    return value.strip(" -")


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

    age_col = find_column(headers, ["Yaş"])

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

    if name_col is None or name_col >= len(values):
        return None

    raw_name = values[name_col]
    name = clean_horse_name(raw_name)

    if not name or len(name) < 2:
        return None

    number = None

    if no_col is not None and no_col < len(values):
        number = parse_number(values[no_col])

    if number is None:
        match = re.match(r"^\s*(\d+)", raw_name)

        if match:
            number = float(match.group(1))

    if number is None or number < 1 or number > 30:
        return None

    weight = (
        parse_number(values[weight_col])
        if weight_col is not None and weight_col < len(values)
        else None
    )

    hp = (
        parse_number(values[hp_col])
        if hp_col is not None and hp_col < len(values)
        else None
    )

    form = (
        parse_form(values[form_col])
        if form_col is not None and form_col < len(values)
        else []
    )

    jockey = (
        clean_text(values[jockey_col])
        if jockey_col is not None and jockey_col < len(values)
        else ""
    )

    age = (
        clean_text(values[age_col])
        if age_col is not None and age_col < len(values)
        else ""
    )

    start = (
        clean_text(values[start_col])
        if start_col is not None and start_col < len(values)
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
        "score": None,
    }


def score_race(horses):
    hp_values = [
        h["hp"]
        for h in horses
        if h["hp"] is not None
    ]

    min_hp = min(hp_values) if hp_values else None
    max_hp = max(hp_values) if hp_values else None

    for horse in horses:
        components = []

        fs = form_score(horse["form"])

        if fs is not None:
            components.append((fs, 0.60))

        hp = horse["hp"]

        if hp is not None and min_hp is not None:
            if max_hp == min_hp:
                hp_score = 70.0
            else:
                hp_score = (
                    50.0 +
                    50.0 * (hp - min_hp) / (max_hp - min_hp)
                )

            components.append((hp_score, 0.40))

        if not components:
            horse["score"] = None
            continue

        total_weight = sum(
            weight for _, weight in components
        )

        horse["score"] = round(
            sum(
                value * weight
                for value, weight in components
            ) / total_weight,
            2
        )

    horses.sort(
        key=lambda h: (
            h["score"] is not None,
            h["score"] if h["score"] is not None else -1
        ),
        reverse=True
    )

    return horses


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
                timeout=30
            )

            if response.status_code == 404:
                last_error = "Bu tarihte program sayfası bulunamadı"
                continue

            response.raise_for_status()

            if len(response.text) < 1000:
                last_error = "Sayfa içeriği yetersiz"
                continue

            return response.text, url

        except requests.RequestException as exc:
            last_error = str(exc)

    raise RuntimeError(last_error)


def find_race_heading(text):
    normalized = normalize(text).lower()

    match = re.search(
        r"(?<!\d)(\d{1,2})\s*\.?\s*kosu\b",
        normalized
    )

    if not match:
        return None

    return int(match.group(1))


def find_race_blocks(soup):
    """
    Sayfa metnindeki koşu başlıklarını sırayla bulur.
    Koşu bilgileri bir önceki veya sonraki koşuya taşınmaz.
    """

    blocks = {}

    all_text = soup.get_text("\n", strip=True)
    lines = [
        clean_text(line)
        for line in all_text.splitlines()
        if clean_text(line)
    ]

    current_race = None
    current_lines = []

    for line in lines:
        race_number = find_race_heading(line)

        if race_number is not None:
            if current_race is not None:
                blocks[current_race] = "\n".join(current_lines)

            current_race = race_number
            current_lines = [line]
        elif current_race is not None:
            current_lines.append(line)

    if current_race is not None:
        blocks[current_race] = "\n".join(current_lines)

    return blocks


def parse_race_metadata(block, race_number):
    text = normalize(block).lower()

    info = {
        "number": race_number,
        "time": "",
        "distance": "",
        "surface": "",
        "race_type": "",
        "sixfold_start": False,
        "horses": [],
        "data_warning": "",
    }

    time_match = re.search(
        r"\b(\d{1,2}:\d{2})\b",
        text
    )

    if time_match:
        info["time"] = time_match.group(1)

    distance_match = re.search(
        r"\b(\d{3,4})\s*m\b",
        text
    )

    if distance_match:
        info["distance"] = distance_match.group(1) + " m"

    # Yalnızca ilgili koşu bloğunda ara.
    if re.search(r"\bsentetik\b", text):
        info["surface"] = "Sentetik"
    elif re.search(r"\bkum\b", text):
        info["surface"] = "Kum"
    elif re.search(r"\bcim\b", text):
        info["surface"] = "Çim"

    if re.search(
        r"(?:1|2)\s*\.?\s*6\s*['’]?\s*li\s*ganyan",
        text
    ):
        info["sixfold_start"] = True

    info["race_type"] = block[:250]

    return info


def parse_races(html, track_name, source_url):
    soup = BeautifulSoup(html, "html.parser")

    race_blocks = find_race_blocks(soup)

    tables = soup.find_all("table")
    races = []

    for table in tables:
        header_row = table.find("tr")

        if not header_row:
            continue

        headers = [
            clean_text(cell.get_text(" ", strip=True))
            for cell in header_row.find_all(
                ["th", "td"],
                recursive=False
            )
        ]

        normalized_headers = [
            normalize_header(x)
            for x in headers
        ]

        has_name = any(
            "at ismi" in h or "at adi" in h
            for h in normalized_headers
        )

        has_number = any(
            h == "no" or "forma" in h
            for h in normalized_headers
        )

        if not has_name or not has_number:
            continue

        horses = []

        for row in table.find_all("tr")[1:]:
            horse = parse_horse_row(row, headers)

            if horse:
                horses.append(horse)

        if len(horses) < 2:
            continue

        unique = {}

        for horse in horses:
            unique[horse["number"]] = horse

        horses = list(unique.values())

        # Tabloyu koşu numarasıyla eşleştir.
        # Önce tablo içeriğinin bulunduğu yakın bölümden başlık aranır.
        parent_text = ""

        parent = table.parent

        for _ in range(3):
            if parent is None:
                break

            parent_text += "\n" + parent.get_text(
                "\n",
                strip=True
            )

            parent = parent.parent

        race_number = find_race_heading(parent_text)

        if race_number is None:
            race_number = len(races) + 1

        block = race_blocks.get(race_number, "")

        info = parse_race_metadata(
            block,
            race_number
        )

        info["horses"] = score_race(horses)
        info["track"] = track_name
        info["source"] = source_url

        if not info["distance"]:
            info["data_warning"] = "Mesafe doğrulanamadı."

        if not info["surface"]:
            info["data_warning"] = (
                info["data_warning"] + " Pist doğrulanamadı."
            ).strip()

        races.append(info)

    # Aynı koşunun iki tablo olarak gelmesini engelle.
    unique_races = {}

    for race in races:
        number = race["number"]

        if number not in unique_races:
            unique_races[number] = race
        elif len(race["horses"]) > len(
            unique_races[number]["horses"]
        ):
            unique_races[number] = race

    return sorted(
        unique_races.values(),
        key=lambda x: x["number"]
    )


def find_sixfold_starts(html, races):
    """
    Altılı başlangıcı metindeki işaretin bulunduğu koşu bloğundan
    belirlenir. İlk altı koşu varsayılmaz.
    """

    soup = BeautifulSoup(html, "html.parser")
    text = normalize(
        soup.get_text(" ", strip=True)
    ).lower()

    markers = list(
        re.finditer(
            r"(?:1|2)\s*\.?\s*6\s*['’]?\s*li\s*ganyan"
            r"\s*(?:bu\s*)?kosudan\s*baslar",
            text
        )
    )

    starts = []

    for marker in markers:
        prefix = text[:marker.start()]

        headings = list(
            re.finditer(
                r"(?<!\d)(\d{1,2})\s*\.?\s*kosu\b",
                prefix
            )
        )

        if headings:
            race_number = int(headings[-1].group(1))

            if race_number not in starts:
                starts.append(race_number)

    # İşaret bulunamazsa tahminle başlangıç oluşturma.
    return sorted(starts)


def build_coupon(races, start_number):
    if start_number is None:
        return None

    selected = [
        race for race in races
        if race["number"] >= start_number
    ][:6]

    if len(selected) != 6:
        return None

    for race in selected:
        if not race["horses"]:
            return None

        if any(
            horse["score"] is None
            for horse in race["horses"]
        ):
            return None

        if not race["distance"] or not race["surface"]:
            return None

    picks = [
        [race["horses"][0]]
        for race in selected
    ]

    while True:
        combinations = 1

        for leg in picks:
            combinations *= len(leg)

        if combinations >= MAX_COMBINATIONS:
            break

        best = None
        best_gap = None

        for index, race in enumerate(selected):
            if len(picks[index]) >= min(
                5,
                len(race["horses"])
            ):
                continue

            candidate = race["horses"][len(picks[index])]
            previous = picks[index][-1]

            gap = previous["score"] - candidate["score"]

            trial_counts = [
                len(x)
                for x in picks
            ]

            trial_counts[index] += 1

            trial_combinations = 1

            for count in trial_counts:
                trial_combinations *= count

            if trial_combinations > MAX_COMBINATIONS:
                continue

            if best_gap is None or gap < best_gap:
                best_gap = gap
                best = index

        if best is None:
            break

        picks[best].append(
            selected[best]["horses"][len(picks[best])]
        )

    combinations = 1

    for leg in picks:
        combinations *= len(leg)

    cost = combinations * UNIT_PRICE

    if cost > BUDGET:
        return None

    return {
        "races": selected,
        "picks": picks,
        "combinations": combinations,
        "cost": round(cost, 2),
        "remaining": round(BUDGET - cost, 2),
    }


def strongest_ordered_pair(races):
    candidates = []

    for race in races:
        valid = [
            horse for horse in race["horses"]
            if horse["score"] is not None
        ]

        if len(valid) < 3:
            continue

        # Üç atın da temel verisi bulunmalı.
        first = valid[0]
        second = valid[1]
        alternative = valid[2]

        confidence = (
            first["score"] * 0.45 +
            second["score"] * 0.35 +
            alternative["score"] * 0.20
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
        key=lambda x: x["confidence"],
        reverse=True
    )

    return candidates[0]


def format_report(
    track_name,
    races,
    sixfold_starts,
    coupon,
    pair
):
    lines = []

    lines.append(f"🏇 TJK AT YARIŞI ANALİZİ v{VERSION}")
    lines.append(f"Hipodrom: {track_name}")
    lines.append(f"Okunan koşu: {len(races)}")

    if sixfold_starts:
        lines.append(
            "Altılı başlangıçları: " +
            ", ".join(
                str(x) + ". koşu"
                for x in sixfold_starts
            )
        )
    else:
        lines.append(
            "Altılı başlangıcı: Doğrulanamadı"
        )

    lines.append("")

    for race in races:
        lines.append(
            f"🏁 {race['number']}. KOŞU"
            + (
                f" | {race['time']}"
                if race["time"] else ""
            )
        )

        details = []

        if race["distance"]:
            details.append(race["distance"])

        if race["surface"]:
            details.append(race["surface"])

        if details:
            lines.append(" | ".join(details))
        else:
            lines.append("⚠️ Pist veya mesafe doğrulanamadı.")

        if race["data_warning"]:
            lines.append("⚠️ " + race["data_warning"])

        valid = [
            horse for horse in race["horses"]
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
                "".join(map(str, horse["form"]))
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

    if coupon:
        lines.append("🎟️ ÖRNEK ALTILI GANYAN")
        lines.append("Gerçek bahis değildir.")

        for index, (race, picks) in enumerate(
            zip(coupon["races"], coupon["picks"]),
            start=1
        ):
            names = ", ".join(
                f"{horse['number']}-{horse['name']}"
                for horse in picks
            )

            lines.append(
                f"{index}. Ayak ({race['number']}. koşu): {names}"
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
            f"Kullanılmayan bütçe: {coupon['remaining']:.2f} TL"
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

    if pair:
        lines.append("🥇 EN GÜÇLÜ SIRALI İKİLİ")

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
            f"Alternatif: {pair['alternative']['number']} "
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
        "📌 Kaynak: tjkbulten.com."
    )

    return "\n".join(lines)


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
            "Telegram token veya chat ID eksik."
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

        chunks.append(message[:split_at])
        message = message[split_at:].lstrip()

    chunks.append(message)

    for chunk in chunks:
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

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(
                "Telegram gönderim hatası: " +
                str(result)
            )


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

    status = {}
    total_races = 0
    total_horses = 0

    for track_name, track_slug in TRACKS.items():
        try:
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
                continue

            sixfold_starts = find_sixfold_starts(
                html,
                races
            )

            # İki Altılı varsa ikisini de ayrı kontrol et.
            # Bu raporda ilk Altılı gösterilir.
            first_start = (
                sixfold_starts[0]
                if sixfold_starts
                else None
            )

            coupon = build_coupon(
                races,
                first_start
            )

            pair = strongest_ordered_pair(races)

            report = format_report(
                track_name,
                races,
                sixfold_starts,
                coupon,
                pair
            )

            report_parts.append(report)
            report_parts.append("")

            total_races += len(races)

            total_horses += sum(
                len(race["horses"])
                for race in races
            )

            status[track_name] = (
                f"{len(races)} koşu, "
                f"{sum(len(r['horses']) for r in races)} at okundu."
            )

            time.sleep(1)

        except Exception as exc:
            status[track_name] = (
                "Okuma hatası: " +
                str(exc)[:200]
            )

    report_parts.append("📋 HİPODROM DURUMU")

    for track, result in status.items():
        report_parts.append(
            f"{track}: {result}"
        )

    report_parts.append("")

    report_parts.append(
        f"Toplam okunan koşu: {total_races}"
    )

    report_parts.append(
        f"Toplam okunan at: {total_horses}"
    )

    report_parts.append("")
    report_parts.append(
        "Bu rapor otomatik veri okumasına dayanır. "
        "Program ve koşmaz at bilgileri yarış günü değişebilir."
    )

    final_report = "\n".join(report_parts)

    print(final_report)

    telegram_send(final_report)

    state = {
        "version": VERSION,
        "date": now.isoformat(),
        "status": status,
        "race_count": total_races,
        "horse_count": total_horses,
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


if __name__ == "__main__":
    main()
