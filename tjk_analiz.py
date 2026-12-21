
import os
import re
import json
import time
import html
import urllib.request
import urllib.error
from datetime import datetime
from zoneinfo import ZoneInfo
from html.parser import HTMLParser
from concurrent.futures import ThreadPoolExecutor, as_completed

# =========================================================
# TJK AT YARISI ANALIZI v3.5
# Baştan düzenlenmiş veri okuyucu
# GERCEK BAHIS ISLEMI YAPMAZ
# =========================================================

VERSION = "3.5"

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

# Kapsam dışı:
# Diyarbakır, Elazığ, Şanlıurfa

TIMEOUT = 30
MAX_WORKERS = 7
TOP_HORSES = 3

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
    "Connection": "keep-alive",
}

# =========================================================
# METIN TEMIZLEME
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
# HTML SATIR OKUYUCU
# =========================================================

class RaceHTMLParser(HTMLParser):

    def __init__(self):
        super().__init__()

        self.rows = []

        self.in_row = False
        self.in_cell = False
        self.in_anchor = False

        self.current_row = []
        self.current_cell_text = []
        self.current_cell_links = []

        self.current_anchor_text = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()

        if tag == "tr":
            self.in_row = True
            self.current_row = []

        elif tag in ("td", "th") and self.in_row:
            self.in_cell = True
            self.current_cell_text = []
            self.current_cell_links = []

        elif tag == "a" and self.in_cell:
            self.in_anchor = True
            self.current_anchor_text = []

    def handle_data(self, data):
        if self.in_cell:
            self.current_cell_text.append(data)

        if self.in_anchor:
            self.current_anchor_text.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()

        if tag == "a" and self.in_anchor:
            anchor_text = clean_text(
                " ".join(self.current_anchor_text)
            )

            if anchor_text:
                self.current_cell_links.append(anchor_text)

            self.in_anchor = False
            self.current_anchor_text = []

        elif tag in ("td", "th") and self.in_cell:
            cell = {
                "text": clean_text(
                    " ".join(self.current_cell_text)
                ),
                "links": list(self.current_cell_links),
            }

            self.current_row.append(cell)

            self.in_cell = False
            self.current_cell_text = []
            self.current_cell_links = []

        elif tag == "tr" and self.in_row:
            if self.current_row:
                self.rows.append(self.current_row)

            self.in_row = False
            self.current_row = []


# =========================================================
# TARİH
# =========================================================

def get_race_date():
    """
    GitHub Actions UTC saatinden kaynaklanabilecek
    tarih kaymasını önlemek için Türkiye saati kullanılır.

    İstenirse GitHub Secret yerine workflow env bölümüne
    TJK_DATE=2026-12-21 tanımlanarak tarih sabitlenebilir.
    """

    manual_date = os.getenv("TJK_DATE", "").strip()

    if manual_date:
        try:
            dt = datetime.strptime(
                manual_date,
                "%Y-%m-%d"
            )
        except ValueError:
            raise ValueError(
                "TJK_DATE biçimi YYYY-MM-DD olmalıdır."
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

    slug = (
        f"{dt.day}-{months[dt.month]}-{dt.year}"
    )

    label = dt.strftime("%d.%m.%Y")

    return slug, label


# =========================================================
# SAYFA İNDİRME
# =========================================================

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

        charset = response.headers.get_content_charset()

    if charset:
        try:
            return content.decode(charset, errors="replace")
        except Exception:
            pass

    for encoding in ("utf-8", "windows-1254", "iso-8859-9"):
        try:
            return content.decode(encoding)
        except Exception:
            continue

    return content.decode("utf-8", errors="replace")


# =========================================================
# AT ISMI AYRIŞTIRMA
# =========================================================

GEAR_MARKERS = [
    "kapali gozluk",
    "dil bagi",
    "starta kadar",
    "kulaklik",
    "burun bandi",
    "onden giris",
    "son kosusunda",
    "tercihli start",
]


def clean_horse_name(raw, links=None):

    links = links or []

    # Sayfadaki at adı bağlantısı varsa en güvenilir
    # isim kaynağı olarak ilk bağlantıyı kullan.
    if links:
        name = clean_text(links[0])

        if name and len(name) >= 2:
            return name.strip()

    value = clean_text(raw)

    if not value:
        return ""

    normalized = normalize(value)

    positions = []

    for marker in GEAR_MARKERS:
        pos = normalized.find(marker)

        if pos >= 0:
            positions.append(pos)

    if positions:
        value = value[:min(positions)]

    # Orijin bilgisinin başlangıcını yakala.
    pedigree = re.search(
        r"\b(?:USA|GB|IRE|AUS|FR|GER|JPN|NZ|ITY|ARG|BRZ)\s*[-–]",
        value,
        re.IGNORECASE
    )

    if pedigree:
        value = value[:pedigree.start()]

    value = re.sub(r"\s+", " ", value).strip()

    # At isminin sonuna bitişik gelen ekipman kısaltmaları.
    value = re.sub(
        r"(?:KG|DB|SKG|SK|BB)$",
        "",
        value,
        flags=re.IGNORECASE
    )

    value = re.sub(r"^\d+\s+", "", value)
    value = re.sub(r"[\s\-–]+$", "", value)

    return value.strip()


# =========================================================
# FORM PUANI
# =========================================================

def calculate_form_score(form):

    digits = re.findall(r"\d", clean_text(form))

    if not digits:
        return 50.0

    # Son 6 yarıştan en yakın yarış sağ taraftadır.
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

    weights = list(range(1, len(digits) + 1))

    total = 0
    weight_total = 0

    for digit, weight in zip(digits, weights):
        total += points.get(digit, 0) * weight
        weight_total += weight

    if not weight_total:
        return 50.0

    return total / weight_total


# =========================================================
# TABLO SATIRI TANIMA
# =========================================================

def row_texts(row):
    return [
        clean_text(cell.get("text", ""))
        for cell in row
    ]


def is_header_row(row):

    texts = [normalize(x) for x in row_texts(row)]
    joined = " ".join(texts)

    return (
        "at ismi" in joined
        and "kilo" in joined
        and "jokey" in joined
        and ("son 6" in joined or "son6" in joined)
    )


def is_number_cell(value):
    value = clean_text(value)
    return bool(re.fullmatch(r"\d{1,2}", value))


def parse_horse_row(row):

    cells = row_texts(row)

    # Beklenen sıra:
    # 0 Puan
    # 1 AGF
    # 2 No
    # 3 At İsmi
    # 4 Yaş
    # 5 Kilo
    # 6 Jokey
    # 7 Sahip/Antrenör
    # 8 Start
    # 9 Son 6
    # 10 Hnd
    # 11 KGS

    if len(cells) < 12:
        return None

    number_text = cells[2]

    if not is_number_cell(number_text):
        return None

    number = int(number_text)

    if number < 1 or number > 30:
        return None

    raw_name = cells[3]
    links = row[3].get("links", [])

    name = clean_horse_name(raw_name, links)

    if not name or len(name) < 2:
        return None

    weight = parse_number(cells[5])
    hp = parse_number(cells[10])

    jockey = clean_text(cells[6])
    form = clean_text(cells[9])

    if weight is None or not jockey:
        return None

    if weight < 35 or weight > 90:
        return None

    return {
        "number": number,
        "name": name,
        "age": cells[4],
        "weight": weight,
        "jockey": jockey,
        "form": form,
        "hp": hp,
        "start": cells[8],
        "agf": cells[1],
        "kgs": cells[11],
        "score": 0.0,
    }


# =========================================================
# PUANLAMA
# =========================================================

def calculate_race_scores(horses):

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

        form_score = calculate_form_score(
            horse["form"]
        )

        if horse["hp"] is None:
            hp_score = 50.0

        elif hp_max == hp_min:
            hp_score = 50.0

        else:
            hp_score = (
                (horse["hp"] - hp_min) /
                (hp_max - hp_min)
            ) * 100

        if horse["weight"] is None:
            weight_score = 50.0

        elif weight_max == weight_min:
            weight_score = 50.0

        else:
            weight_score = (
                (weight_max - horse["weight"]) /
                (weight_max - weight_min)
            ) * 100

        score = (
            form_score * 0.55
            + hp_score * 0.35
            + weight_score * 0.10
        )

        horse["form_score"] = round(form_score, 1)
        horse["hp_score"] = round(hp_score, 1)
        horse["weight_score"] = round(weight_score, 1)
        horse["score"] = round(score, 1)

    horses.sort(
        key=lambda h: h["score"],
        reverse=True
    )

    return horses


# =========================================================
# TÜM KOŞULARI AYRIŞTIR
# =========================================================

def parse_races(page):

    parser = RaceHTMLParser()
    parser.feed(page)

    races = []
    current_race = None
    header_found = False

    for row in parser.rows:

        if is_header_row(row):

            if current_race and len(current_race) >= 2:
                races.append(
                    calculate_race_scores(current_race)
                )

            current_race = []
            header_found = True
            continue

        if not header_found or current_race is None:
            continue

        horse = parse_horse_row(row)

        if horse:
            current_race.append(horse)

    if current_race and len(current_race) >= 2:
        races.append(
            calculate_race_scores(current_race)
        )

    # Aynı koşunun tekrar işlenmesini engelle.
    unique_races = []
    seen = set()

    for race in races:
        key = tuple(
            (h["number"], normalize(h["name"]))
            for h in race
        )

        if key in seen:
            continue

        seen.add(key)
        unique_races.append(race)

    return unique_races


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


def analyze_track(track_name, slug, date_slug):

    url = f"{BASE_URL}/{slug}/{date_slug}"

    result = {
        "track": track_name,
        "status": "error",
        "races": [],
        "url": url,
        "error": "",
    }

    try:
        page = fetch_page(url)

        if page_says_no_program(page):
            result["status"] = "no_program"
            return result

        races = parse_races(page)

        if races:
            result["status"] = "ok"
            result["races"] = races
            return result

        result["status"] = "unreadable"
        result["error"] = (
            "Sayfa açıldı ancak yarış satırları bulunamadı."
        )

        return result

    except urllib.error.HTTPError as exc:

        if exc.code == 404:
            result["status"] = "not_found"
            result["error"] = (
                "Sayfa bulunamadı; program olmayabilir "
                "veya kaynak adresi değişmiş olabilir."
            )
        else:
            result["status"] = "error"
            result["error"] = f"HTTP {exc.code}"

        return result

    except Exception as exc:

        result["status"] = "error"
        result["error"] = str(exc)[:180]

        return result


# =========================================================
# RAPOR METNİ
# =========================================================

def gap_label(gap):

    if gap >= 8:
        return "Belirgin puan farki"

    if gap >= 3:
        return "Orta duzey puan farki"

    return "Yakin puanlama"


def format_horse(horse, rank, leader_score):

    gap = round(
        leader_score - horse["score"],
        1
    )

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
        f"{horse['weight']:g}"
        if horse["weight"] is not None
        else "-"
    )

    return "\n".join([
        f"{rank}) No {number} {horse['name']}",
        f"Puan: {horse['score']:.1f} | Liderden fark: {gap:.1f}",
        f"Jokey: {horse['jockey']}",
        f"HP: {hp} | Kilo: {weight}",
        f"Son 6: {horse['form'] or '-'}",
    ])


def build_report(results, date_label):

    lines = [
        f"TJK AT YARISI ANALIZI v{VERSION}",
        f"Tarih: {date_label}",
        "Veri: Yapilandirilmis yaris tablolari",
        "Puanlar kazanma olasiligi degildir.",
        "Gercek bahis islemi yapilmaz.",
        "Puanlama: Form %55 | HP %35 | Kilo %10",
        "Jokey bilgisi gosterilir; istatistik puana eklenmez.",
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

    for result in results:

        track = result["track"]
        status = result["status"]

        if status == "no_program":

            no_program_tracks += 1
            lines.append(
                f"{track}: Bugun program yok."
            )
            lines.append("")
            continue

        if status == "not_found":

            missing_tracks += 1
            lines.append(
                f"{track}: Program sayfasi bulunamadi."
            )
            lines.append("")
            continue

        if status == "unreadable":

            unreadable_tracks += 1
            lines.append(
                f"{track}: Sayfa bulundu ancak veri okunamadi."
            )
            lines.append("")
            continue

        if status == "error":

            error_tracks += 1
            lines.append(
                f"{track}: Erisim hatasi - "
                f"{result.get('error', 'Bilinmeyen hata')}"
            )
            lines.append("")
            continue

        if status != "ok":
            continue

        program_tracks += 1

        lines.append(track.upper())
        lines.append("")

        for race_index, horses in enumerate(
            result["races"],
            start=1
        ):

            total_races += 1
            total_horses += len(horses)

            lines.append(
                f"{race_index}. Kosu | {len(horses)} at"
            )

            if len(horses) >= 2:

                gap = round(
                    horses[0]["score"] -
                    horses[1]["score"],
                    1
                )

                lines.append(
                    f"1.-2. puan farki: {gap:.1f} | "
                    f"{gap_label(gap)}"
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
        f"Sayfasi bulunamayan hipodrom: {missing_tracks}",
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
# TELEGRAM MESAJ GÖNDERME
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
            "Telegram bilgileri eksik. "
            "Rapor konsola yazildi."
        )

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
                timeout=25
            ) as response:

                result = json.loads(
                    response.read().decode("utf-8")
                )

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
    print("Hipodrom:", len(TRACKS))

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
                }

            results.append(result)

            print(
                track_name,
                "=>",
                result["status"],
                "Kosular:",
                len(result.get("races", []))
            )

    # Sabit hipodrom sırası
    order = list(TRACKS.keys())

    results.sort(
        key=lambda x: order.index(x["track"])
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
