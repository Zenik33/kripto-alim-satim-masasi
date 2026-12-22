
# -*- coding: utf-8 -*-
# ============================================================
# TJK AT YARISI ANALIZ BOTU v1.4
#
# TJK GUNLUK YARIS PROGRAMI PDF
# PDF METIN SATIRLARINDAN OKUMA
# KOSU / AT / START / FORM AYRISTIRMA
# GERCEK ALTILI BASLANGICINI BULMA
# 100 TL ORNEK ALTILI
# TEK SIRALI IKILI + ALTERNATIF
#
# HP VE GALOP VERISI OKUNMADAN PUAN URETILMEZ.
# BU SURUM FORM BILGISINI KULLANIR.
# GERCEK BAHIS GONDERMEZ.
# ============================================================

import os
import re
import io
import json
import time
import requests
import pdfplumber

from datetime import datetime, timezone, timedelta


VERSION = "1.4"

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

STATE_FILE = "tjk_state.json"

BUDGET = 100.0
UNIT_PRICE = 1.25
MAX_COMBINATIONS = int(BUDGET / UNIT_PRICE)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    )
}

TRACKS = {
    "ADANA": ["Adana"],
    "ANKARA": ["Ankara"],
    "ANTALYA": ["Antalya"],
    "BURSA": ["Bursa"],
    "ISTANBUL": ["Istanbul", "İstanbul"],
    "IZMIR": ["Izmir", "İzmir"],
    "KOCAELI": ["Kocaeli"],
}

EXCLUDED_TRACKS = [
    "Diyarbakır",
    "Elazığ",
    "Şanlıurfa",
]


# ============================================================
# GENEL YARDIMCILAR
# ============================================================

def clean(value):
    return re.sub(
        r"\s+",
        " ",
        str(value or "")
    ).strip()


def normalize(value):
    value = str(value or "").upper()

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

    return re.sub(r"\s+", " ", value).strip()


def turkey_now():
    return datetime.now(timezone.utc) + timedelta(hours=3)


def telegram_send(message):
    if not TOKEN or not CHAT_ID:
        print("Telegram ayarlari bulunamadi.")
        print(message)
        return False

    url = (
        "https://api.telegram.org/bot"
        + TOKEN
        + "/sendMessage"
    )

    chunks = []

    while len(message) > 3900:
        position = message.rfind("\n", 0, 3900)

        if position < 500:
            position = 3900

        chunks.append(message[:position])
        message = message[position:].lstrip()

    if message:
        chunks.append(message)

    success = True

    for chunk in chunks:
        try:
            response = requests.post(
                url,
                json={
                    "chat_id": CHAT_ID,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
                timeout=30,
            )

            if response.status_code != 200:
                print("Telegram hatasi:", response.text)
                success = False

            time.sleep(0.5)

        except Exception as error:
            print("Telegram gonderim hatasi:", error)
            success = False

    return success


# ============================================================
# PDF ADRESLERI
# ============================================================

def pdf_url_candidates(track, date):
    year = date.strftime("%Y")
    folder_date = date.strftime("%Y-%m-%d")
    file_date = date.strftime("%d.%m.%Y")

    urls = []

    for track_name in TRACKS[track]:
        filename = (
            file_date
            + "-"
            + track_name
            + "-GunlukYarisProgrami-TR.pdf"
        )

        url = (
            "https://medya-cdn.tjk.org/raporftp/TJKPDF/"
            + year
            + "/"
            + folder_date
            + "/PDF/GunlukYarisProgrami/"
            + filename
        )

        urls.append(url)

    return urls


def download_program(track, date):
    candidates = pdf_url_candidates(track, date)

    last_error = "PDF bulunamadi"

    for url in candidates:
        try:
            response = requests.get(
                url,
                headers=HEADERS,
                timeout=35,
            )

            if response.status_code == 404:
                last_error = "HTTP 404"
                continue

            if response.status_code != 200:
                last_error = "HTTP " + str(response.status_code)
                continue

            if not response.content.startswith(b"%PDF"):
                last_error = "Gelen dosya PDF degil"
                continue

            return response.content, url, None

        except Exception as error:
            last_error = str(error)

    return None, None, last_error


# ============================================================
# KOSU BLOKLARINI BUL
# ============================================================

def is_race_heading(line):
    return bool(
        re.match(
            r"^\s*\d{1,2}\s*\.?\s*K[oö]şu\s*$",
            line,
            re.IGNORECASE
        )
    )


def race_number_from_heading(line):
    match = re.search(
        r"(\d{1,2})",
        line
    )

    return int(match.group(1)) if match else None


def split_race_blocks(text):
    lines = [
        clean(line)
        for line in (text or "").splitlines()
        if clean(line)
    ]

    blocks = []
    current_number = None
    current_lines = []

    for line in lines:
        if is_race_heading(line):
            if current_number is not None:
                blocks.append({
                    "number": current_number,
                    "lines": current_lines,
                })

            current_number = race_number_from_heading(line)
            current_lines = []
        elif current_number is not None:
            current_lines.append(line)

    if current_number is not None:
        blocks.append({
            "number": current_number,
            "lines": current_lines,
        })

    return blocks


# ============================================================
# KOSU BILGILERI
# ============================================================

def parse_race_metadata(lines):
    text = " ".join(lines)
    normalized = normalize(text)

    distance_match = re.search(
        r"(\d{3,4})\s*M(?:ETRE)?",
        normalized
    )

    distance = (
        int(distance_match.group(1))
        if distance_match
        else None
    )

    surface = None

    for line in lines:
        normalized_line = normalize(line)

        if normalized_line == "KUM":
            surface = "Kum"
            break

        if normalized_line == "SENTETIK":
            surface = "Sentetik"
            break

        if normalized_line in ("CIM", "ÇIM"):
            surface = "Çim"
            break

    sixfold_start = False

    for line in lines:
        normalized_line = normalize(line)

        if re.search(
            r"\b6\s*['’]?\s*LI\s+GANYAN\b",
            normalized_line
        ):
            sixfold_start = True
            break

    return {
        "distance": distance,
        "surface": surface,
        "sixfold_start": sixfold_start,
    }


# ============================================================
# AT SATIRI OKUMA
# ============================================================

def is_horse_number(line):
    return bool(
        re.fullmatch(
            r"\d{1,2}",
            clean(line)
        )
    )


def is_gate_number(line):
    return bool(
        re.fullmatch(
            r"\(\s*\d{1,2}\s*\)",
            clean(line)
        )
    )


def parse_gate_number(line):
    match = re.search(
        r"\d+",
        line
    )

    return int(match.group()) if match else None


def is_detail_line(line):
    return bool(
        re.match(
            r"^\d+\s*[yY]\s",
            clean(line)
        )
    )


def parse_form_from_detail(line):
    """
    Günlük programdaki detay satırının sonundaki
    son yarış formunu alır.

    Örnek:
    5y a a 56,5 SONALP-AHUNİGAR 6 6 070075

    Son değer: 070075

    HP alanı bu sürümde kullanılmaz.
    """

    text = clean(line)

    match = re.search(
        r"([0-9]{3,6}(?:-[0-9]{1,2})?)\s*$",
        text
    )

    if not match:
        return None

    form = match.group(1)

    digits = re.sub(
        r"[^0-9]",
        "",
        form
    )

    if len(digits) < 3:
        return None

    return digits[-6:]


def form_score(form):
    if not form:
        return None

    points = {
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

    values = [
        points[digit]
        for digit in form
        if digit in points
    ]

    if not values:
        return None

    return round(
        sum(values) / len(values),
        2
    )


# ============================================================
# JOKEYDEN AT ADINI AYIR
# ============================================================

def extract_horse_name(identity_lines):
    """
    At ismi ve jokey aynı satırda olduğunda
    jokey adının başladığı noktayı ayırır.

    Örnek:
    ROCKSTAR S.ÇELİK R.TAŞDELEN R. ENV. ADVAN

    At adı:
    ROCKSTAR
    """

    combined = clean(
        " ".join(identity_lines)
    )

    if not combined:
        return None

    jockey_pattern = re.compile(
        r"\b(?:[A-ZÇĞİÖŞÜ]\.){1,3}"
        r"[A-ZÇĞİÖŞÜ][A-ZÇĞİÖŞÜ'-]*",
        re.IGNORECASE
    )

    match = jockey_pattern.search(combined)

    if match:
        name = clean(
            combined[:match.start()]
        )
    else:
        # Jokey sınırı bulunamazsa satırın tamamını
        # at adı kabul etmiyoruz. Yanlış isim üretmemek
        # için ilk satırdaki metni sınırlıyoruz.
        name = clean(identity_lines[0])

    name = re.sub(
        r"\s+\(SATILIK\)$",
        "",
        name,
        flags=re.IGNORECASE
    )

    name = clean(name)

    if not name:
        return None

    if len(name) > 55:
        return None

    return name


# ============================================================
# AT KAYDI
# ============================================================

def parse_horse_record(number, gate, identity_lines, detail_line):
    name = extract_horse_name(identity_lines)

    if not name:
        return None

    form = parse_form_from_detail(
        detail_line
    )

    score = form_score(form)

    return {
        "number": number,
        "gate": gate,
        "name": name,
        "form": form,
        "score": score,
        "eligible": score is not None,
        "quality": (
            "FORM VAR"
            if score is not None
            else "FORM VERISI YOK"
        ),
    }


def parse_horses_from_race(lines):
    horses = []
    index = 0

    while index < len(lines):
        line = lines[index]

        if not is_horse_number(line):
            index += 1
            continue

        horse_number = int(line)

        if index + 2 >= len(lines):
            break

        if not is_gate_number(lines[index + 1]):
            index += 1
            continue

        gate = parse_gate_number(
            lines[index + 1]
        )

        cursor = index + 2
        identity_lines = []
        detail_line = None

        while cursor < len(lines):
            candidate = lines[cursor]

            if is_detail_line(candidate):
                detail_line = candidate
                break

            # Yeni at numarası gelmiş ama detay satırı
            # bulunamamışsa bu kayıt eksik kabul edilir.
            if (
                is_horse_number(candidate)
                and cursor + 1 < len(lines)
                and is_gate_number(lines[cursor + 1])
            ):
                break

            # Koşu bahis açıklamasına geldiysek dur.
            normalized = normalize(candidate)

            if (
                "GANYAN" in normalized
                and "BU KOSUDAN BASLAR" in normalized
            ):
                break

            identity_lines.append(candidate)
            cursor += 1

        if detail_line:
            horse = parse_horse_record(
                horse_number,
                gate,
                identity_lines,
                detail_line
            )

            if horse:
                horses.append(horse)

            index = cursor + 1
        else:
            index += 1

    # Aynı at numarası birden fazla geldiyse
    # koşuyu güvenilir kabul etme.
    numbers = [
        horse["number"]
        for horse in horses
    ]

    if len(numbers) != len(set(numbers)):
        return []

    horses.sort(
        key=lambda horse: horse["number"]
    )

    return horses


# ============================================================
# PDF OKUMA
# ============================================================

def extract_program(pdf_bytes, track):
    races = []

    try:
        pdf = pdfplumber.open(
            io.BytesIO(pdf_bytes)
        )
    except Exception as error:
        return [], "PDF ACILAMADI: " + str(error)

    try:
        full_text = []

        for page in pdf.pages:
            page_text = page.extract_text(
                layout=False
            ) or ""

            full_text.append(page_text)

    finally:
        pdf.close()

    text = "\n".join(full_text)

    blocks = split_race_blocks(text)

    if not blocks:
        return [], "KOSU BASLIKLARI OKUNAMADI"

    for block in blocks:
        metadata = parse_race_metadata(
            block["lines"]
        )

        horses = parse_horses_from_race(
            block["lines"]
        )

        if not horses:
            print(
                track,
                block["number"],
                "kosusunda at satirlari okunamadi."
            )
            continue

        race = {
            "track": track,
            "race_number": block["number"],
            "distance": metadata["distance"],
            "surface": metadata["surface"],
            "sixfold_start": metadata["sixfold_start"],
            "horses": horses,
            "horse_count": len(horses),
            "eligible_count": sum(
                1
                for horse in horses
                if horse["eligible"]
            ),
        }

        races.append(race)

    if not races:
        return [], "PDF INDIRILDI AMA AT SATIRLARI OKUNAMADI"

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
# HIPODROM TARAMA
# ============================================================

def scan_programs():
    date = turkey_now().date()

    all_races = []
    status = {}

    for track in TRACKS:
        print("Taranıyor:", track)

        pdf_bytes, url, error = download_program(
            track,
            date
        )

        if not pdf_bytes:
            status[track] = (
                "GUNLUK PDF BULUNAMADI: "
                + str(error)
            )
            continue

        races, parse_error = extract_program(
            pdf_bytes,
            track
        )

        if parse_error:
            status[track] = parse_error
            continue

        for race in races:
            race["source_url"] = url

        all_races.extend(races)

        status[track] = (
            str(len(races))
            + " KOSU OKUNDU"
        )

        print(
            track,
            len(races),
            "kosu okundu."
        )

        time.sleep(0.5)

    all_races.sort(
        key=lambda race: (
            list(TRACKS.keys()).index(race["track"]),
            race["race_number"]
        )
    )

    return all_races, status


# ============================================================
# KOSU ANALIZI
# ============================================================

def analyze_race(race):
    race["horses"].sort(
        key=lambda horse: (
            horse["score"] is not None,
            horse["score"] if horse["score"] is not None else -1
        ),
        reverse=True
    )

    race["eligible_count"] = sum(
        1
        for horse in race["horses"]
        if horse["eligible"]
    )


# ============================================================
# GERCEK ALTILI BASLANGICINDAN KUPON
# ============================================================

def find_six_race_group(races):
    by_track = {}

    for race in races:
        by_track.setdefault(
            race["track"],
            []
        ).append(race)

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

            expected = list(
                range(
                    start_number,
                    start_number + 6
                )
            )

            found = {
                race["race_number"]: race
                for race in track_races
            }

            if not all(
                number in found
                for number in expected
            ):
                continue

            group = [
                found[number]
                for number in expected
            ]

            return track, group

    return None, None


def create_coupon(races):
    track, six_races = find_six_race_group(
        races
    )

    if not six_races:
        return None

    legs = []

    for race in six_races:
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
                    + ". kosuda form verisi bulunamadi."
                )
            }

        legs.append({
            "race": race,
            "eligible": eligible,
            "selections": [eligible[0]],
        })

    combinations = 1

    while True:
        candidate_leg = None
        candidate_gap = None

        for leg in legs:
            if len(leg["selections"]) != 1:
                continue

            if len(leg["eligible"]) < 2:
                continue

            if combinations * 2 > MAX_COMBINATIONS:
                continue

            first = leg["eligible"][0]
            second = leg["eligible"][1]

            gap = first["score"] - second["score"]

            if (
                candidate_gap is None
                or gap < candidate_gap
            ):
                candidate_gap = gap
                candidate_leg = leg

        if candidate_leg is None:
            break

        candidate_leg["selections"].append(
            candidate_leg["eligible"][1]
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
# TEK SIRALI IKILI
# ============================================================

def find_best_pair(races):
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

        confidence_score = (
            first["score"] * 0.55
            + second["score"] * 0.45
            - gap * 0.10
        )

        candidates.append({
            "race": race,
            "first": first,
            "second": second,
            "alternative": alternative,
            "score": confidence_score,
        })

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: item["score"],
        reverse=True
    )

    return candidates[0]


# ============================================================
# RAPORLAMA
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

    for position, horse in enumerate(
        race["horses"][:5],
        1
    ):
        score_text = (
            str(horse["score"])
            if horse["score"] is not None
            else "PUANLANMADI"
        )

        form_text = (
            horse["form"]
            if horse["form"]
            else "YOK"
        )

        lines.append(
            str(position)
            + ") "
            + str(horse["number"])
            + " - "
            + horse["name"]
            + " | Start: "
            + str(horse["gate"])
            + " | Form: "
            + form_text
            + " | Puan: "
            + score_text
        )

    lines.append(
        "Form verisi bulunan at: "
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

    if coupon is None:
        lines.append(
            "Resmi programda gerçek 6'lı başlangıcı "
            "ve devamındaki 6 koşu doğrulanamadı."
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
        selections = " / ".join(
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
            + selections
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
        "Kullanilmayan butce: "
        + str(coupon["remaining"])
        + " TL",
    ])

    return "\n".join(lines)


def report_pair(pair):
    lines = [
        "",
        "🥇 EN GÜÇLÜ SIRALI İKİLİ TAHMİNİ"
    ]

    if not pair:
        lines.append(
            "Yeterli form verisi olan uygun koşu bulunamadı."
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
        "Sıralı tahmin puanı kazanma olasılığı değildir."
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

    form_horses = sum(
        race["eligible_count"]
        for race in races
    )

    lines = [
        "🏇 TJK AT YARIŞI ANALİZİ v" + VERSION,
        "Saat: " + now,
        "",
        "Kaynak: TJK günlük yarış programı PDF",
        "Puanlama: Son yarış formu",
        "HP ve galop verisi bu sürümde puanlamaya dahil değildir.",
        "Puanlar kazanma olasılığı değildir.",
        "",
        "HIPODROM DURUMU",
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
        "Okunan koşu: " + str(len(races)),
        "Okunan at: " + str(total_horses),
        "Form verisi bulunan at: " + str(form_horses),
        "",
        "📋 KOŞU ANALİZLERİ",
        "",
    ])

    for race in races:
        analyze_race(race)
        lines.append(
            report_race(race)
        )
        lines.append("")

    coupon = create_coupon(races)
    pair = find_best_pair(races)

    lines.append(
        report_coupon(coupon)
    )

    lines.append(
        report_pair(pair)
    )

    lines.extend([
        "",
        "⚠️ AÇIKLAMALAR",
        "Eksik form verisi olan atlara puan verilmez.",
        "HP veya galop verisi tahmin edilerek eklenmez.",
        "Altılı başlangıcı resmi PDF'den doğrulanır.",
        "Gerçek bahis oynanmaz.",
        "Kazanç garantisi yoktur.",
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
            + "Okunabilir yarış verisi bulunamadı.\n\n"
            + json.dumps(
                status,
                ensure_ascii=False,
                indent=2
            )
        )

        telegram_send(message)

        raise RuntimeError(
            "TJK gunluk program verisi okunamadi."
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
