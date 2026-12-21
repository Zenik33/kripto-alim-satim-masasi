
import os
import re
import json
import time
import hashlib
import requests
import pymupdf
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urljoin
from html.parser import HTMLParser

VERSION = "2.1"

TJK_URL = (
    "https://www.tjk.org/TR/YarisSever/Info/Page/"
    "GunlukYarisProgrami"
)

STATE_FILE = "tjk_state.json"
TR = ZoneInfo("Europe/Istanbul")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9"
}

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

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return

        for key, value in attrs:
            if key.lower() == "href" and value:
                self.links.append(value)


def now():
    return datetime.now(TR)


def clean(value):
    return re.sub(
        r"\s+",
        " ",
        str(value or "")
    ).strip()


def normalize(value):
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


def telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram token veya chat ID eksik.")
        return False

    url = (
        f"https://api.telegram.org/"
        f"bot{BOT_TOKEN}/sendMessage"
    )

    try:
        response = SESSION.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "text": message,
                "disable_web_page_preview": True
            },
            timeout=30
        )

        response.raise_for_status()
        result = response.json()

        if not result.get("ok"):
            print("Telegram API başarısız:", result)
            return False

        return True

    except Exception as error:
        print("Telegram hatası:", error)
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

    for part in parts:
        if not telegram(part):
            return False

    return True


def load_state():
    if not os.path.exists(STATE_FILE):
        return {
            "sent": [],
            "predictions": {}
        }

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        state.setdefault("sent", [])
        state.setdefault("predictions", {})

        return state

    except Exception as error:
        print("Durum dosyası okunamadı:", error)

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


def get_daily_program_html():
    response = SESSION.get(
        TJK_URL,
        timeout=40
    )

    response.raise_for_status()
    response.encoding = response.apparent_encoding

    print("TJK günlük program sayfasına erişildi.")

    return response.text


def discover_pdf_links(html):
    """
    Günlük program sayfasındaki doğrudan PDF bağlantılarını bulur.
    Sabit dosya numarası veya hipodrom URL'si uydurmaz.
    """

    parser = LinkParser()
    parser.feed(html)

    candidates = []

    for href in parser.links:
        url = urljoin(TJK_URL, href)

        if (
            "medya-cdn.tjk.org" in url.lower()
            and ".pdf" in url.lower()
            and "gunlukyarisprogrami" in url.lower()
        ):
            candidates.append(url)

    # HTML veya JavaScript içindeki doğrudan PDF adreslerini de ara.
    patterns = re.findall(
        r"""https?://[^"'<> ]+?\.pdf(?:\?[^"'<> ]*)?""",
        html,
        flags=re.IGNORECASE
    )

    for url in patterns:
        if (
            "medya-cdn.tjk.org" in url.lower()
            and "gunlukyarisprogrami" in url.lower()
        ):
            candidates.append(url)

    # Aynı bağlantıları temizle.
    unique = list(dict.fromkeys(candidates))

    print(
        "Bulunan doğrudan TJK PDF bağlantısı:",
        len(unique)
    )

    return unique


def download_pdf(url):
    try:
        response = SESSION.get(
            url,
            timeout=45
        )

        if response.status_code != 200:
            print(
                "PDF indirilemedi:",
                response.status_code,
                url
            )
            return None

        content = response.content

        if not content.startswith(b"%PDF"):
            print("Bağlantı PDF dosyası döndürmedi:", url)
            return None

        return content

    except Exception as error:
        print("PDF indirme hatası:", error)
        return None


def parse_number(value):
    value = clean(value).replace(",", ".")

    if not value or value in ["-", "—", "–"]:
        return None

    match = re.search(
        r"\d+(?:\.\d+)?",
        value
    )

    if not match:
        return None

    try:
        return float(match.group())
    except ValueError:
        return None


def find_column(headers, alternatives):
    normalized_headers = [
        normalize(header)
        for header in headers
    ]

    for index, header in enumerate(normalized_headers):
        for alternative in alternatives:
            if alternative in header:
                return index

    return None


def cell(row, index):
    if index is None or index >= len(row):
        return ""

    return clean(row[index])


def form_score(form):
    """
    Son 6 yarıştaki sıralamalara göre
    basit geçmiş performans puanı.
    """

    form = clean(form)

    digits = re.findall(r"\d", form)

    if not digits:
        return None

    digits = digits[-6:]

    values = [
        POINTS.get(digit, 0)
        for digit in digits
    ]

    return sum(values) / len(values)


def horse_score(handicap, form):
    recent = form_score(form)

    if handicap is not None:
        hp = min(max(handicap, 0), 100)
    else:
        hp = None

    if hp is not None and recent is not None:
        score = hp * 0.40 + recent * 0.60
        basis = "HP %40 + son yarış %60"

    elif recent is not None:
        score = recent
        basis = "Son yarış performansı"

    elif hp is not None:
        score = hp
        basis = "Handikap puanı"

    else:
        return None, "Veri yetersiz"

    return round(score, 1), basis


def get_track_name(text, url):
    match = re.search(
        r"([A-Za-zÇĞİÖŞÜçğıöşü ]+)\s+Hipodromu",
        text,
        flags=re.IGNORECASE
    )

    if match:
        return clean(match.group(1))

    filename = url.rsplit("/", 1)[-1]

    match = re.search(
        r"\d{4}-\d{2}-\d{2}-(.+?)-GunlukYarisProgrami",
        filename,
        flags=re.IGNORECASE
    )

    if match:
        return clean(match.group(1))

    return "Hipodrom bilgisi bulunamadı"


def get_race_name(text, page_number):
    match = re.search(
        r"(\d+)\s*\.?\s*KOŞU\s*[-–—]\s*SAAT\s*:\s*([0-9:.]+)",
        normalize(text)
    )

    if match:
        return (
            f"{match.group(1)}. Koşu "
            f"- Saat {match.group(2)}"
        )

    match = re.search(
        r"(\d+)\s*\.?\s*KOŞU",
        normalize(text)
    )

    if match:
        return f"{match.group(1)}. Koşu"

    return f"Sayfa {page_number + 1}"


def find_horse_tables(page):
    try:
        result = page.find_tables()
        return result.tables
    except Exception as error:
        print("PDF tablo bulma hatası:", error)
        return []


def parse_page(page, track, page_number):
    page_text = page.get_text("text")

    race_name = get_race_name(
        page_text,
        page_number
    )

    horses = []
    tables = find_horse_tables(page)

    for table in tables:
        try:
            rows = table.extract()
        except Exception:
            continue

        if not rows or len(rows) < 2:
            continue

        header_index = None

        for index, row in enumerate(rows[:5]):
            header_text = normalize(
                " ".join(clean(x) for x in row)
            )

            if (
                ("AT" in header_text or "FORMA" in header_text)
                and (
                    "JOKEY" in header_text
                    or "KILO" in header_text
                )
            ):
                header_index = index
                break

        if header_index is None:
            continue

        headers = [
            normalize(x)
            for x in rows[header_index]
        ]

        name_col = find_column(
            headers,
            ["AT ISMI", "AT ADI", "AT"]
        )

        weight_col = find_column(
            headers,
            ["SIKLET", "KILO"]
        )

        jockey_col = find_column(
            headers,
            ["JOKEY"]
        )

        trainer_col = find_column(
            headers,
            ["ANTRENOR"]
        )

        hp_col = find_column(
            headers,
            ["H.P.", "H.P", "HP"]
        )

        form_col = find_column(
            headers,
            ["SON 6", "SON6"]
        )

        number_col = find_column(
            headers,
            ["FORMA", "SIRA", "NO"]
        )

        if name_col is None:
            continue

        for row in rows[header_index + 1:]:
            name = cell(row, name_col)

            if not name:
                continue

            if normalize(name) in [
                "AT",
                "AT ADI",
                "AT ISMI"
            ]:
                continue

            # At ismi sütununda yalnızca anlamlı metin kabul edilir.
            if not re.search(
                r"[A-Za-zÇĞİÖŞÜçğıöşü]",
                name
            ):
                continue

            hp = parse_number(
                cell(row, hp_col)
            )

            weight = parse_number(
                cell(row, weight_col)
            )

            form = cell(row, form_col)

            score, basis = horse_score(
                hp,
                form
            )

            if score is None:
                continue

            horses.append({
                "number": cell(row, number_col),
                "name": name,
                "jockey": cell(row, jockey_col),
                "trainer": cell(row, trainer_col),
                "weight": weight,
                "handicap": hp,
                "form": form,
                "score": score,
                "basis": basis
            })

    unique = {}

    for horse in horses:
        unique[normalize(horse["name"])] = horse

    horses = list(unique.values())

    if len(horses) < 2:
        return None

    horses.sort(
        key=lambda horse: horse["score"],
        reverse=True
    )

    return {
        "track": track,
        "race": race_name,
        "horses": horses
    }


def parse_pdf(pdf_bytes, url):
    races = []

    try:
        document = pymupdf.open(
            stream=pdf_bytes,
            filetype="pdf"
        )
    except Exception as error:
        print("PDF açılamadı:", error)
        return races

    first_page_text = ""

    if len(document) > 0:
        first_page_text = document[0].get_text("text")

    track = get_track_name(
        first_page_text,
        url
    )

    print(
        f"PDF okunuyor: {track} | "
        f"Sayfa: {len(document)}"
    )

    for page_number, page in enumerate(document):
        race = parse_page(
            page,
            track,
            page_number
        )

        if race:
            races.append(race)

    document.close()

    print(
        f"{track}: {len(races)} koşu tablosu okundu."
    )

    return races


def build_report(races, race_date):
    lines = [
        f"TJK YARIS ANALIZ MASASI v{VERSION}",
        f"Tarih: {race_date.strftime('%d.%m.%Y')}",
        f"Rapor: {now().strftime('%H:%M')} TSİ",
        f"Okunan koşu sayısı: {len(races)}",
        "",
        "Kaynak: TJK resmi günlük program PDF",
        "Puanlama: HP ve son 6 yarış bilgisi.",
        "Puanlar kazanma olasılığı değildir.",
        "Eksik veriler için puan uydurulmaz.",
        "Kesin kazanç garantisi yoktur.",
        "--------------------------------"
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

            if horse["trainer"]:
                details.append(
                    f"Antrenör: {horse['trainer']}"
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
                    f"Son 6: {horse['form']}"
                )

            if details:
                lines.append(
                    "   " + " | ".join(details)
                )

        if len(race["horses"]) >= 4:
            surprise = race["horses"][3]

            lines.append(
                f"Sürpriz izleme: {surprise['name']} "
                f"| {surprise['score']:.1f}"
            )

        lines.append(
            "--------------------------------"
        )

    return "\n".join(lines)


def main():
    print(
        f"TJK Yarış Analiz Masası v{VERSION} başladı."
    )

    state = load_state()
    race_date = now().date()

    try:
        html = get_daily_program_html()

    except Exception as error:
        message = (
            "TJK PROGRAM SAYFASI HATASI\n"
            f"{type(error).__name__}: {str(error)[:500]}"
        )

        print(message)
        telegram(message)
        return

    pdf_links = discover_pdf_links(html)

    if not pdf_links:
        message = (
            "TJK PDF BULUNAMADI\n"
            "Günlük program sayfasına erişildi ancak "
            "doğrudan PDF bağlantısı bulunamadı.\n"
            "TJK sayfasının bağlantı yapısı değişmiş "
            "veya PDF bağlantıları farklı yöntemle "
            "yükleniyor olabilir.\n"
            "Tahmin üretilmedi."
        )

        print(message)
        telegram(message)
        return

    all_races = []
    downloaded_count = 0

    for index, url in enumerate(pdf_links, 1):
        print(
            f"PDF {index}/{len(pdf_links)} indiriliyor."
        )

        pdf_bytes = download_pdf(url)

        if pdf_bytes is None:
            continue

        downloaded_count += 1

        races = parse_pdf(
            pdf_bytes,
            url
        )

        all_races.extend(races)

        time.sleep(0.5)

    if not all_races:
        message = (
            "TJK PDF OKUMA UYARISI\n"
            f"Bulunan PDF bağlantısı: {len(pdf_links)}\n"
            f"İndirilen PDF: {downloaded_count}\n"
            "Ancak okunabilir at tablosu bulunamadı.\n"
            "Yanlış tahmin gönderilmedi."
        )

        print(message)
        telegram(message)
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
        print("Bu rapor daha önce gönderilmiş.")
        return

    if send_long_message(report):
        state["sent"].append(fingerprint)
        state["sent"] = state["sent"][-200:]

        state["predictions"][fingerprint] = {
            "date": race_date.isoformat(),
            "created_at": now().isoformat(),
            "races": all_races,
            "pdf_links": pdf_links,
            "result_checked": False
        }

        save_state(state)

        print("Analiz raporu Telegram'a gönderildi.")

    print(
        f"PDF bağlantısı: {len(pdf_links)} | "
        f"İndirilen: {downloaded_count} | "
        f"Okunan koşu: {len(all_races)}"
    )


if __name__ == "__main__":
    main()
