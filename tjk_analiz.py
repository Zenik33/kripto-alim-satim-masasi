
import json
import os
import re
import time
import html
import urllib.request
import urllib.error
from datetime import datetime
from html.parser import HTMLParser
from concurrent.futures import ThreadPoolExecutor, as_completed

# =========================================================
# TJK AT YARISI ANALIZI v3.4
# TEK DOSYA - TELEGRAM RAPORU
# GERCEK BAHIS ISLEMI YAPMAZ
# =========================================================

VERSION = "3.4"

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

# Doğu illeri özellikle kapsam dışıdır.
# Diyarbakır, Elazığ ve Şanlıurfa eklenmemiştir.

TIMEOUT = 25
MAX_WORKERS = 7
TOP_HORSES = 3

STATE_FILE = "tjk_state.json"

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}

# =========================================================
# HTML TABLO OKUYUCU
# =========================================================

class TableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.current_table = None
        self.current_row = None
        self.current_cell = None
        self.in_cell = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()

        if tag == "table":
            self.current_table = []

        elif tag == "tr" and self.current_table is not None:
            self.current_row = []

        elif tag in ("td", "th") and self.current_row is not None:
            self.current_cell = []
            self.in_cell = True

    def handle_data(self, data):
        if self.in_cell and self.current_cell is not None:
            self.current_cell.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()

        if tag in ("td", "th") and self.in_cell:
            value = " ".join(self.current_cell or [])
            value = clean_text(value)
            self.current_row.append(value)
            self.current_cell = None
            self.in_cell = False

        elif tag == "tr" and self.current_row is not None:
            if self.current_table is not None and self.current_row:
                self.current_table.append(self.current_row)
            self.current_row = None

        elif tag == "table" and self.current_table is not None:
            if self.current_table:
                self.tables.append(self.current_table)
            self.current_table = None


def clean_text(value):
    value = html.unescape(str(value or ""))
    value = value.replace("\xa0", " ")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


# =========================================================
# GENEL YARDIMCILAR
# =========================================================

def normalize(value):
    value = clean_text(value).lower()
    replacements = {
        "ı": "i",
        "İ": "i",
        "ş": "s",
        "ğ": "g",
        "ü": "u",
        "ö": "o",
        "ç": "c",
    }
    for old, new in replacements.items():
        value = value.replace(old, new)
    return value


def find_column(headers, aliases):
    normalized_headers = [normalize(x) for x in headers]
    normalized_aliases = [normalize(x) for x in aliases]

    # Önce tam eşleşme
    for alias in normalized_aliases:
        for index, header in enumerate(normalized_headers):
            if header == alias:
                return index

    # Sonra uzun ve güvenli eşleşmeler
    for alias in normalized_aliases:
        if len(alias) < 4:
            continue
        for index, header in enumerate(normalized_headers):
            if alias in header:
                return index

    return None


def cell_value(row, index):
    if index is None or index < 0 or index >= len(row):
        return ""
    return clean_text(row[index])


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
# AT ISMI TEMIZLEME
# =========================================================

GEAR_PHRASES = [
    "kapali gozluk",
    "dil bagi",
    "starta kadar",
    "kulaklik",
    "burun bandi",
    "onden giris",
    "oncelikli start",
    "tercihli start",
    "son kosusunda",
]

def clean_horse_name(raw):
    """
    At ismi hücresinde aksesuar ve orijin bilgileri
    bitişik gelebiliyor. Bilinen aksesuar başlangıcından
    sonrasını kaldırır.
    """
    value = clean_text(raw)
    if not value:
        return ""

    # Ekipman açıklamalarının başladığı noktayı bul.
    normalized = normalize(value)
    cut_positions = []

    for phrase in GEAR_PHRASES:
        pos = normalized.find(phrase)
        if pos >= 0:
            cut_positions.append(pos)

    if cut_positions:
        value = value[:min(cut_positions)]

    # Bitişik ekipman kısaltmaları
    value = re.sub(
        r"(?:KG|DB|SKG|SK|KDB|GKR|KUL)$",
        "",
        value,
        flags=re.IGNORECASE
    )

    # Pedigri bilgisi bazen ekipman olmadan da eklenebilir.
    pedigree_pattern = re.compile(
        r"\b(?:USA|GB|IRE|AUS|FR|GER|JPN|NZ|ITY|ARG|BRZ)\s*[-–]",
        re.IGNORECASE
    )
    pedigree_match = pedigree_pattern.search(value)
    if pedigree_match:
        value = value[:pedigree_match.start()]

    # Son temizleme
    value = re.sub(r"\s+", " ", value).strip()
    value = re.sub(r"[\s\-–]+$", "", value)

    # Hücre başındaki at numarasını silme.
    value = re.sub(r"^\d+\s+", "", value)

    return value.strip()


# =========================================================
# FORM PUANI
# =========================================================

def form_score(form):
    """
    Son 6 yarış verisi.
    Sağdaki karakter en yakın yarış kabul edilir.
    Veri yoksa nötr puan kullanılır.
    """
    digits = re.findall(r"\d", clean_text(form))

    if not digits:
        return 50.0

    values = {
        "1": 10.0,
        "2": 8.0,
        "3": 6.0,
        "4": 4.5,
        "5": 3.5,
        "6": 2.5,
        "7": 1.5,
        "8": 0.5,
        "9": 0.0,
        "0": 0.0,
    }

    # Son yarışa daha fazla ağırlık ver.
    digits = digits[-6:]
    weights = list(range(1, len(digits) + 1))

    total = 0.0
    weight_total = 0.0

    for digit, weight in zip(digits, weights):
        total += values.get(digit, 0.0) * weight
        weight_total += weight

    if weight_total == 0:
        return 50.0

    return (total / weight_total) * 10.0


# =========================================================
# PUANLAMA
# =========================================================

def calculate_scores(horses):
    """
    Form: %55
    Handikap puanı: %35
    Kilo avantajı: %10

    Jokey adı raporda gösterilir.
    Jokey başarı istatistiği bulunmadığı için
    puana sahte bir jokey katsayısı eklenmez.
    """

    hp_values = [
        h["hp"] for h in horses
        if h["hp"] is not None
    ]

    weight_values = [
        h["weight"] for h in horses
        if h["weight"] is not None
    ]

    hp_min = min(hp_values) if hp_values else 0
    hp_max = max(hp_values) if hp_values else 100

    weight_min = min(weight_values) if weight_values else 50
    weight_max = max(weight_values) if weight_values else 65

    for horse in horses:
        f_score = form_score(horse["form"])

        if horse["hp"] is not None:
            if hp_max == hp_min:
                hp_score = 50.0
            else:
                hp_score = (
                    (horse["hp"] - hp_min) /
                    (hp_max - hp_min)
                ) * 100.0
        else:
            hp_score = 50.0

        if horse["weight"] is not None:
            if weight_max == weight_min:
                kilo_score = 50.0
            else:
                kilo_score = (
                    (weight_max - horse["weight"]) /
                    (weight_max - weight_min)
                ) * 100.0
        else:
            kilo_score = 50.0

        score = (
            f_score * 0.55 +
            hp_score * 0.35 +
            kilo_score * 0.10
        )

        horse["form_score"] = round(f_score, 1)
        horse["hp_score"] = round(hp_score, 1)
        horse["weight_score"] = round(kilo_score, 1)
        horse["score"] = round(score, 1)

    horses.sort(
        key=lambda x: x.get("score", 0),
        reverse=True
    )

    return horses


# =========================================================
# TABLO ANALİZİ
# =========================================================

def is_header_row(row):
    joined = normalize(" ".join(row))

    has_name = (
        "at ismi" in joined or
        "at adi" in joined or
        "isim" in joined
    )

    has_weight = "kilo" in joined
    has_jockey = "jokey" in joined
    has_form = "son 6" in joined or "son6" in joined

    return has_name and has_weight and has_jockey and has_form


def parse_race_table(table):
    header_index = None

    for i, row in enumerate(table):
        if is_header_row(row):
            header_index = i
            break

    if header_index is None:
        return None

    headers = table[header_index]

    columns = {
        "number": find_column(headers, ["No", "At No"]),
        "name": find_column(headers, ["At İsmi", "At Adı", "İsim"]),
        "age": find_column(headers, ["Yaş"]),
        "weight": find_column(headers, ["Kilo"]),
        "jockey": find_column(headers, ["Jokey"]),
        "form": find_column(headers, ["Son 6", "Son6"]),
        "hp": find_column(headers, ["Hnd", "HP", "Handikap"]),
        "source_points": find_column(headers, ["Puan"]),
        "agf": find_column(headers, ["AGF"]),
        "start": find_column(headers, ["St", "Start"]),
        "kgs": find_column(headers, ["KGS"]),
    }

    if (
        columns["name"] is None or
        columns["weight"] is None or
        columns["jockey"] is None
    ):
        return None

    horses = []

    for row in table[header_index + 1:]:
        if len(row) <= max(
            columns["name"],
            columns["weight"],
            columns["jockey"]
        ):
            continue

        raw_name = cell_value(row, columns["name"])
        name = clean_horse_name(raw_name)

        if not name or len(name) < 2:
            continue

        # Başlık ve bahis açıklaması satırlarını atla.
        if normalize(name) in ("at ismi", "ganyan", "ikili"):
            continue

        number = parse_number(cell_value(row, columns["number"]))
        weight = parse_number(cell_value(row, columns["weight"]))
        hp = parse_number(cell_value(row, columns["hp"]))

        form = cell_value(row, columns["form"])
        jockey = cell_value(row, columns["jockey"])
        age = cell_value(row, columns["age"])
        start = cell_value(row, columns["start"])
        kgs = cell_value(row, columns["kgs"])
        agf = cell_value(row, columns["agf"])

        # En azından kilo ve jokey bilgisi bulunmalı.
        if weight is None or not jockey:
            continue

        # Jokey hücresindeki kısaltma ve tam isim korunur.
        horses.append({
            "number": int(number) if number is not None else None,
            "name": name,
            "age": age,
            "weight": weight,
            "jockey": jockey,
            "form": form,
            "hp": hp,
            "start": start,
            "kgs": kgs,
            "agf": agf,
            "score": 0.0,
        })

    # Aynı at satırının tekrarını engelle.
    unique = {}
    for horse in horses:
        key = (
            horse["number"],
            normalize(horse["name"])
        )
        unique[key] = horse

    horses = list(unique.values())

    if len(horses) < 2:
        return None

    return calculate_scores(horses)


def parse_track_tables(tables):
    races = []

    for table in tables:
        horses = parse_race_table(table)
        if horses:
            races.append(horses)

    return races


# =========================================================
# TARİH VE SAYFA ERİŞİMİ
# =========================================================

def date_slug():
    now = datetime.now()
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
    return f"{now.day}-{months[now.month]}-{now.year}"


def fetch_page(url):
    request = urllib.request.Request(
        url,
        headers=HEADERS
    )

    with urllib.request.urlopen(
        request,
        timeout=TIMEOUT
    ) as response:
        content = response.read()

    # Türkçe karakterler için UTF-8
    return content.decode("utf-8", errors="replace")


def detect_no_program(page):
    text = normalize(page)

    phrases = [
        "bugun yaris yok",
        "bugun yaris bulunmuyor",
        "bugun program yok",
        "yaris programi bulunamadi",
        "bu tarihte yaris yok",
    ]

    return any(phrase in text for phrase in phrases)


# =========================================================
# HİPODROM VERİSİ
# =========================================================

def analyze_track(track_name, slug, date_text):
    url = f"{BASE_URL}/{slug}/{date_text}"

    result = {
        "track": track_name,
        "status": "error",
        "races": [],
        "url": url,
        "error": "",
    }

    try:
        page = fetch_page(url)

        if detect_no_program(page):
            result["status"] = "no_program"
            return result

        parser = TableParser()
        parser.feed(page)

        races = parse_track_tables(parser.tables)

        if races:
            result["status"] = "ok"
            result["races"] = races
            return result

        # Sayfa mevcut ama program tablosu bulunamadı.
        result["status"] = "unreadable"
        result["error"] = "Sayfa açıldı ancak yarış tablosu ayrıştırılamadı."
        return result

    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            result["status"] = "no_program"
            result["error"] = "Bu tarih için program sayfası bulunamadı."
        else:
            result["status"] = "error"
            result["error"] = f"HTTP {exc.code}"
        return result

    except Exception as exc:
        result["status"] = "error"
        result["error"] = str(exc)[:180]
        return result


# =========================================================
# RAPOR
# =========================================================

def gap_label(gap):
    if gap >= 8:
        return "Belirgin puan farki"
    if gap >= 3:
        return "Orta duzey puan farki"
    return "Yakin puanlama"


def format_horse(horse, rank, leader_score):
    gap = round(leader_score - horse["score"], 1)

    number = (
        str(horse["number"])
        if horse["number"] is not None
        else "?"
    )

    hp = (
        str(int(horse["hp"]))
        if horse["hp"] is not None
        else "-"
    )

    weight = (
        str(horse["weight"]).rstrip("0").rstrip(".")
        if horse["weight"] is not None
        else "-"
    )

    lines = [
        f"{rank}) No {number} {horse['name']}",
        f"Puan: {horse['score']:.1f} | Liderden fark: {gap:.1f}",
        f"Jokey: {horse['jockey']}",
        f"HP: {hp} | Kilo: {weight}",
        f"Son 6: {horse['form'] or '-'}",
    ]

    return "\n".join(lines)


def build_report(results, date_label):
    lines = [
        f"TJK AT YARISI ANALIZI v{VERSION}",
        f"Tarih: {date_label}",
        "Veri: Yapilandirilmis yaris tablolari",
        "Puanlar kazanma olasiligi degildir.",
        "Gercek bahis islemi yapilmaz.",
        "Puanlama: Form %55 | HP %35 | Kilo %10",
        "Jokey bilgisi gosterilir; istatistik bulunmadigindan puana eklenmez.",
        "--------------------------",
        "",
    ]

    total_races = 0
    total_horses = 0
    program_tracks = 0
    no_program_tracks = 0
    unreadable_tracks = 0
    error_tracks = 0

    for result in results:
        track = result["track"]
        status = result["status"]

        if status == "no_program":
            no_program_tracks += 1
            lines.append(f"{track}: Bugun program yok.")
            lines.append("")
            continue

        if status == "unreadable":
            unreadable_tracks += 1
            lines.append(f"{track}: Program sayfasi bulundu, veri okunamadi.")
            lines.append("")
            continue

        if status == "error":
            error_tracks += 1
            detail = result.get("error") or "Erisim hatasi"
            lines.append(f"{track}: Veri kaynagina erisilemedi ({detail}).")
            lines.append("")
            continue

        if status != "ok":
            lines.append(f"{track}: Veri durumu belirlenemedi.")
            lines.append("")
            continue

        program_tracks += 1
        lines.append(track.upper())
        lines.append("")

        for race_index, horses in enumerate(result["races"], start=1):
            total_races += 1
            total_horses += len(horses)

            lines.append(
                f"{race_index}. Kosu | {len(horses)} at"
            )

            if len(horses) >= 2:
                first_gap = round(
                    horses[0]["score"] - horses[1]["score"],
                    1
                )
                lines.append(
                    f"1.-2. puan farki: {first_gap:.1f} | "
                    f"{gap_label(first_gap)}"
                )

            leader_score = horses[0]["score"]

            for rank, horse in enumerate(
                horses[:TOP_HORSES],
                start=1
            ):
                lines.append("")
                lines.append(
                    format_horse(
                        horse,
                        rank,
                        leader_score
                    )
                )

            lines.append("")

        lines.append("--------------------------")
        lines.append("")

    lines.extend([
        "OZET",
        f"Program bulunan hipodrom: {program_tracks}",
        f"Program olmayan hipodrom: {no_program_tracks}",
        f"Verisi okunamayan hipodrom: {unreadable_tracks}",
        f"Erisim hatasi olan hipodrom: {error_tracks}",
        f"Analiz edilen kosu: {total_races}",
        f"Analiz edilen at: {total_horses}",
        "",
        "Not: Bu sistem bahis veya kazanc garantisi vermez.",
        "Puanlar gecmis form, HP ve kilo verilerinden uretilir.",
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
        print("Telegram bilgileri eksik. Rapor konsola yazildi.")
        return False

    url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}/sendMessage"
    )

    chunks = split_message(message)

    for chunk in chunks:
        payload = json.dumps({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": chunk,
            "disable_web_page_preview": True,
        }).encode("utf-8")

        request = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json"
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=20
            ) as response:
                result = json.loads(
                    response.read().decode("utf-8")
                )

            if not result.get("ok"):
                print("Telegram mesaj hatasi:", result)
                return False

        except Exception as exc:
            print("Telegram gonderim hatasi:", exc)
            return False

        time.sleep(1)

    return True


# =========================================================
# DURUM KAYDI
# =========================================================

def save_state(results, date_label):
    state = {
        "version": VERSION,
        "date": date_label,
        "updated_at": datetime.now().isoformat(),
        "tracks": [],
    }

    for result in results:
        track_data = {
            "track": result["track"],
            "status": result["status"],
            "races": [],
        }

        for race_index, horses in enumerate(
            result.get("races", []),
            start=1
        ):
            race_data = {
                "race": race_index,
                "horses": [],
            }

            for horse in horses:
                race_data["horses"].append({
                    "number": horse["number"],
                    "name": horse["name"],
                    "jockey": horse["jockey"],
                    "score": horse["score"],
                    "hp": horse["hp"],
                    "weight": horse["weight"],
                    "form": horse["form"],
                })

            track_data["races"].append(race_data)

        state["tracks"].append(track_data)

    temp_file = STATE_FILE + ".tmp"

    with open(temp_file, "w", encoding="utf-8") as file:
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
    now = datetime.now()
    date_label = now.strftime("%d.%m.%Y")
    date_text = date_slug()

    print(f"TJK ANALIZ v{VERSION}")
    print("Tarih:", date_label)
    print("Hipodrom sayisi:", len(TRACKS))

    results = []

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {
            executor.submit(
                analyze_track,
                track_name,
                slug,
                date_text
            ): track_name
            for track_name, slug in TRACKS.items()
        }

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
                }

            results.append(result)

    # Rapor sırasını sabit tut.
    order = list(TRACKS.keys())
    results.sort(
        key=lambda x: order.index(x["track"])
    )

    report = build_report(results, date_label)

    print("\n" + report)

    try:
        save_state(results, date_label)
        print("\nDurum dosyasi kaydedildi:", STATE_FILE)
    except Exception as exc:
        print("Durum dosyasi kaydedilemedi:", exc)

    sent = send_telegram(report)

    if sent:
        print("Telegram raporu gonderildi.")
    else:
        print("Telegram raporu gonderilemedi.")


if __name__ == "__main__":
    main()
