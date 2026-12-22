
# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZI v1.3
# RESMI TJK PROGRAM PDF
# PDF TABLO OKUMA + SATIR KONTROLU
# FORM / HP / KILO / AT NUMARASI
# GERCEK ALTILI BASLANGICINI KONTROL
# TEK SIRALI IKILI + ALTERNATIF
# GERCEK BAHIS GONDERMEZ
# ============================================================

import os
import re
import json
import time
import requests
import pdfplumber

from datetime import datetime, timezone, timedelta


VERSION = "1.3"

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

STATE_FILE = "tjk_state.json"

BUDGET = 100.0
UNIT_PRICE = 1.25
MAX_COMBINATIONS = int(BUDGET / UNIT_PRICE)

TRACKS = {
    "ADANA": "Adana",
    "ANKARA": "Ankara",
    "ANTALYA": "Antalya",
    "BURSA": "Bursa",
    "ISTANBUL": "İstanbul",
    "IZMIR": "İzmir",
    "KOCAELI": "Kocaeli",
}

EXCLUDED_TRACKS = [
    "Diyarbakır",
    "Elazığ",
    "Şanlıurfa",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    )
}


# ============================================================
# YARDIMCILAR
# ============================================================

def normalize(text):
    text = str(text or "").strip().upper()

    replacements = {
        "İ": "I",
        "Ş": "S",
        "Ğ": "G",
        "Ü": "U",
        "Ö": "O",
        "Ç": "C",
    }

    for old, new in replacements.items():
        text = text.replace(old, new)

    return re.sub(r"\s+", " ", text)


def clean(text):
    return re.sub(
        r"\s+",
        " ",
        str(text or "")
    ).strip()


def number_value(value):
    if value is None:
        return None

    text = clean(value).replace(",", ".")

    match = re.search(
        r"-?\d+(?:\.\d+)?",
        text
    )

    if not match:
        return None

    try:
        return float(match.group())
    except Exception:
        return None


def int_value(value):
    number = number_value(value)

    if number is None:
        return None

    return int(number)


def turkey_date():
    return (
        datetime.now(timezone.utc)
        + timedelta(hours=3)
    ).date()


def telegram_send(message):
    if not TOKEN or not CHAT_ID:
        print(message)
        return False

    url = (
        "https://api.telegram.org/bot"
        + TOKEN
        + "/sendMessage"
    )

    chunks = []

    while len(message) > 3900:
        pos = message.rfind("\n", 0, 3900)

        if pos < 500:
            pos = 3900

        chunks.append(message[:pos])
        message = message[pos:].lstrip()

    if message:
        chunks.append(message)

    result = True

    for chunk in chunks:
        try:
            response = requests.post(
                url,
                json={
                    "chat_id": CHAT_ID,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
                timeout=25,
            )

            if response.status_code != 200:
                print("Telegram hatasi:", response.text)
                result = False

            time.sleep(0.5)

        except Exception as error:
            print("Telegram gonderim hatasi:", error)
            result = False

    return result


# ============================================================
# RESMI PDF ADRESI
# ============================================================

def official_pdf_url(track, date):
    date_folder = date.strftime("%Y")
    date_file = date.strftime("%Y%m%d")

    track_name = TRACKS[track]

    return (
        "https://medya-cdn.tjk.org/resmiprogram/"
        + date_folder
        + "/"
        + date_file
        + "-resmi-program-"
        + track_name
        + ".pdf"
    )


def download_pdf(track, date):
    url = official_pdf_url(track, date)

    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=35,
        )

        if response.status_code != 200:
            return None, url, (
                "HTTP "
                + str(response.status_code)
            )

        if not response.content.startswith(b"%PDF"):
            return None, url, "PDF DOSYASI DEGIL"

        return response.content, url, None

    except Exception as error:
        return None, url, str(error)


# ============================================================
# FORM PUANI
# ============================================================

FORM_POINTS = {
    "1": 100,
    "2": 85,
    "3": 70,
    "4": 55,
    "5": 40,
    "6": 28,
    "7": 18,
    "8": 10,
    "9": 5,
    "0": 0,
}


def parse_form(value):
    text = normalize(value)

    text = re.sub(
        r"[\s./-]",
        "",
        text
    )

    if not text:
        return None

    if not re.fullmatch(r"[0-9]{1,8}", text):
        return None

    digits = text[-6:]

    scores = [
        FORM_POINTS[digit]
        for digit in digits
    ]

    return round(
        sum(scores) / len(scores),
        2
    )


# ============================================================
# PDF TABLO BASLIKLARI
# ============================================================

def find_header(row):
    values = [
        normalize(cell)
        for cell in row
    ]

    mapping = {}

    aliases = {
        "number": ["NO", "AT NO", "SIRA"],
        "name": ["AT", "AT ADI", "AT ISMI"],
        "weight": ["KILO", "KG"],
        "hp": ["H.P.", "HP", "HND"],
        "form": [
            "SON 6 Y.",
            "SON 6 YARIS",
            "SON 6",
            "FORM",
        ],
        "jockey": ["JOKEY", "JOCKEY"],
        "age": ["YAS", "AGE"],
        "start": ["START"],
    }

    for key, names in aliases.items():
        for index, value in enumerate(values):
            if value in names:
                mapping[key] = index
                break

    if "number" not in mapping:
        return None

    if "name" not in mapping:
        return None

    return mapping


def cell(row, mapping, key):
    index = mapping.get(key)

    if index is None:
        return None

    if index >= len(row):
        return None

    return clean(row[index])


# ============================================================
# AT BILGISI
# ============================================================

def parse_horse_number(value):
    text = clean(value)

    match = re.match(
        r"^\s*(\d+)",
        text
    )

    if not match:
        return None

    number = int(match.group(1))

    if number < 1 or number > 30:
        return None

    return number


def parse_horse_name(value):
    name = clean(value)

    # Tablodaki satış bedeli at adına eklenmişse
    # yalnızca satış ifadesi ve devamı çıkarılır.
    name = re.split(
        r"\s+\d[\d.,]*\s*₺",
        name
    )[0]

    name = clean(name)

    if not name:
        return None

    if len(name) > 60:
        return None

    return name


def parse_horse_row(row, mapping):
    number = parse_horse_number(
        cell(row, mapping, "number")
    )

    name = parse_horse_name(
        cell(row, mapping, "name")
    )

    if number is None or name is None:
        return None

    weight = number_value(
        cell(row, mapping, "weight")
    )

    hp = number_value(
        cell(row, mapping, "hp")
    )

    form_text = cell(
        row,
        mapping,
        "form"
    )

    form_score = parse_form(form_text)

    return {
        "number": number,
        "name": name,
        "weight": weight,
        "hp": hp,
        "form": form_text,
        "form_score": form_score,
        "jockey": cell(row, mapping, "jockey"),
        "age": cell(row, mapping, "age"),
        "start": cell(row, mapping, "start"),
        "score": None,
        "eligible": False,
        "quality": "VERI YETERSIZ",
    }


# ============================================================
# KOSU BASLIKLARI
# ============================================================

def parse_race_header(text):
    normalized = normalize(text)

    match = re.search(
        r"(\d+)\s*\.?\s*KOSU",
        normalized
    )

    if not match:
        return None

    race_number = int(match.group(1))

    distance_match = re.search(
        r"(\d{3,4})\s*(?:M|METRE)",
        normalized
    )

    distance = (
        int(distance_match.group(1))
        if distance_match
        else None
    )

    if "SENTETIK PIST" in normalized:
        surface = "Sentetik"
    elif "KUM PIST" in normalized:
        surface = "Kum"
    elif "CIM PIST" in normalized:
        surface = "Çim"
    else:
        surface = None

    sixfold = bool(
        re.search(
            r"(BIRINCI|IKINCI|UCUNCU)\s+6.?LI\s+GANYAN\s+BU\s+KOSUDAN\s+BASLAR",
            normalized
        )
    )

    return {
        "race_number": race_number,
        "distance": distance,
        "surface": surface,
        "sixfold_start": sixfold,
    }


# ============================================================
# PDF OKUMA
# ============================================================

def extract_pdf_races(pdf_bytes, track):
    races = []

    try:
        import io

        pdf = pdfplumber.open(
            io.BytesIO(pdf_bytes)
        )

    except Exception as error:
        return [], "PDF ACILAMADI: " + str(error)

    try:
        for page in pdf.pages:
            page_text = page.extract_text() or ""

            header = parse_race_header(page_text)

            if not header:
                continue

            race_number = header["race_number"]

            horses = []

            try:
                tables = page.extract_tables(
                    table_settings={
                        "vertical_strategy": "text",
                        "horizontal_strategy": "text",
                        "intersection_tolerance": 5,
                        "snap_tolerance": 4,
                        "join_tolerance": 4,
                        "edge_min_length": 3,
                        "min_words_vertical": 2,
                        "min_words_horizontal": 1,
                    }
                )
            except Exception:
                tables = []

            for table in tables:
                if not table:
                    continue

                mapping = None
                header_index = None

                for index, row in enumerate(table[:8]):
                    mapping = find_header(row)

                    if mapping:
                        header_index = index
                        break

                if mapping is None:
                    continue

                for row in table[header_index + 1:]:
                    horse = parse_horse_row(
                        row,
                        mapping
                    )

                    if horse:
                        horses.append(horse)

            # Aynı at numarası iki kere okunmuşsa
            # koşu güvenilir kabul edilmez.
            numbers = [
                horse["number"]
                for horse in horses
            ]

            if not horses:
                continue

            if len(numbers) != len(set(numbers)):
                print(
                    track,
                    race_number,
                    "tekrar eden at numarasi"
                )
                continue

            horses.sort(
                key=lambda horse: horse["number"]
            )

            races.append({
                "track": track,
                "race_number": race_number,
                "distance": header["distance"],
                "surface": header["surface"],
                "sixfold_start": header["sixfold_start"],
                "horses": horses,
                "horse_count": len(horses),
            })

    finally:
        pdf.close()

    if not races:
        return [], "PDF INDIRILDI AMA TABLO OKUNAMADI"

    # Aynı koşu numarası birden fazla kez varsa
    # program belirsiz kabul edilir.
    race_numbers = [
        race["race_number"]
        for race in races
    ]

    if len(race_numbers) != len(set(race_numbers)):
        return [], "TEKRAR EDEN KOSU NUMARASI"

    races.sort(
        key=lambda race: race["race_number"]
    )

    return races, None


# ============================================================
# PUANLAMA
# ============================================================

def analyze_race(race):
    horses = race["horses"]

    hp_values = [
        horse["hp"]
        for horse in horses
        if horse["hp"] is not None
    ]

    hp_min = min(hp_values) if hp_values else None
    hp_max = max(hp_values) if hp_values else None

    for horse in horses:
        hp = horse["hp"]
        form = horse["form_score"]

        if hp is None or form is None:
            horse["score"] = None
            horse["eligible"] = False

            if hp is None and form is None:
                horse["quality"] = "HP VE FORM YOK"
            elif hp is None:
                horse["quality"] = "HP VERISI YOK"
            else:
                horse["quality"] = "FORM VERISI YOK"

            continue

        if hp_max == hp_min:
            hp_score = 50
        else:
            hp_score = (
                50
                + (
                    (hp - hp_min)
                    / (hp_max - hp_min)
                ) * 50
            )

        # Form %60 + HP %40
        score = (
            form * 0.60
            + hp_score * 0.40
        )

        horse["score"] = round(
            score,
            2
        )

        horse["eligible"] = True
        horse["quality"] = "FORM + HP VAR"

    race["eligible_count"] = sum(
        1
        for horse in horses
        if horse["eligible"]
    )

    horses.sort(
        key=lambda horse: (
            horse["eligible"],
            horse["score"] if horse["score"] is not None else -1,
        ),
        reverse=True
    )


# ============================================================
# PROGRAM TARAMA
# ============================================================

def scan_programs():
    date = turkey_date()

    all_races = []
    status = {}

    for track in TRACKS:
        print("Taranıyor:", track)

        pdf_bytes, url, error = download_pdf(
            track,
            date
        )

        if not pdf_bytes:
            status[track] = (
                "PDF BULUNAMADI: "
                + str(error)
            )
            continue

        races, parse_error = extract_pdf_races(
            pdf_bytes,
            track
        )

        if parse_error:
            status[track] = parse_error
            continue

        for race in races:
            analyze_race(race)

        all_races.extend(races)

        status[track] = (
            str(len(races))
            + " KOSU OKUNDU"
        )

        print(
            track,
            "okunan kosu:",
            len(races),
            "kaynak:",
            url
        )

        time.sleep(0.5)

    all_races.sort(
        key=lambda race: (
            list(TRACKS.keys()).index(
                race["track"]
            ),
            race["race_number"]
        )
    )

    return all_races, status


# ============================================================
# ALTILI KUPON
# ============================================================

def create_coupon(races):
    by_track = {}

    for race in races:
        by_track.setdefault(
            race["track"],
            []
        ).append(race)

    selected = None

    for track, track_races in by_track.items():
        track_races.sort(
            key=lambda race: race["race_number"]
        )

        starts = [
            race
            for race in track_races
            if race["sixfold_start"]
        ]

        for start in starts:
            start_number = start["race_number"]

            six = [
                race
                for race in track_races
                if start_number
                <= race["race_number"]
                <= start_number + 5
            ]

            six.sort(
                key=lambda race: race["race_number"]
            )

            expected = list(
                range(
                    start_number,
                    start_number + 6
                )
            )

            actual = [
                race["race_number"]
                for race in six
            ]

            if actual == expected:
                selected = (
                    track,
                    six
                )
                break

        if selected:
            break

    if not selected:
        return None

    track, six = selected

    legs = []

    for race in six:
        eligible = [
            horse
            for horse in race["horses"]
            if horse["eligible"]
        ]

        eligible.sort(
            key=lambda horse: horse["score"],
            reverse=True
        )

        if not eligible:
            return {
                "error": (
                    track
                    + " "
                    + str(race["race_number"])
                    + ". kosuda yeterli veri yok."
                )
            }

        legs.append({
            "race": race,
            "eligible": eligible,
            "selections": [eligible[0]],
        })

    combinations = 1

    while True:
        best_leg = None
        best_gap = None

        for leg in legs:
            if len(leg["selections"]) > 1:
                continue

            if len(leg["eligible"]) < 2:
                continue

            first = leg["eligible"][0]
            second = leg["eligible"][1]

            gap = first["score"] - second["score"]

            if combinations * 2 > MAX_COMBINATIONS:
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

    return {
        "track": track,
        "legs": legs,
        "combinations": combinations,
        "cost": round(
            combinations * UNIT_PRICE,
            2
        ),
        "remaining": round(
            BUDGET - combinations * UNIT_PRICE,
            2
        ),
    }


# ============================================================
# SIRALI IKILI
# ============================================================

def best_ordered_pair(races):
    candidates = []

    for race in races:
        eligible = [
            horse
            for horse in race["horses"]
            if horse["eligible"]
        ]

        eligible.sort(
            key=lambda horse: horse["score"],
            reverse=True
        )

        if len(eligible) < 3:
            continue

        first = eligible[0]
        second = eligible[1]
        alternative = eligible[2]

        gap = first["score"] - second["score"]

        if gap > 25:
            continue

        score = (
            first["score"] * 0.55
            + second["score"] * 0.45
            - gap * 0.15
        )

        candidates.append({
            "race": race,
            "first": first,
            "second": second,
            "alternative": alternative,
            "score": score,
        })

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: item["score"],
        reverse=True
    )

    return candidates[0]


# ============================================================
# RAPOR
# ============================================================

def report_race(race):
    distance = (
        str(race["distance"]) + " m"
        if race["distance"]
        else "Mesafe okunamadi"
    )

    surface = (
        race["surface"]
        if race["surface"]
        else "Pist okunamadi"
    )

    lines = [
        "🏇 "
        + race["track"]
        + " "
        + str(race["race_number"])
        + ". KOŞU",
        distance
        + " | "
        + surface
        + " | "
        + str(race["horse_count"])
        + " at",
    ]

    for index, horse in enumerate(
        race["horses"][:5],
        1
    ):
        score = (
            str(horse["score"])
            if horse["score"] is not None
            else "PUANLANMADI"
        )

        lines.append(
            str(index)
            + ") "
            + str(horse["number"])
            + " - "
            + horse["name"]
            + " | "
            + score
            + " | "
            + horse["quality"]
        )

    lines.append(
        "Veri bulunan at: "
        + str(race["eligible_count"])
        + "/"
        + str(race["horse_count"])
    )

    return "\n".join(lines)


def report_coupon(coupon):
    lines = [
        "",
        "🎟️ 100 TL ORNEK ALTILI GANYAN"
    ]

    if not coupon:
        lines.append(
            "Gerçek Altılı başlangıcı resmi programda "
            "doğrulanamadı. Kupon oluşturulmadı."
        )
        return "\n".join(lines)

    if coupon.get("error"):
        lines.append(
            "Kupon oluşturulmadı: "
            + coupon["error"]
        )
        return "\n".join(lines)

    lines.append(
        "Hipodrom: " + coupon["track"]
    )

    for index, leg in enumerate(
        coupon["legs"],
        1
    ):
        selected = " / ".join(
            str(horse["number"])
            + " "
            + horse["name"]
            for horse in leg["selections"]
        )

        lines.append(
            str(index)
            + ". Ayak - "
            + str(leg["race"]["race_number"])
            + ". Koşu: "
            + selected
        )

    lines.extend([
        "",
        "Kombinasyon: "
        + str(coupon["combinations"]),
        "Birim fiyat: "
        + str(UNIT_PRICE)
        + " TL",
        "Toplam: "
        + str(coupon["cost"])
        + " TL",
        "Kalan: "
        + str(coupon["remaining"])
        + " TL",
    ])

    return "\n".join(lines)


def report_pair(pair):
    lines = [
        "",
        "🥇 EN GÜÇLÜ 1 ADET SIRALI İKİLİ"
    ]

    if not pair:
        lines.append(
            "Yeterli veriye sahip uygun koşu bulunamadı."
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
        + str(pair["first"]["number"])
        + " - "
        + pair["first"]["name"]
    )

    lines.append(
        "2. At: "
        + str(pair["second"]["number"])
        + " - "
        + pair["second"]["name"]
    )

    lines.append(
        "Alternatif: "
        + str(pair["alternative"]["number"])
        + " - "
        + pair["alternative"]["name"]
    )

    lines.append(
        "Sıralama puanlamaya dayalı tahmindir; garanti değildir."
    )

    return "\n".join(lines)


def build_report(races, status):
    now = datetime.now(
        timezone.utc
    ).strftime("%Y-%m-%d %H:%M UTC")

    total_horses = sum(
        race["horse_count"]
        for race in races
    )

    eligible_horses = sum(
        race["eligible_count"]
        for race in races
    )

    lines = [
        "🏇 TJK AT YARIŞI ANALİZİ v" + VERSION,
        "Saat: " + now,
        "",
        "Kaynak: TJK resmi günlük program PDF",
        "Puanlar kazanma olasılığı değildir.",
        "",
        "HIPODROM DURUMU"
    ]

    for track in TRACKS:
        lines.append(
            "• "
            + track
            + ": "
            + status.get(track, "BILINMIYOR")
        )

    lines.extend([
        "",
        "Analiz edilen koşu: "
        + str(len(races)),
        "Analiz edilen at: "
        + str(total_horses),
        "Form + HP verisi bulunan at: "
        + str(eligible_horses),
        "",
        "📋 KOŞU ANALİZLERİ",
        "",
    ])

    for race in races:
        lines.append(
            report_race(race)
        )
        lines.append("")

    coupon = create_coupon(races)
    pair = best_ordered_pair(races)

    lines.append(
        report_coupon(coupon)
    )

    lines.append(
        report_pair(pair)
    )

    lines.extend([
        "",
        "⚠️ AÇIKLAMALAR",
        "Form veya HP eksikse at puanlanmaz.",
        "Galop ve jokey verisi yoksa puan uydurulmaz.",
        "Altılı başlangıcı doğrulanmadan kupon oluşturulmaz.",
        "Gerçek bahis veya para transferi yapılmaz.",
    ])

    return "\n".join(lines)


# ============================================================
# ANA PROGRAM
# ============================================================

def main():
    print("=" * 55)
    print("TJK ANALIZ BOTU v" + VERSION)
    print("=" * 55)

    races, status = scan_programs()

    if not races:
        message = (
            "TJK ANALİZ BOTU v"
            + VERSION
            + "\n\n"
            + "Resmi PDF dosyaları bulundu ancak "
            + "okunabilir yarış tablosu elde edilemedi.\n"
            + "Tahmin üretilmedi.\n\n"
            + json.dumps(
                status,
                ensure_ascii=False,
                indent=2
            )
        )

        telegram_send(message)

        raise RuntimeError(
            "Okunabilir resmi yarış tablosu bulunamadi."
        )

    report = build_report(
        races,
        status
    )

    print(report)

    telegram_send(report)

    state = {
        "version": VERSION,
        "last_run": datetime.now(
            timezone.utc
        ).isoformat(),
        "race_count": len(races),
        "horse_count": sum(
            race["horse_count"]
            for race in races
        ),
        "track_status": status,
    }

    with open(
        STATE_FILE,
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    print("Analiz tamamlandi.")


if __name__ == "__main__":
    main()
