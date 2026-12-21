
import os
import re
import json
import time
import html
import requests
from datetime import datetime
from zoneinfo import ZoneInfo
from html.parser import HTMLParser
from concurrent.futures import ThreadPoolExecutor, as_completed

# =========================================================
# TJK AT YARISI ANALIZI v3.9
# YAKIN ADAY GRUBU + EKSIK VERI KONTROLU
# SADECE ANALIZ - GERCEK BAHIS YOK
# =========================================================

VERSION = "3.9"

BASE_URL = "https://tjkbulten.com"

TRACKS = {
    "Adana": "adana",
    "Ankara": "ankara",
    "Antalya": "antalya",
    "Bursa": "bursa",
    "İstanbul": "istanbul",
    "İzmir": "izmir",
    "Kocaeli": "kocaeli",
}

TIMEOUT = 30
MAX_WORKERS = 7
TOP_HORSES = 5

# Liderin en fazla 3 puan gerisindeki atlar yakin aday grubudur.
CLOSE_GAP = 3.0

STATE_FILE = "tjk_state.json"

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,"
        "application/xml;q=0.9,*/*;q=0.8"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8",
}

# =========================================================
# METIN ISLEMLERI
# =========================================================

def clean_text(value):
    value = html.unescape(str(value or ""))
    value = value.replace("\xa0", " ")
    value = value.replace("\u200b", "")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize(value):
    value = clean_text(value).lower()

    replacements = {
        "ı": "i",
        "ş": "s",
        "ğ": "g",
        "ü": "u",
        "ö": "o",
        "ç": "c",
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    return value


def parse_number(value):
    value = clean_text(value)
    value = value.replace(",", ".")

    match = re.search(r"-?\d+(?:\.\d+)?", value)

    if not match:
        return None

    try:
        return float(match.group(0))
    except Exception:
        return None


# =========================================================
# HTML TABLO OKUYUCU
# v3.8'DE CALISAN YONTEM KORUNDU
# =========================================================

class TableParser(HTMLParser):

    def __init__(self):
        super().__init__()

        self.tables = []
        self.current_table = None
        self.current_row = None
        self.current_cell = None

        self.in_cell = False
        self.in_anchor = False

        self.current_anchor = []
        self.current_links = []

        self.table_depth = 0
        self.loose_rows = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()

        if tag == "table":

            if self.table_depth == 0:
                self.current_table = []

            self.table_depth += 1

        elif tag == "tr":

            self.current_row = []

        elif tag in ("td", "th"):

            self.current_cell = []
            self.current_links = []
            self.in_cell = True

        elif tag == "a" and self.in_cell:

            self.in_anchor = True
            self.current_anchor = []

    def handle_data(self, data):

        if self.in_cell and self.current_cell is not None:
            self.current_cell.append(data)

        if self.in_anchor:
            self.current_anchor.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()

        if tag == "a" and self.in_anchor:

            anchor_text = clean_text(
                " ".join(self.current_anchor)
            )

            if anchor_text:
                self.current_links.append(anchor_text)

            self.in_anchor = False
            self.current_anchor = []

        elif tag in ("td", "th") and self.in_cell:

            cell = {
                "text": clean_text(
                    " ".join(self.current_cell or [])
                ),
                "links": list(self.current_links),
            }

            if self.current_row is not None:
                self.current_row.append(cell)

            self.current_cell = None
            self.current_links = []
            self.in_cell = False

        elif tag == "tr":

            if self.current_row:

                if self.table_depth > 0 and self.current_table is not None:
                    self.current_table.append(self.current_row)
                else:
                    self.loose_rows.append(self.current_row)

            self.current_row = None

        elif tag == "table":

            if self.table_depth > 0:
                self.table_depth -= 1

            if self.table_depth == 0 and self.current_table is not None:

                if self.current_table:
                    self.tables.append(self.current_table)

                self.current_table = None

    def close(self):
        super().close()

        if self.current_row and self.table_depth > 0:
            if self.current_table is not None:
                self.current_table.append(self.current_row)

        if self.current_table:
            self.tables.append(self.current_table)

        if self.loose_rows:
            self.tables.append(self.loose_rows)


# =========================================================
# TARIH
# =========================================================

def get_race_date():

    manual_date = os.getenv("TJK_DATE", "").strip()

    if manual_date:

        try:
            dt = datetime.strptime(
                manual_date,
                "%Y-%m-%d"
            )

        except ValueError:
            raise ValueError(
                "TJK_DATE YYYY-MM-DD biciminde olmalidir."
            )

    else:

        dt = datetime.now(
            ZoneInfo("Europe/Istanbul")
        )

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

    slug = f"{dt.day}-{months[dt.month]}-{dt.year}"
    label = dt.strftime("%d.%m.%Y")

    return slug, label


# =========================================================
# SAYFA INDIRME
# =========================================================

def fetch_page(url):

    response = requests.get(
        url,
        headers=HEADERS,
        timeout=TIMEOUT
    )

    response.raise_for_status()

    response.encoding = (
        response.apparent_encoding or "utf-8"
    )

    return response.text


# =========================================================
# AT ISMI VE JOKEY
# =========================================================

def get_horse_name(cell):

    links = cell.get("links", [])

    if links:

        name = clean_text(links[0])

        if name and len(name) >= 2:
            return name

    value = clean_text(cell.get("text", ""))
    normalized = normalize(value)

    markers = [
        "kapali gozluk",
        "dil bagi",
        "starta kadar",
        "kulaklik",
        "burun bandi",
        "onden giris",
    ]

    positions = []

    for marker in markers:

        pos = normalized.find(marker)

        if pos >= 0:
            positions.append(pos)

    if positions:
        value = value[:min(positions)]

    pedigree = re.search(
        r"\b(?:USA|GB|IRE|AUS|FR|GER|JPN|NZ|ITY|ARG|BRZ)\s*[-–]",
        value,
        re.IGNORECASE
    )

    if pedigree:
        value = value[:pedigree.start()]

    return clean_text(value)


def get_jockey_name(cell):

    links = cell.get("links", [])

    if links:

        candidate = clean_text(links[0])

        if candidate:
            return candidate

    value = clean_text(cell.get("text", ""))

    match = re.match(
        r"^([A-ZÇĞİÖŞÜ]\.[A-ZÇĞİÖŞÜ]+)",
        value
    )

    if match:
        return match.group(1)

    return value


# =========================================================
# SUTUN BULMA
# =========================================================

ALIASES = {
    "number": ["no", "at no", "numara"],
    "name": ["at ismi", "at adi"],
    "age": ["yas"],
    "weight": ["kilo"],
    "jockey": ["jokey"],
    "form": ["son 6", "son6"],
    "hp": ["hnd", "hp", "handikap"],
    "agf": ["agf"],
    "start": ["st", "start"],
    "kgs": ["kgs"],
    "points": ["puan"],
}


def find_column(headers, aliases):

    normalized_headers = [
        normalize(value)
        for value in headers
    ]

    normalized_aliases = [
        normalize(value)
        for value in aliases
    ]

    for alias in normalized_aliases:

        for index, header in enumerate(normalized_headers):

            if header == alias:
                return index

    for alias in normalized_aliases:

        if len(alias) < 4:
            continue

        for index, header in enumerate(normalized_headers):

            if alias in header:
                return index

    return None


def get_column_map(header_row):

    headers = [
        cell.get("text", "")
        for cell in header_row
    ]

    columns = {}

    for key, aliases in ALIASES.items():

        columns[key] = find_column(
            headers,
            aliases
        )

    required = [
        "number",
        "name",
        "weight",
        "jockey",
        "form",
    ]

    if all(columns.get(key) is not None for key in required):
        return columns

    if len(headers) >= 12:

        return {
            "points": 0,
            "agf": 1,
            "number": 2,
            "name": 3,
            "age": 4,
            "weight": 5,
            "jockey": 6,
            "start": 8,
            "form": 9,
            "hp": 10,
            "kgs": 11,
        }

    return None


# =========================================================
# HUCRE OKUMA
# =========================================================

def get_cell(row, index):

    if index is None or index < 0 or index >= len(row):

        return {
            "text": "",
            "links": [],
        }

    return row[index]


def get_cell_text(row, index):

    return clean_text(
        get_cell(row, index).get("text", "")
    )


# =========================================================
# AT SATIRI
# =========================================================

def parse_horse_row(row, columns):

    if not columns:
        return None

    required = [
        "number",
        "name",
        "weight",
        "jockey",
        "form",
    ]

    if any(columns.get(key) is None for key in required):
        return None

    max_index = max(
        columns[key]
        for key in required
    )

    if len(row) <= max_index:
        return None

    number_text = get_cell_text(
        row,
        columns["number"]
    )

    if not re.fullmatch(r"\d{1,2}", number_text):
        return None

    number = int(number_text)

    if number < 1 or number > 30:
        return None

    name = get_horse_name(
        get_cell(row, columns["name"])
    )

    if not name or len(name) < 2:
        return None

    weight = parse_number(
        get_cell_text(row, columns["weight"])
    )

    if weight is None or not 35 <= weight <= 90:
        return None

    jockey = get_jockey_name(
        get_cell(row, columns["jockey"])
    )

    if not jockey:
        return None

    hp = None

    if columns.get("hp") is not None:

        hp = parse_number(
            get_cell_text(row, columns["hp"])
        )

        if hp is not None and not 0 <= hp <= 200:
            hp = None

    form = get_cell_text(
        row,
        columns["form"]
    )

    age = get_cell_text(
        row,
        columns.get("age")
    )

    agf = get_cell_text(
        row,
        columns.get("agf")
    )

    start = get_cell_text(
        row,
        columns.get("start")
    )

    kgs = get_cell_text(
        row,
        columns.get("kgs")
    )

    return {
        "number": number,
        "name": name,
        "age": age,
        "weight": weight,
        "jockey": jockey,
        "form": form,
        "hp": hp,
        "agf": agf,
        "start": start,
        "kgs": kgs,
        "score": None,
        "eligible": False,
        "confidence": "Dusuk veri",
        "missing": [],
    }


# =========================================================
# FORM PUANI
# =========================================================

def calculate_form_score(form):

    digits = re.findall(
        r"\d",
        clean_text(form)
    )

    if not digits:
        return None

    digits = digits[-6:]

    points = {
        "1": 100,
        "2": 80,
        "3": 60,
        "4": 45,
        "5": 35,
        "6": 25,
        "7": 15,
        "8": 5,
        "9": 0,
        "0": 0,
    }

    weights = list(
        range(1, len(digits) + 1)
    )

    total = 0
    weight_total = 0

    for digit, weight in zip(digits, weights):

        total += points.get(digit, 0) * weight
        weight_total += weight

    if weight_total == 0:
        return None

    return total / weight_total


# =========================================================
# KOSU PUANLAMA
# Form ve HP olmadan at siralamaya giremez.
# =========================================================

def calculate_race_scores(horses):

    hp_values = [
        h["hp"]
        for h in horses
        if h["hp"] is not None
    ]

    weight_values = [
        h["weight"]
        for h in horses
        if h["weight"] is not None
    ]

    hp_min = min(hp_values) if hp_values else None
    hp_max = max(hp_values) if hp_values else None

    weight_min = min(weight_values) if weight_values else None
    weight_max = max(weight_values) if weight_values else None

    for horse in horses:

        missing = []

        form_score = calculate_form_score(
            horse["form"]
        )

        hp = horse["hp"]
        weight = horse["weight"]

        if form_score is None:
            missing.append("Form")

        if hp is None:
            missing.append("HP")

        if weight is None:
            weight_score = None
            missing.append("Kilo")

        elif weight_max == weight_min:

            weight_score = 50.0

        else:

            weight_score = (
                (weight_max - weight) /
                (weight_max - weight_min)
            ) * 100

        if hp is None:

            hp_score = None

        elif hp_max == hp_min:

            hp_score = 50.0

        else:

            hp_score = (
                (hp - hp_min) /
                (hp_max - hp_min)
            ) * 100

        if form_score is None or hp_score is None:

            horse["score"] = None
            horse["eligible"] = False
            horse["confidence"] = "Siralamaya uygun degil"

        else:

            components = [
                (form_score, 0.55),
                (hp_score, 0.35),
            ]

            if weight_score is not None:
                components.append(
                    (weight_score, 0.10)
                )

            total_weight = sum(
                item[1]
                for item in components
            )

            score = sum(
                value * component_weight
                for value, component_weight in components
            ) / total_weight

            horse["score"] = round(score, 1)
            horse["eligible"] = True

            if weight_score is None:
                horse["confidence"] = "Kilo eksik"
            else:
                horse["confidence"] = "Normal"

        horse["form_score"] = (
            round(form_score, 1)
            if form_score is not None
            else None
        )

        horse["hp_score"] = (
            round(hp_score, 1)
            if hp_score is not None
            else None
        )

        horse["weight_score"] = (
            round(weight_score, 1)
            if weight_score is not None
            else None
        )

        horse["missing"] = missing

    horses.sort(
        key=lambda horse: (
            horse["eligible"],
            horse["score"] if horse["score"] is not None else -1
        ),
        reverse=True
    )

    return horses


# =========================================================
# TABLO VE KOSU AYRISTIRMA
# =========================================================

def is_header_row(row):

    texts = [
        normalize(cell.get("text", ""))
        for cell in row
    ]

    joined = " ".join(texts)

    return (
        ("at ismi" in joined or "at adi" in joined)
        and "kilo" in joined
        and "jokey" in joined
        and ("son 6" in joined or "son6" in joined)
    )


def parse_one_table(table):

    races = []
    current_horses = []
    columns = None

    for row in table:

        if is_header_row(row):

            if len(current_horses) >= 2:

                races.append(
                    calculate_race_scores(
                        current_horses
                    )
                )

            current_horses = []
            columns = get_column_map(row)
            continue

        if columns is None and len(row) >= 12:

            columns = {
                "points": 0,
                "agf": 1,
                "number": 2,
                "name": 3,
                "age": 4,
                "weight": 5,
                "jockey": 6,
                "start": 8,
                "form": 9,
                "hp": 10,
                "kgs": 11,
            }

        if columns is None:
            continue

        horse = parse_horse_row(
            row,
            columns
        )

        if horse:
            current_horses.append(horse)

    if len(current_horses) >= 2:

        races.append(
            calculate_race_scores(
                current_horses
            )
        )

    clean_races = []

    for race in races:

        unique = {}

        for horse in race:

            key = (
                horse["number"],
                normalize(horse["name"])
            )

            unique[key] = horse

        race = list(unique.values())

        if len(race) >= 2:
            clean_races.append(race)

    return clean_races


def parse_page_tables(page):

    parser = TableParser()
    parser.feed(page)
    parser.close()

    all_races = []

    for table in parser.tables:

        races = parse_one_table(table)

        all_races.extend(races)

    diagnostics = {
        "table_count": len(parser.tables),
        "row_count": sum(
            len(table)
            for table in parser.tables
        ),
        "race_count": len(all_races),
        "horse_count": sum(
            len(race)
            for race in all_races
        ),
    }

    return all_races, diagnostics


# =========================================================
# PROGRAM DURUMU
# =========================================================

def page_says_no_program(page):

    text = normalize(
        re.sub(r"<[^>]+>", " ", page)
    )

    phrases = [
        "bugun yaris yok",
        "bugun program yok",
        "yaris programi bulunamadi",
        "bu tarihte yaris yok",
        "program bulunmamaktadir",
    ]

    return any(
        phrase in text
        for phrase in phrases
    )


# =========================================================
# HIPODROM ANALIZI
# =========================================================

def analyze_track(track_name, slug, date_slug):

    url = f"{BASE_URL}/{slug}/{date_slug}"

    result = {
        "track": track_name,
        "status": "error",
        "races": [],
        "url": url,
        "error": "",
        "diagnostics": {},
    }

    try:

        page = fetch_page(url)

        if page_says_no_program(page):

            result["status"] = "no_program"
            return result

        races, diagnostics = parse_page_tables(page)

        result["diagnostics"] = diagnostics

        if races:

            result["status"] = "ok"
            result["races"] = races

            return result

        result["status"] = "unreadable"

        result["error"] = (
            f"Tablo: {diagnostics['table_count']} | "
            f"Satir: {diagnostics['row_count']}"
        )

        return result

    except requests.HTTPError as exc:

        status = (
            exc.response.status_code
            if exc.response is not None
            else 0
        )

        if status == 404:

            result["status"] = "not_found"
            result["error"] = "HTTP 404"

        else:

            result["status"] = "error"
            result["error"] = f"HTTP {status}"

        return result

    except requests.RequestException as exc:

        result["status"] = "error"
        result["error"] = str(exc)[:180]

        return result

    except Exception as exc:

        result["status"] = "error"
        result["error"] = str(exc)[:180]

        return result


# =========================================================
# RAPOR YARDIMCILARI
# =========================================================

def gap_label(gap):

    if gap >= 10:
        return "Belirgin puan farki"

    if gap >= 5:
        return "Orta puan farki"

    if gap >= 2:
        return "Yakin rakipler var"

    return "Cok yakin puanlama"


def format_ranked_horse(horse, rank, leader_score):

    gap = round(
        leader_score - horse["score"],
        1
    )

    hp = (
        str(int(horse["hp"]))
        if horse["hp"] is not None
        else "Veri yok"
    )

    weight = (
        f"{horse['weight']:g}"
        if horse["weight"] is not None
        else "-"
    )

    return "\n".join([
        f"{rank}) No {horse['number']} {horse['name']}",
        f"Puan: {horse['score']:.1f} | Liderden fark: {gap:.1f}",
        f"Jokey: {horse['jockey']}",
        f"HP: {hp} | Kilo: {weight}",
        f"Son 6: {horse['form'] or '-'}",
        f"Veri durumu: {horse['confidence']}",
    ])


def format_unranked_horse(horse):

    hp = (
        str(int(horse["hp"]))
        if horse["hp"] is not None
        else "Veri yok"
    )

    missing = (
        ", ".join(horse["missing"])
        if horse["missing"]
        else "Bilinmiyor"
    )

    return (
        f"No {horse['number']} {horse['name']} | "
        f"Jokey: {horse['jockey']} | "
        f"HP: {hp} | "
        f"Eksik veri: {missing}"
    )


def get_close_group(ranked):

    if not ranked:
        return []

    leader_score = ranked[0]["score"]

    return [
        horse for horse in ranked
        if leader_score - horse["score"] <= CLOSE_GAP
    ]


# =========================================================
# RAPOR
# =========================================================

def build_report(results, date_label):

    lines = [
        f"TJK AT YARISI ANALIZI v{VERSION}",
        f"Tarih: {date_label}",
        "Veri: Yapilandirilmis yaris tablolari",
        "Puanlar kazanma olasiligi degildir.",
        "Gercek bahis islemi yapilmaz.",
        "Puanlama: Form %55 | HP %35 | Kilo %10",
        "Form veya HP eksikse at puan siralamasina girmez.",
        "Jokey bilgisi gosterilir; performans puana dahil degildir.",
        f"Siralanan atlarda ilk {TOP_HORSES} gosterilir.",
        f"Lidere {CLOSE_GAP:.1f} puan yakin atlar yakin aday grubudur.",
        "Eksik verili atlar ayri listelenir.",
        "--------------------------",
        "",
    ]

    program_tracks = 0
    no_program_tracks = 0
    missing_tracks = 0
    unreadable_tracks = 0
    error_tracks = 0

    total_races = 0
    total_horses = 0
    ranked_horses = 0
    unranked_horses = 0
    close_group_count = 0

    for result in results:

        track = result["track"]
        status = result["status"]

        if status == "no_program":

            no_program_tracks += 1

            lines.extend([
                f"{track}: Program olmadigi sayfada acikca belirtiliyor.",
                "",
            ])

            continue

        if status == "not_found":

            missing_tracks += 1

            lines.extend([
                f"{track}: Sayfa bulunamadi (HTTP 404). Program durumu kesin degil.",
                "",
            ])

            continue

        if status == "unreadable":

            unreadable_tracks += 1

            lines.extend([
                f"{track}: Sayfa bulundu ancak veri okunamadi.",
                result.get("error", ""),
                "",
            ])

            continue

        if status == "error":

            error_tracks += 1

            lines.extend([
                f"{track}: Erisim hatasi - "
                f"{result.get('error', 'Bilinmeyen hata')}",
                "",
            ])

            continue

        if status != "ok":
            continue

        program_tracks += 1

        lines.extend([
            track.upper(),
            "",
        ])

        for race_index, horses in enumerate(
            result["races"],
            start=1
        ):

            total_races += 1
            total_horses += len(horses)

            ranked = [
                horse for horse in horses
                if horse["eligible"]
            ]

            unranked = [
                horse for horse in horses
                if not horse["eligible"]
            ]

            ranked_horses += len(ranked)
            unranked_horses += len(unranked)

            lines.append(
                f"{race_index}. Kosu | {len(horses)} at"
            )

            lines.append(
                f"Puan siralamasina uygun: {len(ranked)} | "
                f"Eksik verili: {len(unranked)}"
            )

            close_group = get_close_group(ranked)
            close_group_count += len(close_group)

            if ranked:

                leader_score = ranked[0]["score"]

                if len(ranked) >= 2:

                    gap = round(
                        ranked[0]["score"] -
                        ranked[1]["score"],
                        1
                    )

                    lines.append(
                        f"1.-2. puan farki: {gap:.1f} | "
                        f"{gap_label(gap)}"
                    )

                for rank, horse in enumerate(
                    ranked[:TOP_HORSES],
                    start=1
                ):

                    lines.append("")

                    lines.append(
                        format_ranked_horse(
                            horse,
                            rank,
                            leader_score
                        )
                    )

                if len(close_group) >= 2:

                    lines.extend([
                        "",
                        "YAKIN ADAY GRUBU",
                    ])

                    for horse in close_group:

                        difference = round(
                            leader_score - horse["score"],
                            1
                        )

                        lines.append(
                            f"No {horse['number']} {horse['name']} "
                            f"({horse['score']:.1f} puan, "
                            f"liderden {difference:.1f} puan geride)"
                        )

                elif len(close_group) == 1:

                    lines.extend([
                        "",
                        "Yakin aday grubu olusmadi; lider tek basina bu esigi karsiliyor.",
                    ])

            else:

                lines.append(
                    "Bu kosuda puan siralamasina uygun at bulunamadi."
                )

            if unranked:

                lines.extend([
                    "",
                    "EKSIK VERILI ATLAR - PUAN SIRALAMASINA ALINMADI",
                ])

                for horse in unranked:

                    lines.append(
                        format_unranked_horse(horse)
                    )

            lines.append("")

        lines.extend([
            "--------------------------",
            "",
        ])

    lines.extend([
        "OZET",
        f"Program bulunan hipodrom: {program_tracks}",
        f"Program olmadigi acikca belirtilen: {no_program_tracks}",
        f"Sayfasi bulunamayan: {missing_tracks}",
        f"Verisi okunamayan: {unreadable_tracks}",
        f"Erisim hatasi: {error_tracks}",
        f"Analiz edilen kosu: {total_races}",
        f"Analiz edilen at: {total_horses}",
        f"Puan siralamasina giren at: {ranked_horses}",
        f"Eksik veri nedeniyle siralanmayan at: {unranked_horses}",
        f"Yakin aday grubundaki at sayisi: {close_group_count}",
        "",
        "Not: Puanlar kazanma olasiligi veya kazanc garantisi degildir.",
        "Yakin aday grubu kesin sonuc veya bahis tavsiyesi degildir.",
        "Sistem gercek bahis islemi yapmaz.",
    ])

    return "\n".join(lines)


# =========================================================
# TELEGRAM
# =========================================================

def split_message(message, limit=3800):

    chunks = []
    current = ""

    for line in message.splitlines():

        candidate = current + line + "\n"

        if len(candidate) > limit and current:

            chunks.append(current.rstrip())
            current = line + "\n"

        else:

            current = candidate

    if current.strip():
        chunks.append(current.rstrip())

    return chunks


def send_telegram(message):

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:

        print(
            "Telegram bilgileri eksik. Rapor konsola yazildi."
        )

        return False

    url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}/sendMessage"
    )

    for chunk in split_message(message):

        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": chunk,
            "disable_web_page_preview": True,
        }

        try:

            response = requests.post(
                url,
                json=payload,
                timeout=25
            )

            response.raise_for_status()

            result = response.json()

            if not result.get("ok"):

                print(
                    "Telegram API hatasi:",
                    result
                )

                return False

        except Exception as exc:

            print(
                "Telegram gonderim hatasi:",
                exc
            )

            return False

        time.sleep(1)

    return True


# =========================================================
# DURUM DOSYASI
# =========================================================

def save_state(results, date_label):

    state = {
        "version": VERSION,
        "date": date_label,
        "updated_at": datetime.now(
            ZoneInfo("Europe/Istanbul")
        ).isoformat(),
        "tracks": [],
    }

    for result in results:

        track_data = {
            "track": result["track"],
            "status": result["status"],
            "races": [],
            "diagnostics": result.get(
                "diagnostics",
                {}
            ),
        }

        for race_index, horses in enumerate(
            result.get("races", []),
            start=1
        ):

            race_data = {
                "race": race_index,
                "horses": [],
            }

            ranked = [
                horse for horse in horses
                if horse["eligible"]
            ]

            close_group = get_close_group(ranked)

            close_numbers = {
                horse["number"]
                for horse in close_group
            }

            for horse in horses:

                race_data["horses"].append({
                    "number": horse["number"],
                    "name": horse["name"],
                    "jockey": horse["jockey"],
                    "score": horse["score"],
                    "eligible": horse["eligible"],
                    "close_group": (
                        horse["number"] in close_numbers
                    ),
                    "hp": horse["hp"],
                    "weight": horse["weight"],
                    "form": horse["form"],
                    "confidence": horse["confidence"],
                    "missing": horse["missing"],
                })

            track_data["races"].append(race_data)

        state["tracks"].append(track_data)

    temp_file = STATE_FILE + ".tmp"

    with open(
        temp_file,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temp_file, STATE_FILE)


# =========================================================
# ANA PROGRAM
# =========================================================

def main():

    date_slug, date_label = get_race_date()

    print("TJK ANALIZ v" + VERSION)
    print("Tarih:", date_label)
    print("Hipodrom sayisi:", len(TRACKS))
    print("Veri kaynagi:", BASE_URL)

    results = []

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {}

        for track_name, slug in TRACKS.items():

            future = executor.submit(
                analyze_track,
                track_name,
                slug,
                date_slug
            )

            futures[future] = track_name

        for future in as_completed(futures):

            track_name = futures[future]

            try:

                result = future.result()

            except Exception as exc:

                result = {
                    "track": track_name,
                    "status": "error",
                    "races": [],
                    "error": str(exc)[:180],
                    "diagnostics": {},
                }

            results.append(result)

            diagnostics = result.get(
                "diagnostics",
                {}
            )

            print(
                track_name,
                "| Durum:", result["status"],
                "| Tablo:", diagnostics.get("table_count", 0),
                "| Satir:", diagnostics.get("row_count", 0),
                "| Kosu:", len(result.get("races", [])),
                "| At:", sum(
                    len(race)
                    for race in result.get("races", [])
                )
            )

    order = list(TRACKS.keys())

    results.sort(
        key=lambda item: order.index(item["track"])
    )

    report = build_report(
        results,
        date_label
    )

    print("\n" + report)

    try:

        save_state(
            results,
            date_label
        )

        print(
            "\nDurum dosyasi kaydedildi:",
            STATE_FILE
        )

    except Exception as exc:

        print(
            "Durum kaydi hatasi:",
            exc
        )

    sent = send_telegram(report)

    if sent:
        print("Telegram raporu gonderildi.")
    else:
        print("Telegram raporu gonderilemedi.")


if __name__ == "__main__":
    main()
