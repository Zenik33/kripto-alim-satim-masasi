
import os
import re
import json
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser

import requests

# =========================================================
# TJK AT YARISI ANALIZI v3.2
# YAPILANDIRILMIS YARIS TABLOSU OKUMA
# SADECE ANALIZ YAPAR - BAHIS OYNATMAZ
# =========================================================

VERSION = "3.2"

BASE_URL = "https://tjkbulten.com"

HIPODROMLAR = {
    "Adana": "adana",
    "Ankara": "ankara",
    "Antalya": "antalya",
    "Bursa": "bursa",
    "İstanbul": "istanbul",
    "İzmir": "izmir",
    "Kocaeli": "kocaeli",
}

AYLAR = {
    1: "ocak", 2: "subat", 3: "mart",
    4: "nisan", 5: "mayis", 6: "haziran",
    7: "temmuz", 8: "agustos", 9: "eylul",
    10: "ekim", 11: "kasim", 12: "aralik"
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    )
}

TIMEOUT = 25
MIN_AT_SAYISI = 2
MAX_TELEGRAM_LENGTH = 3800

# =========================================================
# HTML TABLO OKUYUCU
# =========================================================

class TableParser(HTMLParser):

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.table = None
        self.row = None
        self.cell = None
        self.in_cell = False

    def handle_starttag(self, tag, attrs):

        tag = tag.lower()

        if tag == "table":
            if self.table is None:
                self.table = []

        elif tag == "tr" and self.table is not None:
            self.row = []

        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
            self.in_cell = True

        elif tag == "br" and self.in_cell:
            self.cell.append(" ")

    def handle_data(self, data):

        if self.in_cell and self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):

        tag = tag.lower()

        if tag in ("td", "th") and self.in_cell:
            value = " ".join(" ".join(self.cell).split())
            self.row.append(value)
            self.cell = None
            self.in_cell = False

        elif tag == "tr" and self.row is not None:
            if self.table is not None and self.row:
                self.table.append(self.row)
            self.row = None

        elif tag == "table" and self.table is not None:
            if self.table:
                self.tables.append(self.table)
            self.table = None


# =========================================================
# METIN DUZENLEME
# =========================================================

def normalize(text):

    text = str(text or "").strip().lower()

    text = unicodedata.normalize("NFKD", text)
    text = "".join(
        c for c in text
        if not unicodedata.combining(c)
    )

    text = text.replace("ı", "i")
    text = re.sub(r"\s+", " ", text)

    return text


def clean_number(value):

    value = str(value or "").strip()
    value = value.replace(",", ".")

    match = re.search(r"-?\d+(?:\.\d+)?", value)

    if not match:
        return None

    try:
        return float(match.group())
    except Exception:
        return None


def extract_form(value):

    value = str(value or "")

    digits = re.findall(r"[0-9]", value)

    if not digits:
        return []

    return [int(x) for x in digits[-6:]]


def clean_horse_name(value):

    value = str(value or "").strip()

    value = re.sub(
        r"\b(KG|DB|SK|SKG|KUL|GKR|KDB)\b",
        " ",
        value,
        flags=re.IGNORECASE
    )

    value = re.sub(r"\s+", " ", value)

    return value.strip(" -|")


# =========================================================
# YARIS TABLOSU SUTUNLARINI BUL
# =========================================================

def find_column(headers, alternatives):

    normalized = [normalize(x) for x in headers]

    for alternative in alternatives:

        target = normalize(alternative)

        for index, header in enumerate(normalized):

            if target == header or target in header:
                return index

    return None


def parse_race_table(table, race_number):

    if not table or len(table) < 3:
        return []

    header_index = None

    for i, row in enumerate(table[:5]):

        joined = " ".join(normalize(x) for x in row)

        if (
            ("kilo" in joined)
            and ("jokey" in joined)
            and ("son 6" in joined or "son6" in joined)
        ):
            header_index = i
            break

    if header_index is None:
        return []

    headers = table[header_index]

    columns = {
        "number": find_column(headers, ["no", "sira"]),
        "name": find_column(headers, ["at ismi", "at adi", "at"]),
        "weight": find_column(headers, ["kilo"]),
        "jockey": find_column(headers, ["jokey"]),
        "form": find_column(headers, ["son 6", "son6"]),
        "handicap": find_column(headers, ["hnd", "handikap"]),
        "days": find_column(headers, ["kgs"]),
    }

    if (
        columns["name"] is None
        or columns["weight"] is None
        or columns["form"] is None
        or columns["handicap"] is None
    ):
        return []

    horses = []

    for row in table[header_index + 1:]:

        if len(row) <= max(
            columns["name"],
            columns["weight"],
            columns["form"],
            columns["handicap"]
        ):
            continue

        name = clean_horse_name(row[columns["name"]])

        if not name or len(name) < 2:
            continue

        weight = clean_number(row[columns["weight"]])
        handicap = clean_number(row[columns["handicap"]])

        if weight is None or handicap is None:
            continue

        if not 35 <= weight <= 75:
            continue

        if not 0 <= handicap <= 200:
            continue

        form = extract_form(row[columns["form"]])

        if not form:
            continue

        number = None

        if columns["number"] is not None:
            number = clean_number(row[columns["number"]])

        jockey = ""

        if columns["jockey"] is not None:
            jockey = row[columns["jockey"]].strip()

        days = None

        if columns["days"] is not None:
            days = clean_number(row[columns["days"]])

        horses.append({
            "race": race_number,
            "number": int(number) if number is not None else 0,
            "name": name,
            "weight": weight,
            "jockey": jockey,
            "form": form,
            "handicap": handicap,
            "days": days,
        })

    if len(horses) < MIN_AT_SAYISI:
        return []

    return horses


# =========================================================
# HIPODROM PROGRAMINI AL
# =========================================================

def get_program_url(track_slug, date_text):

    return (
        f"{BASE_URL}/{track_slug}/{date_text}"
    )


def get_track_data(track_name, track_slug, date_text):

    url = get_program_url(track_slug, date_text)

    try:

        response = requests.get(
            url,
            headers=HEADERS,
            timeout=TIMEOUT
        )

        if response.status_code == 404:
            return {
                "status": "no_program",
                "races": []
            }

        response.raise_for_status()

        parser = TableParser()
        parser.feed(response.text)

        races = []
        race_number = 0

        for table in parser.tables:

            horses = parse_race_table(
                table,
                race_number + 1
            )

            if horses:
                race_number += 1

                for horse in horses:
                    horse["race"] = race_number

                races.append(horses)

        if not races:
            return {
                "status": "unreadable",
                "races": [],
                "url": url
            }

        return {
            "status": "success",
            "races": races,
            "url": url
        }

    except requests.exceptions.HTTPError as exc:

        if exc.response is not None and exc.response.status_code == 404:
            return {
                "status": "no_program",
                "races": []
            }

        return {
            "status": "error",
            "races": [],
            "error": str(exc)
        }

    except Exception as exc:

        return {
            "status": "error",
            "races": [],
            "error": str(exc)
        }


# =========================================================
# PUANLAMA
# =========================================================

def form_score(form):

    if not form:
        return 0

    weights = [1.0, 0.85, 0.70, 0.55, 0.40, 0.25]

    total = 0
    weight_total = 0

    for index, position in enumerate(form):

        weight = weights[index]

        if position == 1:
            score = 100
        elif position == 2:
            score = 85
        elif position == 3:
            score = 72
        elif position == 4:
            score = 60
        elif position == 5:
            score = 48
        elif position == 6:
            score = 38
        elif position == 7:
            score = 28
        elif position == 8:
            score = 18
        elif position == 9:
            score = 10
        else:
            score = 0

        total += score * weight
        weight_total += weight

    if weight_total == 0:
        return 0

    return total / weight_total


def calculate_scores(horses):

    if not horses:
        return []

    handicaps = [
        h["handicap"]
        for h in horses
    ]

    weights = [
        h["weight"]
        for h in horses
    ]

    min_hp = min(handicaps)
    max_hp = max(handicaps)

    min_weight = min(weights)
    max_weight = max(weights)

    for horse in horses:

        if max_hp == min_hp:
            hp_score = 50
        else:
            hp_score = (
                (horse["handicap"] - min_hp)
                / (max_hp - min_hp)
            ) * 100

        if max_weight == min_weight:
            weight_score = 50
        else:
            weight_score = (
                (max_weight - horse["weight"])
                / (max_weight - min_weight)
            ) * 100

        recent_form = form_score(horse["form"])

        total = (
            recent_form * 0.55
            + hp_score * 0.35
            + weight_score * 0.10
        )

        horse["form_score"] = round(recent_form, 1)
        horse["hp_score"] = round(hp_score, 1)
        horse["weight_score"] = round(weight_score, 1)
        horse["score"] = round(total, 1)

    horses.sort(
        key=lambda x: x["score"],
        reverse=True
    )

    return horses


# =========================================================
# RAPOR OLUSTUR
# =========================================================

def build_report(results, report_date):

    lines = []

    lines.append(
        f"TJK AT YARISI ANALIZI v{VERSION}"
    )

    lines.append(
        f"Tarih: {report_date}"
    )

    lines.append(
        "Veri: Yapilandirilmis yaris tablolari"
    )

    lines.append(
        "Bu puanlar kazanma olasiligi degildir."
    )

    lines.append("--------------------------")

    total_races = 0
    total_horses = 0
    total_tracks = 0

    for track_name, result in results.items():

        status = result["status"]

        if status == "no_program":

            lines.append(
                f"\n{track_name}: Bugun program yok."
            )

            continue

        if status != "success":

            lines.append(
                f"\n{track_name}: Veri okunamadi."
            )

            continue

        total_tracks += 1

        lines.append(
            f"\n{track_name.upper()}"
        )

        for race_index, horses in enumerate(
            result["races"],
            start=1
        ):

            scored = calculate_scores(horses)

            if not scored:
                continue

            total_races += 1
            total_horses += len(scored)

            lines.append(
                f"\n{race_index}. Kosu | "
                f"{len(scored)} at"
            )

            for rank, horse in enumerate(
                scored[:3],
                start=1
            ):

                form_text = "".join(
                    str(x)
                    for x in horse["form"]
                )

                lines.append(
                    f"{rank}) {horse['number']} "
                    f"{horse['name']} "
                    f"| Puan {horse['score']:.1f} "
                    f"| HP {horse['handicap']:.0f} "
                    f"| Kilo {horse['weight']:g} "
                    f"| Son6 {form_text}"
                )

    lines.append(
        "\n--------------------------"
    )

    lines.append(
        f"Program bulunan hipodrom: {total_tracks}"
    )

    lines.append(
        f"Analiz edilen kosu: {total_races}"
    )

    lines.append(
        f"Analiz edilen at: {total_horses}"
    )

    lines.append(
        "\nNot: Bu sistem bahis veya kazanc garantisi vermez."
    )

    return "\n".join(lines)


# =========================================================
# TELEGRAM
# =========================================================

def send_telegram(message):

    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        print("Telegram bilgileri bulunamadi.")
        print(message)
        return False

    url = (
        f"https://api.telegram.org/bot{token}/sendMessage"
    )

    chunks = []

    while len(message) > MAX_TELEGRAM_LENGTH:

        cut = message.rfind(
            "\n",
            0,
            MAX_TELEGRAM_LENGTH
        )

        if cut < 1:
            cut = MAX_TELEGRAM_LENGTH

        chunks.append(message[:cut])
        message = message[cut:].lstrip()

    chunks.append(message)

    try:

        for chunk in chunks:

            payload = {
                "chat_id": chat_id,
                "text": chunk
            }

            response = requests.post(
                url,
                json=payload,
                timeout=TIMEOUT
            )

            response.raise_for_status()

            data = response.json()

            if not data.get("ok"):
                raise RuntimeError(str(data))

            time.sleep(1)

        return True

    except Exception as exc:

        print(
            "Telegram gonderim hatasi:",
            str(exc)
        )

        return False


# =========================================================
# ANA PROGRAM
# =========================================================

def main():

    turkey_time = timezone(
        timedelta(hours=3)
    )

    now = datetime.now(turkey_time)

    report_date = now.strftime("%d.%m.%Y")

    date_text = (
        f"{now.day:02d}-"
        f"{AYLAR[now.month]}-"
        f"{now.year}"
    )

    print(
        f"TJK ANALIZ v{VERSION} basliyor: "
        f"{report_date}"
    )

    results = {}

    for track_name, track_slug in HIPODROMLAR.items():

        print(
            f"{track_name} programi kontrol ediliyor..."
        )

        result = get_track_data(
            track_name,
            track_slug,
            date_text
        )

        results[track_name] = result

        if result["status"] == "success":

            race_count = len(result["races"])

            horse_count = sum(
                len(race)
                for race in result["races"]
            )

            print(
                f"{track_name}: "
                f"{race_count} kosu, "
                f"{horse_count} at okundu."
            )

        elif result["status"] == "no_program":

            print(
                f"{track_name}: Bugun program yok."
            )

        else:

            print(
                f"{track_name}: "
                f"Veri sorunu - "
                f"{result.get('error', 'Tablo okunamadi')}"
            )

    report = build_report(
        results,
        report_date
    )

    print("\n" + report)

    send_telegram(report)

    # Son raporu yerel dosyaya kaydet.
    try:

        with open(
            "tjk_son_rapor.txt",
            "w",
            encoding="utf-8"
        ) as file:

            file.write(report)

    except Exception as exc:

        print(
            "Rapor dosyasi kaydedilemedi:",
            str(exc)
        )


if __name__ == "__main__":
    main()
