
import os
import re
import json
import hashlib
import requests
import fitz
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import quote

VERSION = "2.0"
STATE_FILE = "tjk_state.json"
BASE_URL = "https://medya-cdn.tjk.org/resmiprogram"

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

TR = ZoneInfo("Europe/Istanbul")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
}

TRACKS = [
    "Adana",
    "Ankara",
    "Antalya",
    "Bursa",
    "Diyarbakır",
    "Elazığ",
    "İstanbul",
    "İzmir",
    "Kocaeli",
    "Şanlıurfa"
]

POINTS = {
    "1": 100,
    "2": 85,
    "3": 72,
    "4": 60,
    "5": 48,
    "6": 36,
    "7": 24,
    "8": 12,
    "9": 5,
    "0": 0
}


def now():
    return datetime.now(TR)


def telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram token veya chat ID eksik.")
        return False

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    try:
        response = requests.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=25
        )
        response.raise_for_status()
        return True
    except Exception as error:
        print("Telegram gönderim hatası:", error)
        return False


def send_long_message(message):
    limit = 3800
    parts = []

    while len(message) > limit:
        cut = message.rfind("\n", 0, limit)
        if cut < 100:
            cut = limit
        parts.append(message[:cut])
        message = message[cut:].lstrip()

    if message:
        parts.append(message)

    success = True

    for part in parts:
        if not telegram(part):
            success = False
            break

    return success


def load_state():
    if not os.path.exists(STATE_FILE):
        return {
            "sent": [],
            "predictions": {}
        }

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)

        data.setdefault("sent", [])
        data.setdefault("predictions", {})
        return data

    except Exception:
        return {
            "sent": [],
            "predictions": {}
        }


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )


def clean(value):
    return re.sub(
        r"\s+",
        " ",
        str(value or "")
    ).strip()


def normalized(value):
    value = clean(value).upper()

    replacements = {
        "İ": "I",
        "Ş": "S",
        "Ğ": "G",
        "Ü": "U",
        "Ö": "O",
        "Ç": "C"
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    return value


def parse_number(value):
    value = clean(value).replace(",", ".")

    if not value or value in ["-", "—", "–"]:
        return None

    match = re.search(r"\d+(?:\.\d+)?", value)

    if not match:
        return None

    try:
        return float(match.group())
    except ValueError:
        return None


def get_pdf_url(track, race_date):
    date_folder = race_date.strftime("%Y%m%d")
    filename = (
        f"{date_folder}-resmi-program-{track}.pdf"
    )

    return (
        f"{BASE_URL}/"
        f"{race_date.year}/"
        f"{quote(filename, safe='-_.')}"
    )


def download_pdf(track, race_date):
    url = get_pdf_url(track, race_date)

    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=35
        )

        if response.status_code != 200:
            print(
                f"{track}: PDF bulunamadı "
                f"(HTTP {response.status_code})"
            )
            return None

        content = response.content

        if not content.startswith(b"%PDF"):
            print(f"{track}: Gelen dosya PDF değil.")
            return None

        print(f"{track}: PDF indirildi.")
        return content, url

    except Exception as error:
        print(f"{track}: İndirme hatası: {error}")
        return None


def find_column(headers, words):
    for index, header in enumerate(headers):
        h = normalized(header)

        if any(word in h for word in words):
            return index

    return None


def get_cell(row, index):
    if index is None or index >= len(row):
        return ""

    return clean(row[index])


def get_form_score(form):
    form = clean(form)

    digits = re.findall(r"\d", form)

    if not digits:
        return None

    digits = digits[-6:]

    scores = [
        POINTS.get(digit, 0)
        for digit in digits
    ]

    return sum(scores) / len(scores)


def get_horse_score(handicap, form):
    hp_score = None
    recent_score = get_form_score(form)

    if handicap is not None:
        hp_score = min(max(handicap, 0), 100)

    if hp_score is not None and recent_score is not None:
        score = hp_score * 0.40 + recent_score * 0.60
        basis = "HP %40 + son yarışlar %60"

    elif recent_score is not None:
        score = recent_score
        basis = "Yalnızca son yarışlar"

    elif hp_score is not None:
        score = hp_score
        basis = "Yalnızca handikap puanı"

    else:
        return None, "Yeterli veri yok"

    return round(score, 1), basis


def race_name_from_text(text, fallback):
    match = re.search(
        r"(\d+)\s*\.?\s*KOŞU\s*[-—]?\s*([0-9:.]+)?",
        normalized(text)
    )

    if match:
        number = match.group(1)
        hour = match.group(2) or ""
        return f"{number}. Koşu {hour}".strip()

    return fallback


def extract_races(pdf_bytes, track):
    races = []

    try:
        document = fitz.open(
            stream=pdf_bytes,
            filetype="pdf"
        )
    except Exception as error:
        print(f"{track}: PDF açılamadı: {error}")
        return races

    table_counter = 0

    for page_number, page in enumerate(document):
        page_text = page.get_text("text")
        current_race = race_name_from_text(
            page_text,
            f"{track} - Sayfa {page_number + 1}"
        )

        try:
            finder = page.find_tables()
            tables = finder.tables
        except Exception as error:
            print(
                f"{track}: Tablo okunamadı "
                f"(sayfa {page_number + 1}): {error}"
            )
            continue

        for table in tables:
            try:
                rows = table.extract()
            except Exception:
                continue

            if not rows or len(rows) < 2:
                continue

            header_index = None

            for i, row in enumerate(rows[:4]):
                header_text = normalized(" ".join(
                    clean(cell) for cell in row
                ))

                if (
                    "AT" in header_text
                    and (
                        "JOKEY" in header_text
                        or "KILO" in header_text
                    )
                ):
                    header_index = i
                    break

            if header_index is None:
                continue

            headers = [
                normalized(cell)
                for cell in rows[header_index]
            ]

            at_col = find_column(
                headers,
                ["AT ADI", "AT ISMI", "AT"]
            )
            kilo_col = find_column(headers, ["KILO"])
            jockey_col = find_column(headers, ["JOKEY"])
            trainer_col = find_column(headers, ["ANTRENOR"])
            hp_col = find_column(headers, ["H.P.", "H.P", "HP"])
            form_col = find_column(
                headers,
                ["SON 6", "SON6", "SON YARIS"]
            )
            number_col = find_column(headers, ["NO"])

            if at_col is None:
                continue

            horses = []

            for row in rows[header_index + 1:]:
                if not row or at_col >= len(row):
                    continue

                name = get_cell(row, at_col)

                if not name:
                    continue

                name_norm = normalized(name)

                if name_norm in [
                    "AT",
                    "AT ADI",
                    "AT ISMI",
                    "NO"
                ]:
                    continue

                if len(name) < 2:
                    continue

                hp = parse_number(
                    get_cell(row, hp_col)
                )

                form = get_cell(row, form_col)

                score, basis = get_horse_score(
                    hp,
                    form
                )

                if score is None:
                    continue

                horse = {
                    "number": get_cell(row, number_col),
                    "name": name,
                    "jockey": get_cell(row, jockey_col),
                    "trainer": get_cell(row, trainer_col),
                    "weight": parse_number(
                        get_cell(row, kilo_col)
                    ),
                    "handicap": hp,
                    "form": form,
                    "score": score,
                    "basis": basis
                }

                horses.append(horse)

            unique = {}

            for horse in horses:
                key = normalized(horse["name"])
                unique[key] = horse

            horses = list(unique.values())

            if len(horses) < 2:
                continue

            horses.sort(
                key=lambda horse: horse["score"],
                reverse=True
            )

            table_counter += 1

            races.append({
                "track": track,
                "race": current_race,
                "table": table_counter,
                "horses": horses
            })

    document.close()
    return races


def build_report(races, race_date):
    lines = [
        f"TJK YARIS ANALIZ MASASI v{VERSION}",
        f"Tarih: {race_date.strftime('%d.%m.%Y')}",
        f"Rapor saati: {now().strftime('%H:%M')}",
        f"Bulunan koşu tablosu: {len(races)}",
        "Kaynak: TJK resmi program PDF",
        "",
        "Puanlama: HP ve son 6 yarış verisi.",
        "Bu puanlar kazanma olasılığı değildir.",
        "Eksik veri için puan uydurulmaz.",
        "------------------------------"
    ]

    for race in races:
        lines.append("")
        lines.append(
            f"🏇 {race['track']} - {race['race']}"
        )

        for rank, horse in enumerate(
            race["horses"][:3],
            1
        ):
            number = horse["number"] or "?"
            lines.append(
                f"{rank}. ({number}) {horse['name']} "
                f"| Puan: {horse['score']:.1f}"
            )

            details = []

            if horse["jockey"]:
                details.append(
                    f"Jokey: {horse['jockey']}"
                )

            if horse["weight"] is not None:
                details.append(
                    f"Kilo: {horse['weight']}"
                )

            if horse["handicap"] is not None:
                details.append(
                    f"HP: {horse['handicap']}"
                )

            if horse["form"]:
                details.append(
                    f"Son yarış: {horse['form']}"
                )

            if details:
                lines.append("   " + " | ".join(details))

        if len(race["horses"]) >= 4:
            surprise = race["horses"][3]

            lines.append(
                f"Sürpriz izleme: {surprise['name']} "
                f"({surprise['score']:.1f})"
            )

        lines.append("------------------------------")

    return "\n".join(lines)


def main():
    print(f"TJK Analiz Masası v{VERSION} başladı.")

    state = load_state()
    race_date = now().date()

    all_races = []
    downloaded = []
    failed = []

    for track in TRACKS:
        result = download_pdf(track, race_date)

        if result is None:
            failed.append(track)
            continue

        pdf_bytes, pdf_url = result
        downloaded.append({
            "track": track,
            "url": pdf_url
        })

        races = extract_races(
            pdf_bytes,
            track
        )

        all_races.extend(races)

        time.sleep(0.5)

    if not downloaded:
        message = (
            "TJK ANALİZ UYARISI\n"
            "Bugünün resmi program PDF dosyalarına "
            "ulaşılamadı.\n"
            "Program henüz yayımlanmamış veya "
            "dosya adresi değişmiş olabilir.\n"
            "Tahmin üretilmedi."
        )

        telegram(message)
        print(message)
        return

    if not all_races:
        message = (
            "TJK PDF OKUMA UYARISI\n"
            f"İndirilen PDF sayısı: {len(downloaded)}\n"
            "Ancak PDF içindeki at tabloları "
            "otomatik okunamadı.\n"
            "Yanlış tahmin gönderilmedi."
        )

        telegram(message)
        print(message)
        return

    report = build_report(
        all_races,
        race_date
    )

    fingerprint = hashlib.sha256(
        (
            race_date.isoformat()
            + json.dumps(
                all_races,
                ensure_ascii=False,
                sort_keys=True
            )
        ).encode("utf-8")
    ).hexdigest()

    if fingerprint in state["sent"]:
        print("Aynı tahmin raporu daha önce gönderilmiş.")
        return

    if send_long_message(report):
        state["sent"].append(fingerprint)
        state["sent"] = state["sent"][-200:]

        state["predictions"][fingerprint] = {
            "date": race_date.isoformat(),
            "created_at": now().isoformat(),
            "races": all_races,
            "pdfs": downloaded,
            "result_checked": False
        }

        save_state(state)
        print("Analiz raporu gönderildi.")

    print(
        f"İndirilen PDF: {len(downloaded)} | "
        f"Okunan koşu: {len(all_races)} | "
        f"Bulunamayan hipodrom: {len(failed)}"
    )


if __name__ == "__main__":
    main()
