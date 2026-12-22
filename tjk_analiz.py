
# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZI v1.2
# RESMI TJK PDF PROGRAMI ONCELIKLI VERI KAYNAGI
# AT NUMARASI / ISMI / HP / KILO / FORM KONTROLU
# PIST VE MESAFE KONTROLU
# GERCEK ALTILI BASLANGICI DOGRULANMADAN KUPON YOK
# TEK EN GUCLU SIRALI IKILI
# GERCEK BAHIS GONDERMEZ
# ============================================================

import os
import re
import time
import json
import unicodedata
from datetime import datetime, timezone, timedelta
from urllib.parse import quote

import requests
import fitz


VERSION = "1.2"

STATE_FILE = "tjk_state.json"

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

TOTAL_BUDGET = 100.0
UNIT_PRICE = 1.25
MAX_COMBINATIONS = int(TOTAL_BUDGET / UNIT_PRICE)

# Doğu hipodromları özellikle kapsam dışıdır.
TRACKS = {
    "ADANA": ["Adana"],
    "ANKARA": ["Ankara"],
    "ANTALYA": ["Antalya"],
    "BURSA": ["Bursa"],
    "ISTANBUL": ["İstanbul", "Istanbul"],
    "IZMIR": ["İzmir", "Izmir"],
    "KOCAELI": ["Kocaeli"],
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

TIMEOUT = 30


# ------------------------------------------------------------
# GENEL YARDIMCILAR
# ------------------------------------------------------------

def normalize(value):
    value = str(value or "").strip().upper()

    replacements = {
        "İ": "I",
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
        char for char in value
        if not unicodedata.combining(char)
    )

    return re.sub(r"\s+", " ", value).strip()


def clean_text(value):
    return re.sub(
        r"\s+",
        " ",
        str(value or ""),
    ).strip()


def safe_float(value):
    if value is None:
        return None

    text = str(value).strip()

    if not text or text in ("-", "--", "---", "—"):
        return None

    text = text.replace(",", ".")

    match = re.search(
        r"-?\d+(?:\.\d+)?",
        text,
    )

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


def load_state():
    if not os.path.exists(STATE_FILE):
        return {
            "version": VERSION,
            "runs": 0,
        }

    try:
        with open(
            STATE_FILE,
            "r",
            encoding="utf-8",
        ) as file:
            data = json.load(file)

        if isinstance(data, dict):
            return data

    except Exception as error:
        print("State okunamadi:", error)

    return {
        "version": VERSION,
        "runs": 0,
    }


def save_state(state):
    temp = STATE_FILE + ".tmp"

    with open(
        temp,
        "w",
        encoding="utf-8",
    ) as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2,
        )

    os.replace(temp, STATE_FILE)


# ------------------------------------------------------------
# TELEGRAM
# ------------------------------------------------------------

def telegram_send(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram bilgileri eksik.")
        print(message)
        return False

    url = (
        "https://api.telegram.org/bot"
        + TELEGRAM_TOKEN
        + "/sendMessage"
    )

    chunks = []

    while len(message) > 3900:
        split_at = message.rfind(
            "\n",
            0,
            3900,
        )

        if split_at < 500:
            split_at = 3900

        chunks.append(message[:split_at])
        message = message[split_at:].lstrip()

    if message:
        chunks.append(message)

    success = True

    for chunk in chunks:
        try:
            response = requests.post(
                url,
                json={
                    "chat_id": TELEGRAM_CHAT_ID,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )

            if response.status_code != 200:
                print("Telegram hatasi:", response.text)
                success = False

            time.sleep(0.5)

        except Exception as error:
            print("Telegram gonderilemedi:", error)
            success = False

    return success


# ------------------------------------------------------------
# TARIH VE RESMI PDF ADRESLERI
# ------------------------------------------------------------

def get_turkey_date():
    return (
        datetime.now(timezone.utc)
        + timedelta(hours=3)
    ).date()


def get_pdf_candidates(track, race_date):
    year = race_date.strftime("%Y")
    folder_date = race_date.strftime("%Y-%m-%d")
    file_date = race_date.strftime("%d.%m.%Y")

    candidates = []

    for track_name in TRACKS[track]:
        encoded_name = quote(
            track_name,
            safe="",
        )

        # TJK günlük program PDF yolu.
        url = (
            "https://medya-cdn.tjk.org/raporftp/TJKPDF/"
            + year
            + "/"
            + folder_date
            + "/PDFOzet/GunlukYarisProgrami/"
            + file_date
            + "-"
            + encoded_name
            + "-GunlukYarisProgrami-TR.pdf"
        )

        candidates.append(url)

    return candidates


def download_official_pdf(track, race_date):
    for url in get_pdf_candidates(track, race_date):
        try:
            response = requests.get(
                url,
                headers=HEADERS,
                timeout=TIMEOUT,
            )

            if response.status_code != 200:
                continue

            content_type = response.headers.get(
                "Content-Type",
                "",
            ).lower()

            if (
                "pdf" not in content_type
                and not response.content.startswith(b"%PDF")
            ):
                continue

            if not response.content.startswith(b"%PDF"):
                continue

            return response.content, url

        except Exception as error:
            print(
                track,
                "PDF indirilemedi:",
                error,
            )

    return None, None


# ------------------------------------------------------------
# PDF TABLO BASLIKLARI
# ------------------------------------------------------------

HEADER_ALIASES = {
    "number": [
        "NO",
        "AT NO",
        "AT NUMARASI",
        "SIRA",
        "SILK NO",
    ],
    "name": [
        "AT ISMI",
        "AT ADI",
        "AT",
        "HORSE",
        "HORSE NAME",
    ],
    "age": [
        "YAS",
        "AGE",
    ],
    "weight": [
        "KILO",
        "KG",
        "WEIGHT",
    ],
    "jockey": [
        "JOKEY",
        "BINICI",
        "JOCKEY",
    ],
    "hp": [
        "HP",
        "HND",
        "HANDIKAP",
        "HANDIKAP PUANI",
        "RATING",
    ],
    "form": [
        "SON 6",
        "SON6",
        "SON 6 YARIS",
        "SON 6 YARIŞ",
        "FORM",
        "LAST 6",
        "LAST 6 RACE",
    ],
    "agf": [
        "AGF",
    ],
}


def identify_columns(header_row):
    if not header_row:
        return None

    labels = [
        normalize(cell)
        for cell in header_row
    ]

    result = {}

    for key, aliases in HEADER_ALIASES.items():
        for index, label in enumerate(labels):
            if label in [
                normalize(alias)
                for alias in aliases
            ]:
                result[key] = index
                break

    # At numarası ve adı kesin bulunmalı.
    if "number" not in result or "name" not in result:
        return None

    return result


def get_column(row, mapping, key):
    index = mapping.get(key)

    if index is None or index >= len(row):
        return None

    return clean_text(row[index])


# ------------------------------------------------------------
# AT NUMARASI VE FORM OKUMA
# ------------------------------------------------------------

def parse_horse_number(value):
    if value is None:
        return None

    text = clean_text(value)

    # Örnek: 11, 11(5), 11.
    match = re.match(
        r"^\s*(\d+)",
        text,
    )

    if not match:
        return None

    number = safe_int(match.group(1))

    if number is None or number < 1 or number > 30:
        return None

    return number


def clean_horse_name(value):
    name = clean_text(value)

    # PDF tablosundaki ad hücresi dışında
    # başka hücrelerden isim tamamlanmaz.
    name = re.sub(
        r"\s+",
        " ",
        name,
    ).strip()

    if not name:
        return ""

    # At adı hücresine takı veya soy bilgisi karışmışsa
    # otomatik kesmek yerine veri şüpheli sayılacak.
    suspicious = [
        "SATIS BEDELI",
        "SATIŞ BEDELİ",
        "SAHIBI:",
        "SAHİBİ:",
        "ANTRENOR:",
        "ANTRENÖR:",
        "KG K",
        "KG DB",
    ]

    normalized = normalize(name)

    for marker in suspicious:
        if marker in normalized:
            return ""

    return name[:65]


def parse_form(value):
    if value is None:
        return None

    text = normalize(value)

    # Form hücresinde yalnızca rakamlar olmalı.
    # Örn. 070075. Başka açıklamalar puanlanmaz.
    compact = re.sub(
        r"[\s./-]",
        "",
        text,
    )

    if not re.fullmatch(r"[0-9]{1,8}", compact):
        return None

    digits = compact[-6:]

    point_map = {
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

    scores = [
        point_map[digit]
        for digit in digits
    ]

    # Form sırasının eskiden yeniye mi yoksa
    # yeniden eskiye mi verildiği varsayılmaz.
    # Altı yarışın ortalaması alınır.
    return round(
        sum(scores) / len(scores),
        2,
    )


# ------------------------------------------------------------
# PDF TABLOSU OKUMA
# ------------------------------------------------------------

def parse_pdf_tables(pdf_bytes, track):
    races = []

    try:
        document = fitz.open(
            stream=pdf_bytes,
            filetype="pdf",
        )

    except Exception as error:
        return [], "PDF AÇILAMADI: " + str(error)

    for page_index, page in enumerate(document):
        page_text = page.get_text("text")

        normalized_text = normalize(page_text)

        race_match = re.search(
            r"(\d+)\s*\.?\s*KOSU",
            normalized_text,
        )

        if not race_match:
            continue

        race_number = safe_int(
            race_match.group(1)
        )

        if not race_number:
            continue

        distance_match = re.search(
            r"(\d{3,4})\s*(?:M|METRE)",
            normalized_text,
        )

        distance = (
            int(distance_match.group(1))
            if distance_match
            else None
        )

        if "SENTETIK" in normalized_text or "FIBER SAND" in normalized_text:
            surface = "Sentetik"
        elif "CIM" in normalized_text or "GRASS" in normalized_text:
            surface = "Çim"
        elif "KUM" in normalized_text or "DIRT" in normalized_text:
            surface = "Kum"
        else:
            surface = None

        # Altılı başlangıcı sadece aynı koşunun
        # resmi PDF metninde açıkça geçiyorsa kabul edilir.
        sixfold_start = bool(
            re.search(
                r"1\s*\.?\s*6\s*LI\s*GANYAN"
                r".{0,100}BU\s*KOSUDAN\s*BASLAR",
                normalized_text,
            )
        )

        try:
            finder = page.find_tables()
            tables = finder.tables
        except Exception as error:
            print(
                "Tablo algilama hatasi:",
                track,
                race_number,
                error,
            )
            continue

        race_horses = []

        for table in tables:
            try:
                extracted = table.extract()
            except Exception:
                continue

            if not extracted or len(extracted) < 2:
                continue

            header_index = None
            column_map = None

            for index, row in enumerate(extracted[:5]):
                mapping = identify_columns(row)

                if mapping:
                    header_index = index
                    column_map = mapping
                    break

            if column_map is None:
                continue

            for row in extracted[header_index + 1:]:
                if not row:
                    continue

                number_raw = get_column(
                    row,
                    column_map,
                    "number",
                )

                name_raw = get_column(
                    row,
                    column_map,
                    "name",
                )

                number = parse_horse_number(
                    number_raw
                )

                name = clean_horse_name(
                    name_raw
                )

                if number is None or not name:
                    continue

                weight = safe_float(
                    get_column(
                        row,
                        column_map,
                        "weight",
                    )
                )

                hp = safe_float(
                    get_column(
                        row,
                        column_map,
                        "hp",
                    )
                )

                form_text = get_column(
                    row,
                    column_map,
                    "form",
                )

                form_score = parse_form(
                    form_text
                )

                age = get_column(
                    row,
                    column_map,
                    "age",
                )

                jockey = get_column(
                    row,
                    column_map,
                    "jockey",
                )

                agf = get_column(
                    row,
                    column_map,
                    "agf",
                )

                race_horses.append({
                    "number": number,
                    "name": name,
                    "age": age,
                    "weight": weight,
                    "jockey": jockey,
                    "hp": hp,
                    "form_text": form_text,
                    "form_score": form_score,
                    "agf": agf,
                    "score": None,
                    "eligible": False,
                    "quality": "VERI YETERSIZ",
                })

        # Aynı at numarası iki kez geldiyse PDF tablosu
        # belirsiz kabul edilir; tahmin yapılmaz.
        numbers = [
            horse["number"]
            for horse in race_horses
        ]

        if len(numbers) != len(set(numbers)):
            print(
                track,
                race_number,
                "tekrar eden at numarasi; kosu reddedildi."
            )
            continue

        # At numaraları 1'den başlamalı ve sıralı olmalı.
        if not race_horses:
            continue

        race_horses.sort(
            key=lambda horse: horse["number"]
        )

        races.append({
            "track": track,
            "race_number": race_number,
            "distance": distance,
            "surface": surface,
            "horses": race_horses,
            "horse_count": len(race_horses),
            "sixfold_start": sixfold_start,
            "page": page_index + 1,
            "source": "TJK RESMI PDF",
        })

    document.close()

    if not races:
        return [], "PDF İNDİRİLDİ AMA TABLOLAR OKUNAMADI"

    return races, None


# ------------------------------------------------------------
# VERI KONTROLU VE PUANLAMA
# ------------------------------------------------------------

def analyze_race(race):
    horses = race["horses"]

    valid_hp = [
        horse["hp"]
        for horse in horses
        if horse.get("hp") is not None
    ]

    if valid_hp:
        minimum = min(valid_hp)
        maximum = max(valid_hp)
    else:
        minimum = None
        maximum = None

    for horse in horses:
        form = horse.get("form_score")
        hp = horse.get("hp")

        hp_score = None

        if hp is not None and minimum is not None:
            if maximum == minimum:
                hp_score = 50.0
            else:
                hp_score = (
                    50
                    + (
                        (hp - minimum)
                        / (maximum - minimum)
                    ) * 50
                )

        horse["hp_score"] = (
            round(hp_score, 2)
            if hp_score is not None
            else None
        )

        # Güçlü aday puanı için hem form hem HP gerekir.
        # Kilo tek başına atı güçlü aday yapamaz.
        if form is None or hp is None:
            horse["score"] = None
            horse["eligible"] = False

            if form is None and hp is None:
                horse["quality"] = "FORM VE HP YOK"
            elif form is None:
                horse["quality"] = "FORM VERISI YOK"
            else:
                horse["quality"] = "HP VERISI YOK"

            continue

        # Form %60, HP %40.
        # Bu bir kazanma olasılığı değildir.
        score = (
            form * 0.60
            + horse["hp_score"] * 0.40
        )

        horse["score"] = round(
            score,
            2,
        )

        horse["eligible"] = True
        horse["quality"] = "FORM + HP VAR"

    race["horses"].sort(
        key=lambda horse: (
            horse["eligible"],
            horse["score"] if horse["score"] is not None else -1,
        ),
        reverse=True,
    )

    race["eligible_count"] = sum(
        1
        for horse in race["horses"]
        if horse["eligible"]
    )


# ------------------------------------------------------------
# HIPODROM PROGRAMLARI
# ------------------------------------------------------------

def get_all_programs():
    race_date = get_turkey_date()

    all_races = []
    track_status = {}

    for track in TRACKS:
        pdf_bytes, pdf_url = download_official_pdf(
            track,
            race_date,
        )

        if not pdf_bytes:
            track_status[track] = (
                "RESMI PDF BULUNAMADI"
            )
            continue

        races, error = parse_pdf_tables(
            pdf_bytes,
            track,
        )

        if error:
            track_status[track] = error
            continue

        for race in races:
            analyze_race(race)

        races.sort(
            key=lambda race: race["race_number"]
        )

        all_races.extend(races)

        track_status[track] = (
            str(len(races))
            + " KOSU OKUNDU"
        )

        print(
            track,
            "kosu:",
            len(races),
            "PDF:",
            pdf_url,
        )

        time.sleep(0.4)

    all_races.sort(
        key=lambda race: (
            list(TRACKS.keys()).index(
                race["track"]
            ),
            race["race_number"],
        )
    )

    return all_races, track_status


# ------------------------------------------------------------
# ALTILI GANYAN
# ------------------------------------------------------------

def create_coupon(races):
    by_track = {}

    for race in races:
        by_track.setdefault(
            race["track"],
            [],
        ).append(race)

    selected = None

    for track, track_races in by_track.items():
        track_races.sort(
            key=lambda race: race["race_number"]
        )

        starts = [
            race
            for race in track_races
            if race.get("sixfold_start")
        ]

        for start_race in starts:
            start_number = start_race["race_number"]

            six_races = [
                race
                for race in track_races
                if start_number
                <= race["race_number"]
                <= start_number + 5
            ]

            six_races.sort(
                key=lambda race: race["race_number"]
            )

            numbers = [
                race["race_number"]
                for race in six_races
            ]

            expected = list(
                range(
                    start_number,
                    start_number + 6,
                )
            )

            if numbers == expected:
                selected = (
                    track,
                    six_races,
                )
                break

        if selected:
            break

    # Gercek Altılı başlangıcı doğrulanmadıysa
    # başka koşularla kupon uydurulmaz.
    if not selected:
        return None

    track, six_races = selected

    legs = []

    for race in six_races:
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
                    track
                    + " "
                    + str(race["race_number"])
                    + ". kosuda yeterli verili at bulunamadi."
                )
            }

        legs.append({
            "race": race,
            "eligible": eligible,
            "selections": [eligible[0]],
        })

    combinations = 1

    # 100 TL sınırı içinde, puan farkı en küçük
    # ayaklara ikinci at eklenir.
    while True:
        best_leg = None
        best_gap = None

        for leg in legs:
            if len(leg["selections"]) >= 2:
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

    cost = combinations * UNIT_PRICE

    return {
        "track": track,
        "legs": legs,
        "combinations": combinations,
        "cost": round(cost, 2),
        "remaining": round(
            TOTAL_BUDGET - cost,
            2,
        ),
    }


# ------------------------------------------------------------
# SIRALI IKILI
# ------------------------------------------------------------

def create_best_pair(races):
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

        # Aşırı puan farkı olan koşular
        # sıralı ikili için otomatik seçilmez.
        if gap > 25:
            continue

        combined = (
            first["score"] * 0.55
            + second["score"] * 0.45
            - gap * 0.15
        )

        candidates.append({
            "race": race,
            "first": first,
            "second": second,
            "alternative": (
                eligible[2]
                if len(eligible) > 2
                else None
            ),
            "combined": round(combined, 2),
        })

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: item["combined"],
        reverse=True,
    )

    return candidates[0]


# ------------------------------------------------------------
# RAPOR
# ------------------------------------------------------------

def horse_line(horse):
    number = horse.get("number", "?")
    name = horse.get("name", "İsimsiz")

    if horse.get("score") is None:
        score = "Puanlanmadı"
    else:
        score = str(horse["score"])

    return (
        str(number)
        + " - "
        + name
        + " | "
        + score
        + " | "
        + horse.get("quality", "")
    )


def race_report(race):
    distance = (
        str(race["distance"]) + " m"
        if race.get("distance")
        else "Mesafe doğrulanamadı"
    )

    surface = (
        race["surface"]
        if race.get("surface")
        else "Pist doğrulanamadı"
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
        1,
    ):
        lines.append(
            str(index)
            + ") "
            + horse_line(horse)
        )

    lines.append(
        "Yeterli veri: "
        + str(race["eligible_count"])
        + "/"
        + str(race["horse_count"])
    )

    return "\n".join(lines)


def coupon_report(coupon):
    lines = [
        "",
        "🎟️ 100 TL ORNEK ALTILI GANYAN",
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
        1,
    ):
        race_number = leg["race"]["race_number"]

        selected = " / ".join(
            str(horse["number"])
            + " "
            + horse["name"]
            for horse in leg["selections"]
        )

        lines.append(
            str(index)
            + ". Ayak - "
            + str(race_number)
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


def pair_report(pair):
    lines = [
        "",
        "🥇 EN GÜÇLÜ 1 ADET SIRALI İKİLİ",
    ]

    if not pair:
        lines.append(
            "Yeterli veriye sahip uygun koşu bulunamadı. "
            "Sıralı ikili tahmini verilmedi."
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

    if pair.get("alternative"):
        lines.append(
            "Alternatif: "
            + str(pair["alternative"]["number"])
            + " - "
            + pair["alternative"]["name"]
        )
    else:
        lines.append(
            "Alternatif: Yeterli verili başka at yok."
        )

    lines.append(
        "Bu bir analiz tahminidir; garanti değildir."
    )

    return "\n".join(lines)


def build_report(races, track_status):
    now = datetime.now(
        timezone.utc
    ).strftime("%Y-%m-%d %H:%M UTC")

    total_horses = sum(
        race["horse_count"]
        for race in races
    )

    valid_horses = sum(
        race["eligible_count"]
        for race in races
    )

    lines = [
        "🏇 TJK AT YARIŞI ANALİZİ v" + VERSION,
        "Saat: " + now,
        "",
        "Veri kaynağı: TJK günlük resmi yarış programı PDF",
        "Puanlar kazanma olasılığı değildir.",
        "",
        "HIPODROM DURUMU",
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
        "Analiz edilen koşu: "
        + str(len(races)),
        "Analiz edilen at: "
        + str(total_horses),
        "Form + HP verisi bulunan at: "
        + str(valid_horses),
        "",
        "📋 KOŞU ANALİZLERİ",
        "",
    ])

    for race in races:
        lines.append(
            race_report(race)
        )
        lines.append("")

    coupon = create_coupon(races)
    pair = create_best_pair(races)

    lines.append(
        coupon_report(coupon)
    )

    lines.append(
        pair_report(pair)
    )

    lines.extend([
        "",
        "⚠️ AÇIKLAMALAR",
        "At numarası ve at adı ayrı PDF sütunlarından okunur.",
        "Form ve HP verisi eksikse at güçlü aday puanı alamaz.",
        "Kilo tek başına performans puanı oluşturmaz.",
        "Pist veya mesafe okunamazsa tahmin için doğrulanmış sayılmaz.",
        "Altılı başlangıcı bulunamazsa kupon oluşturulmaz.",
        "Gerçek bahis yapılmaz.",
    ])

    return "\n".join(lines)


# ------------------------------------------------------------
# ANA PROGRAM
# ------------------------------------------------------------

def main():
    print("=" * 60)
    print("TJK ANALIZ BOTU v" + VERSION)
    print("=" * 60)

    state = load_state()

    races, track_status = get_all_programs()

    if not races:
        message = (
            "TJK ANALİZ BOTU v"
            + VERSION
            + "\n\n"
            + "Resmi TJK PDF programlarından okunabilir "
            + "yarış tablosu elde edilemedi.\n"
            + "Tahmin üretilmedi. Veri uydurulmadı.\n\n"
            + json.dumps(
                track_status,
                ensure_ascii=False,
                indent=2,
            )
        )

        telegram_send(message)

        raise RuntimeError(
            "Resmi program verisi okunamadi."
        )

    report = build_report(
        races,
        track_status,
    )

    print(report)

    telegram_send(report)

    state["version"] = VERSION
    state["runs"] = int(
        state.get("runs", 0)
    ) + 1

    state["last_run"] = datetime.now(
        timezone.utc
    ).isoformat()

    state["last_races"] = len(races)

    state["last_horses"] = sum(
        race["horse_count"]
        for race in races
    )

    state["track_status"] = track_status

    save_state(state)

    print("Analiz tamamlandi.")


if __name__ == "__main__":
    main()
