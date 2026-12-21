
import os
import re
import json
import time
import requests
import pymupdf

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urljoin, unquote
from html.parser import HTMLParser

VERSION = "3.1"
TZ = ZoneInfo("Europe/Istanbul")

TJK_URL = "https://www.tjk.org/TR/YarisSever/Info/Page/GunlukYarisProgrami"
CDN = "https://medya-cdn.tjk.org"
STATE_FILE = "tjk_state.json"

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# Doğu illeri çıkarıldı. Adana kapsamda kalıyor.
TRACKS = [
    "Adana",
    "Ankara",
    "Antalya",
    "Bursa",
    "İstanbul",
    "İzmir",
    "Kocaeli"
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9"
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def log(message):
    print(message, flush=True)


def norm(value):
    value = str(value or "").upper()

    replacements = {
        "İ": "I", "Ş": "S", "Ğ": "G",
        "Ü": "U", "Ö": "O", "Ç": "C"
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    return re.sub(r"\s+", " ", value).strip()


def number(value):
    if value is None:
        return None

    try:
        return float(
            str(value).strip().replace(",", ".")
        )
    except Exception:
        return None


def telegram(message):
    if not TOKEN or not CHAT_ID:
        log("Telegram token veya chat ID eksik.")
        return False

    try:
        response = SESSION.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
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
            log("Telegram API hatası: " + str(result))
            return False

        return True

    except Exception as error:
        log("Telegram gönderim hatası: " + str(error))
        return False


def send_long(message):
    limit = 3800

    while len(message) > limit:
        cut = message.rfind("\n", 0, limit)

        if cut < 500:
            cut = limit

        if not telegram(message[:cut]):
            return False

        message = message[cut:].lstrip()

    if message:
        return telegram(message)

    return True


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        if not isinstance(state, dict):
            raise ValueError("Geçersiz durum dosyası")

        state.setdefault("sent", [])
        return state

    except Exception:
        return {"sent": []}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )


def get_program_html():
    try:
        response = SESSION.get(TJK_URL, timeout=40)
        response.raise_for_status()
        response.encoding = response.apparent_encoding

        log("TJK günlük program sayfasına erişildi.")
        return response.text

    except Exception as error:
        log("TJK sayfa erişim hatası: " + str(error))
        return ""


def discover_pdf_links(html, day):
    if not html:
        return []

    date_code = day.strftime("%Y-%m-%d")
    found = []

    # HTML içindeki PDF bağlantılarını tara.
    hrefs = re.findall(
        r"""href\s*=\s*["']([^"']+)["']""",
        html,
        flags=re.IGNORECASE
    )

    for href in hrefs:
        url = urljoin(TJK_URL, href)
        decoded = unquote(url).lower()

        if "medya-cdn.tjk.org" not in decoded:
            continue

        if ".pdf" not in decoded:
            continue

        if date_code not in decoded:
            continue

        found.append(url)

    # HTML içine doğrudan yazılmış PDF adresleri.
    direct = re.findall(
        r"""https?://[^"'<> ]+?\.pdf(?:\?[^"'<> ]*)?""",
        html,
        flags=re.IGNORECASE
    )

    for url in direct:
        decoded = unquote(url).lower()

        if (
            "medya-cdn.tjk.org" in decoded
            and date_code in decoded
        ):
            found.append(url)

    return list(dict.fromkeys(found))


def track_matches(url, track):
    decoded = norm(unquote(url))

    aliases = {
        "İstanbul": ["ISTANBUL"],
        "İzmir": ["IZMIR"],
        "Adana": ["ADANA"],
        "Ankara": ["ANKARA"],
        "Antalya": ["ANTALYA"],
        "Bursa": ["BURSA"],
        "Kocaeli": ["KOCAELI"]
    }

    return any(
        alias in decoded
        for alias in aliases.get(track, [norm(track)])
    )


def candidate_urls(day, track):
    year = day.strftime("%Y")
    iso = day.strftime("%Y-%m-%d")
    dotted = day.strftime("%d.%m.%Y")

    names = [track]

    if track == "İstanbul":
        names.append("Istanbul")

    if track == "İzmir":
        names.append("Izmir")

    urls = []

    for name in names:
        # Bilinen Türkçe günlük program PDF adres biçimleri.
        for folder in ["PDFOzet", "PDF"]:
            urls.append(
                f"{CDN}/raporftp/TJKPDF/{year}/{iso}/"
                f"{folder}/GunlukYarisProgrami/"
                f"{dotted}-{name}-GunlukYarisProgrami-TR.pdf"
            )

    return list(dict.fromkeys(urls))


def download_pdf(url):
    try:
        response = SESSION.get(url, timeout=40)

        if response.status_code != 200:
            return None

        content = response.content

        if not content.startswith(b"%PDF"):
            return None

        log("PDF bulundu: " + url)
        return content

    except Exception as error:
        log("PDF indirme hatası: " + str(error))
        return None


def find_pdf(day, track, html):
    # Önce günlük program sayfasındaki gerçek bağlantılar.
    links = discover_pdf_links(html, day)

    for url in links:
        if not track_matches(url, track):
            continue

        content = download_pdf(url)

        if content:
            return content, url

    # Sonra bilinen PDF klasör biçimleri.
    for url in candidate_urls(day, track):
        content = download_pdf(url)

        if content:
            return content, url

    return None, None


def find_header(headers, keywords):
    for index, header in enumerate(headers):
        value = norm(header)

        if any(word in value for word in keywords):
            return index

    return None


def get_cell(row, index):
    if index is None or index >= len(row):
        return ""

    return str(row[index] or "").strip()


def parse_values(value):
    """
    Diğer değerler alanı örneği:
    50 7 13 097535

    Son altı hane son yarış formu olarak okunur.
    İlk sayı HP adayıdır.
    """

    numbers = re.findall(r"\d+", str(value or ""))

    hp = None
    form = ""

    if numbers:
        hp = number(numbers[0])

    possible = [
        item for item in numbers
        if 3 <= len(item) <= 6
    ]

    if possible:
        form = possible[-1]

    return hp, form


def parse_pdf(content):
    try:
        document = pymupdf.open(
            stream=content,
            filetype="pdf"
        )
    except Exception as error:
        log("PDF açılamadı: " + str(error))
        return []

    horses = []
    race_number = 0

    for page in document:
        page_text = page.get_text("text")

        matches = re.findall(
            r"(\d+)\s*\.\s*Koşu",
            page_text,
            flags=re.IGNORECASE
        )

        if matches:
            race_number = int(matches[0])

        tables = []

        # Önce çizgilerden tablo bulmayı dene.
        try:
            tables = page.find_tables(
                strategy="lines"
            ).tables
        except Exception:
            pass

        # Çizgisiz tablolar için metin tabanlı yöntem.
        if not tables:
            try:
                tables = page.find_tables(
                    strategy="text",
                    min_words_vertical=2,
                    min_words_horizontal=1
                ).tables
            except Exception:
                pass

        for table in tables:
            try:
                rows = table.extract()
            except Exception:
                continue

            if not rows or len(rows) < 2:
                continue

            headers = [
                norm(cell) for cell in (rows[0] or [])
            ]

            horse_col = find_header(
                headers,
                ["AT ISMI", "AT ISMI", "AT ADI", "AT ISMI"]
            )

            weight_col = find_header(headers, ["KILO"])
            jockey_col = find_header(headers, ["JOKEY"])
            values_col = find_header(
                headers,
                ["DIGER DEGERLER", "DEGERLER", "SON KOD"]
            )

            if horse_col is None:
                continue

            for row in rows[1:]:
                horse_name = get_cell(row, horse_col)

                if (
                    not horse_name
                    or len(horse_name) < 2
                    or norm(horse_name) in ["AT ISMI", "AT ADI"]
                ):
                    continue

                weight = number(get_cell(row, weight_col))
                jockey = get_cell(row, jockey_col)
                values = get_cell(row, values_col)

                hp, form = parse_values(values)

                # Bazı PDF tablolarında değerler sütunu
                # ayrı hücre yerine son hücrede olabilir.
                if not values and row:
                    hp, form = parse_values(row[-1])

                horses.append({
                    "race": race_number,
                    "horse": horse_name,
                    "weight": weight,
                    "jockey": jockey,
                    "hp": hp,
                    "form": form
                })

    document.close()

    # Aynı atın aynı koşuda tekrar kaydedilmesini engelle.
    unique = {}

    for horse in horses:
        key = (
            horse["race"],
            norm(horse["horse"])
        )
        unique[key] = horse

    return list(unique.values())


def form_score(form):
    digits = [
        int(char)
        for char in str(form or "")
        if char.isdigit()
    ]

    if not digits:
        return None

    # Yakın geçmişe daha fazla ağırlık ver.
    weights = list(range(len(digits), 0, -1))

    values = []

    for digit in digits:
        if digit == 1:
            values.append(100)
        elif digit == 2:
            values.append(85)
        elif digit == 3:
            values.append(70)
        elif digit == 4:
            values.append(55)
        elif digit == 5:
            values.append(40)
        elif digit == 0:
            values.append(5)
        else:
            values.append(15)

    total_weight = sum(weights)

    if not total_weight:
        return None

    return sum(
        value * weight
        for value, weight in zip(values, weights)
    ) / total_weight


def score_horse(horse):
    score = 0.0
    evidence = []

    hp = horse.get("hp")
    form = form_score(horse.get("form"))

    # HP ve form ayrı ayrı mevcutsa puan üret.
    if hp is not None:
        score += min(max(hp, 0), 120) / 120 * 45
        evidence.append(f"HP: {hp:g}")

    if form is not None:
        score += form / 100 * 55
        evidence.append(
            f"Son form: {form:.1f}/100"
        )

    if horse.get("weight") is not None:
        evidence.append(
            f"Kilo: {horse['weight']:g}"
        )

    if horse.get("jockey"):
        evidence.append(
            f"Jokey: {horse['jockey']}"
        )

    # İki temel veri de yoksa puan üretme.
    if hp is None and form is None:
        return None, evidence

    return round(score, 1), evidence


def analyze_track(day, track, content):
    horses = parse_pdf(content)

    if not horses:
        log(
            f"{track}: PDF bulundu fakat at tablosu "
            "ayrıştırılamadı."
        )
        return []

    analyzed = []

    for horse in horses:
        score, evidence = score_horse(horse)

        if score is None:
            continue

        horse["score"] = score
        horse["evidence"] = evidence
        analyzed.append(horse)

    return analyzed


def make_report(day, results):
    lines = [
        f"TJK AT YARIŞI ANALİZİ v{VERSION}",
        f"Tarih: {day.strftime('%d.%m.%Y')}",
        "Veri kaynağı: TJK resmi günlük program PDF",
        "Puanlar kazanma olasılığı değildir.",
        "Gerçek bahis veya kesin sonuç önerisi değildir.",
        ""
    ]

    total = 0

    for track, horses in results:
        lines.append(f"\n{track.upper()}")

        if not horses:
            lines.append(
                "At verileri güvenilir biçimde okunamadı."
            )
            continue

        races = {}

        for horse in horses:
            races.setdefault(
                horse["race"], []
            ).append(horse)

        for race_number in sorted(races):
            race_horses = sorted(
                races[race_number],
                key=lambda item: item["score"],
                reverse=True
            )

            lines.append(f"\n{race_number}. KOŞU")

            for rank, horse in enumerate(race_horses[:5], 1):
                total += 1

                detail = " | ".join(
                    horse["evidence"]
                )

                lines.append(
                    f"{rank}. {horse['horse']} "
                    f"— Puan: {horse['score']}/100\n"
                    f"{detail}"
                )

    if total == 0:
        lines.append(
            "\nGüvenilir analiz verisi çıkarılamadı. "
            "Bu nedenle tahmin üretilmedi."
        )

    return "\n".join(lines), total


def main():
    log("=" * 45)
    log(f"TJK ANALİZ {VERSION} BAŞLADI")
    log(datetime.now(TZ).strftime("%d.%m.%Y %H:%M:%S"))
    log("Taranacak hipodromlar: " + ", ".join(TRACKS))
    log("=" * 45)

    if not TOKEN or not CHAT_ID:
        log("Telegram secrets eksik.")
        return

    today = datetime.now(TZ).date()
    html = get_program_html()

    results = []
    found_count = 0

    for track in TRACKS:
        log(f"\nHipodrom aranıyor: {track}")

        content, url = find_pdf(
            today,
            track,
            html
        )

        if not content:
            log(f"{track}: Bugün için PDF bulunamadı.")
            results.append((track, []))
            continue

        found_count += 1

        horses = analyze_track(
            today,
            track,
            content
        )

        log(
            f"{track}: Okunan at kaydı: {len(horses)}"
        )

        results.append((track, horses))
        time.sleep(0.2)

    report, total = make_report(
        today,
        results
    )

    report += (
        f"\n\nPDF bulunan hipodrom: {found_count}/"
        f"{len(TRACKS)}"
        f"\nAnaliz edilen at kaydı: {total}"
    )

    state = load_state()
    report_key = today.strftime("%Y-%m-%d") + "-v" + VERSION

    # Gün içinde yeni PDF veya veri oluştuysa tekrar
    # gönderilebilmesi için rapor içeriğinin özeti.
    import hashlib
    digest = hashlib.sha256(
        report.encode("utf-8")
    ).hexdigest()[:12]

    report_key += "-" + digest

    if report_key in state["sent"]:
        log("Aynı rapor daha önce gönderilmiş.")
        return

    if send_long(report):
        state["sent"].append(report_key)
        state["sent"] = state["sent"][-100:]
        save_state(state)
        log("Telegram raporu başarıyla gönderildi.")
    else:
        log("Telegram raporu gönderilemedi.")


if __name__ == "__main__":
    main()
