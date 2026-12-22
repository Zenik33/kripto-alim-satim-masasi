
# -*- coding: utf-8 -*-
# ============================================================
# TJK ANALIZ BOTU v2.0
# GUNLUK YARIS PROGRAMI | TABLO TABANLI VERI OKUMA
# HP + SON 6 FORM PUANLAMASI
# 100 TL ORNEK ALTILI GANYAN
# TEK EN GUCLU SIRALI IKILI
# GERCEK BAHIS YOKTUR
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

VERSION = "2.0"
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
    text = str(text or "").strip()
    replacements = {
        "İ": "I", "ı": "i", "Ş": "S", "ş": "s",
        "Ğ": "G", "ğ": "g", "Ü": "U", "ü": "u",
        "Ö": "O", "ö": "o", "Ç": "C", "ç": "c",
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
    except Exception:
        return None


def parse_form(value):
    value = clean_text(value)
    digits = re.findall(r"[0-9]", value)
    if not digits:
        return []
    return [int(x) for x in digits[-6:]]


def form_score(form):
    if not form:
        return None

    # Sonuç: 1 en iyi, 0 veya 9 başarısız sonuç.
    # Son yarışlara daha fazla ağırlık verilir.
    weights = list(range(1, len(form) + 1))
    total = 0
    weight_total = 0

    for result, weight in zip(form, weights):
        if result == 1:
            points = 100
        elif result == 2:
            points = 82
        elif result == 3:
            points = 68
        elif result == 4:
            points = 55
        elif result == 5:
            points = 43
        elif result == 6:
            points = 32
        elif result == 7:
            points = 22
        elif result == 8:
            points = 12
        else:
            points = 5

        total += points * weight
        weight_total += weight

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


def parse_horse_name(value):
    value = clean_text(value)

    # HTML bağlantı metninin başındaki numara ve noktayı ayır.
    value = re.sub(r"^\s*\d+\s*[.)-]?\s*", "", value)

    # Takı açıklamalarını ve soy bilgilerini temizle.
    value = re.split(
        r"\b(?:KG|DB|SK|GKR|KULAKLIK|DIL BAGI)\b",
        value,
        maxsplit=1,
        flags=re.IGNORECASE
    )[0]

    value = re.sub(r"₺.*", "", value)
    return clean_text(value)


def parse_horse_row(row, headers):
    cells = row.find_all(["td", "th"], recursive=False)
    if not cells:
        return None

    values = [clean_text(cell.get_text(" ", strip=True)) for cell in cells]

    no_col = find_column(headers, ["No", "Forma No", "At No"])
    name_col = find_column(headers, ["At İsmi", "At Adı", "At"])
    age_col = find_column(headers, ["Yaş"])
    weight_col = find_column(headers, ["Kilo", "Siklet"])
    jockey_col = find_column(headers, ["Jokey"])
    start_col = find_column(headers, ["St", "Start"])
    form_col = find_column(headers, ["Son 6", "Son 6 Y.", "Form"])
    hp_col = find_column(headers, ["Hnd", "HP", "Handikap"])
    point_col = find_column(headers, ["Puan"])

    if name_col is None or name_col >= len(values):
        return None

    name = parse_horse_name(values[name_col])
    if not name or len(name) < 2:
        return None

    number = None
    if no_col is not None and no_col < len(values):
        number = parse_number(values[no_col])

    if number is None:
        match = re.match(r"^\s*(\d+)", values[name_col])
        if match:
            number = float(match.group(1))

    if number is None:
        return None

    if number < 1 or number > 30:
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

    point = (
        parse_number(values[point_col])
        if point_col is not None and point_col < len(values)
        else None
    )

    start = (
        clean_text(values[start_col])
        if start_col is not None and start_col < len(values)
        else ""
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


def score_race(horses):
    hp_values = [h["hp"] for h in horses if h["hp"] is not None]
    point_values = [h["point"] for h in horses if h["point"] is not None]

    max_hp = max(hp_values) if hp_values else None
    min_hp = min(hp_values) if hp_values else None

    max_point = max(point_values) if point_values else None
    min_point = min(point_values) if point_values else None

    for horse in horses:
        components = []

        fs = form_score(horse["form"])
        if fs is not None:
            components.append((fs, 0.60))

        hp = horse["hp"]
        if hp is not None and max_hp is not None:
            if max_hp == min_hp:
                hp_normalized = 70.0
            else:
                hp_normalized = (
                    50.0 + 50.0 * (hp - min_hp) / (max_hp - min_hp)
                )
            components.append((hp_normalized, 0.40))

        # Kaynaktan gelen puan sütunu varsa yardımcı veri olarak eklenir.
        if horse["point"] is not None and max_point is not None:
            if max_point == min_point:
                point_normalized = 70.0
            else:
                point_normalized = (
                    50.0 + 50.0 *
                    (horse["point"] - min_point) /
                    (max_point - min_point)
                )

            # Kaynak puanı varsa form/HP skoruna sınırlı katkı.
            if components:
                components.append((point_normalized, 0.10))

        if not components:
            horse["score"] = None
            continue

        total_weight = sum(weight for _, weight in components)
        horse["score"] = round(
            sum(value * weight for value, weight in components)
            / total_weight,
            2
        )

    horses.sort(
        key=lambda x: (
            x["score"] is not None,
            x["score"] if x["score"] is not None else -1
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
            response = session.get(url, timeout=25)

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
    }

    parent = table.parent
    context_parts = []

    for _ in range(5):
        if parent is None:
            break
        context_parts.append(parent.get_text(" ", strip=True))
        parent = parent.parent

    context = clean_text(" ".join(context_parts))
    normalized = normalize(context).lower()

    time_match = re.search(r"\b(\d{1,2}:\d{2})\b", context)
    if time_match:
        info["time"] = time_match.group(1)

    distance_match = re.search(
        r"\b(\d{3,4})\s*m\b",
        normalized,
        re.IGNORECASE
    )
    if distance_match:
        info["distance"] = distance_match.group(1) + " m"

    if "sentetik" in normalized:
        info["surface"] = "Sentetik"
    elif "kum" in normalized:
        info["surface"] = "Kum"
    elif "cim" in normalized:
        info["surface"] = "Çim"

    count_match = re.search(r"\b(\d{1,2})\s*at\b", normalized)
    if count_match:
        info["expected_horses"] = int(count_match.group(1))

    info["race_type"] = context[:180]

    return info


def parse_races(html, track_name, source_url):
    soup = BeautifulSoup(html, "html.parser")
    races = []

    tables = soup.find_all("table")

    for table in tables:
        header_row = table.find("tr")
        if not header_row:
            continue

        headers = [
            clean_text(cell.get_text(" ", strip=True))
            for cell in header_row.find_all(["th", "td"], recursive=False)
        ]

        normalized_headers = [normalize_header(x) for x in headers]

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

        if not horses:
            continue

        # Aynı numaralı atın tekrarını önle.
        unique = {}
        for horse in horses:
            unique[horse["number"]] = horse
        horses = list(unique.values())

        if len(horses) < 2:
            continue

        race_number = len(races) + 1
        info = get_race_info(table, race_number)
        info["horses"] = score_race(horses)
        info["source"] = source_url
        info["track"] = track_name

        if info["expected_horses"] is not None:
            # Sayı uyuşmazlığında tahmin üretme.
            if info["expected_horses"] != len(info["horses"]):
                info["data_warning"] = (
                    f"Beklenen {info['expected_horses']} at, "
                    f"okunan {len(info['horses'])} at"
                )
            else:
                info["data_warning"] = ""
        else:
            info["data_warning"] = ""

        # Koşu numarası sayfa sırasına göre verilir.
        races.append(info)

    # Koşu tabloları aynı sayfada sıralı olmalıdır.
    for index, race in enumerate(races, start=1):
        race["number"] = index

    return races


def find_sixfold_start(html, races):
    soup = BeautifulSoup(html, "html.parser")
    text = normalize(soup.get_text(" ", strip=True)).lower()

    matches = list(
        re.finditer(
            r"(\d+)\s*\.?\s*6['’]?\s*li\s*ganyan\s*bu\s*kosudan\s*baslar",
            text
        )
    )

    if matches:
        for match in matches:
            prefix = text[:match.start()]
            race_number = len(
                re.findall(r"\b\d+\s*\.?\s*kosu\b", prefix)
            )
            if race_number < 1:
                race_number = 1
            if race_number <= len(races):
                return race_number

    # Sayfada Altılı başlangıcı okunamadıysa tahminle başlangıç belirleme.
    return None


def build_coupon(races, start_number):
    if start_number is None:
        return None

    selected_races = [
        race for race in races
        if race["number"] >= start_number
    ][:6]

    if len(selected_races) != 6:
        return None

    if any(race["data_warning"] for race in selected_races):
        return None

    if any(
        not race["horses"] or
        any(horse["score"] is None for horse in race["horses"])
        for race in selected_races
    ):
        return None

    # Önce her ayağın en güçlü atını al.
    picks = [[race["horses"][0]] for race in selected_races]

    # 100 TL sınırına kadar, en yakın puanlı alternatifleri ekle.
    while True:
        combinations = 1
        for leg in picks:
            combinations *= len(leg)

        if combinations >= MAX_COMBINATIONS:
            break

        best_choice = None
        best_gap = None

        for index, race in enumerate(selected_races):
            if len(picks[index]) >= min(5, len(race["horses"])):
                continue

            candidate = race["horses"][len(picks[index])]
            previous = picks[index][-1]

            gap = previous["score"] - candidate["score"]

            trial = [len(x) for x in picks]
            trial[index] += 1

            trial_combinations = 1
            for count in trial:
                trial_combinations *= count

            if trial_combinations > MAX_COMBINATIONS:
                continue

            if best_gap is None or gap < best_gap:
                best_gap = gap
                best_choice = (index, candidate)

        if best_choice is None:
            break

        index, candidate = best_choice
        picks[index].append(candidate)

    combinations = 1
    for leg in picks:
        combinations *= len(leg)

    cost = combinations * UNIT_PRICE

    return {
        "races": selected_races,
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


def format_report(track_name, races, sixfold_start, coupon, pair):
    lines = []

    lines.append(f"🏇 TJK AT YARIŞI ANALİZİ v{VERSION}")
    lines.append(f"Hipodrom: {track_name}")
    lines.append(f"Okunan koşu: {len(races)}")
    lines.append(
        f"Altılı başlangıcı: "
        f"{sixfold_start}. koşu" if sixfold_start else
        "Altılı başlangıcı: Doğrulanamadı"
    )
    lines.append("")

    for race in races:
        lines.append(
            f"🏁 {race['number']}. KOŞU"
            + (f" | {race['time']}" if race["time"] else "")
        )

        details = []
        if race["distance"]:
            details.append(race["distance"])
        if race["surface"]:
            details.append(race["surface"])

        if details:
            lines.append(" | ".join(details))

        if race["data_warning"]:
            lines.append("⚠️ " + race["data_warning"])

        valid = [
            horse for horse in race["horses"]
            if horse["score"] is not None
        ]

        if not valid:
            lines.append("Puanlama için yeterli veri bulunamadı.")
            lines.append("")
            continue

        for index, horse in enumerate(valid[:5], start=1):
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
                f"{index}) {horse['number']} - {horse['name']} "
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
        lines.append("🎟️ ALTILI: Güvenilir veriyle kupon oluşturulamadı.")
        lines.append("Altılı başlangıcı veya altı koşunun verisi doğrulanamadı.")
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

    lines.append("📌 Puanlar kazanma olasılığı değildir.")
    lines.append("📌 Gerçek bahis oynanmaz; sonuç garantisi yoktur.")
    lines.append("📌 Eksik veriler için puan uydurulmamıştır.")
    lines.append("📌 Kaynak: tjkbulten.com üzerinde yayımlanan program tabloları.")

    return "\n".join(lines)


def telegram_send(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    if not token or not chat_id:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN veya TELEGRAM_CHAT_ID eksik."
        )

    url = f"https://api.telegram.org/bot{token}/sendMessage"

    # Telegram mesaj sınırı için parçala.
    chunks = []
    while len(message) > 3900:
        split_at = message.rfind("\n", 0, 3900)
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
            timeout=25,
        )
        response.raise_for_status()

        data = response.json()
        if not data.get("ok"):
            raise RuntimeError(
                "Telegram mesaj hatası: " + str(data)
            )


def make_date_slug(date_obj):
    months = {
        1: "ocak", 2: "subat", 3: "mart",
        4: "nisan", 5: "mayis", 6: "haziran",
        7: "temmuz", 8: "agustos", 9: "eylul",
        10: "ekim", 11: "kasim", 12: "aralik",
    }

    return (
        f"{date_obj.day}-{months[date_obj.month]}-{date_obj.year}"
    )


def main():
    now = datetime.now(ZoneInfo("Europe/Istanbul"))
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
            html, page_url = get_page(track_slug, date_slug)

            races = parse_races(
                html,
                track_name,
                page_url
            )

            if not races:
                status[track_name] = "Bugün okunabilir yarış tablosu yok."
                continue

            # Aynı koşu sayısı ve aynı at numaraları kontrolü.
            valid_races = []
            for race in races:
                numbers = [h["number"] for h in race["horses"]]

                if len(numbers) != len(set(numbers)):
                    race["data_warning"] = "Tekrarlanan at numarası"
                if len(race["horses"]) < 2:
                    continue

                valid_races.append(race)

            if not valid_races:
                status[track_name] = "Koşular doğrulanamadı."
                continue

            sixfold_start = find_sixfold_start(
                html,
                valid_races
            )

            coupon = build_coupon(
                valid_races,
                sixfold_start
            )

            pair = strongest_ordered_pair(valid_races)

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

            status[track_name] = (
                f"{len(valid_races)} koşu, "
                f"{sum(len(r['horses']) for r in valid_races)} at okundu."
            )

            time.sleep(1)

        except Exception as exc:
            status[track_name] = (
                "Okuma hatası: " + str(exc)[:180]
            )

    report_parts.append("📋 HİPODROM DURUMU")

    for track, result in status.items():
        report_parts.append(f"{track}: {result}")

    report_parts.append("")
    report_parts.append(
        f"Toplam doğrulanan koşu: {len(all_races)}"
    )
    report_parts.append(
        f"Toplam okunan at: "
        f"{sum(len(r['horses']) for r in all_races)}"
    )

    report_parts.append("")
    report_parts.append(
        "Bu rapor otomatik veri okumasına dayanır. "
        "Programda değişiklik veya koşmaz at bilgisi olabilir."
    )

    final_report = "\n".join(report_parts)

    print(final_report)

    telegram_send(final_report)

    state = {
        "version": VERSION,
        "date": now.isoformat(),
        "status": status,
        "race_count": len(all_races),
        "horse_count": sum(
            len(r["horses"]) for r in all_races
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


if __name__ == "__main__":
    main()
