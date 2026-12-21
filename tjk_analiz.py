
import os
import re
import json
import time
import requests
import pymupdf

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import quote

VERSION = "3.0"
BASE = "https://medya-cdn.tjk.org"
STATE_FILE = "tjk_state.json"
TZ = ZoneInfo("Europe/Istanbul")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

TRACKS = [
    "Adana", "Ankara", "Antalya", "Bursa", "Diyarbakır",
    "Elazığ", "İstanbul", "İzmir", "Kocaeli", "Şanlıurfa"
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 Chrome/120.0 Safari/537.36",
    "Accept-Language": "tr-TR,tr;q=0.9"
}

session = requests.Session()
session.headers.update(HEADERS)


def log(message):
    print(message, flush=True)


def normalize(text):
    text = str(text or "").upper()
    for a, b in {
        "İ": "I", "Ş": "S", "Ğ": "G",
        "Ü": "U", "Ö": "O", "Ç": "C"
    }.items():
        text = text.replace(a, b)
    return re.sub(r"\s+", " ", text).strip()


def telegram(message):
    if not TOKEN or not CHAT_ID:
        log("Telegram bilgileri eksik.")
        return False

    try:
        response = session.post(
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
            log(f"Telegram API hatası: {result}")
            return False

        return True

    except Exception as exc:
        log(f"Telegram gönderim hatası: {exc}")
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

    return telegram(message) if message else True


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("Durum dosyası geçersiz.")
            data.setdefault("sent", [])
            return data
    except Exception:
        return {"sent": []}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def date_candidates():
    today = datetime.now(TZ).date()
    return [today, today + timedelta(days=1)]


def pdf_urls(day, track):
    year = day.strftime("%Y")
    iso = day.strftime("%Y-%m-%d")
    compact = day.strftime("%Y%m%d")
    dotted = day.strftime("%d.%m.%Y")

    names = [track]

    if track == "Şanlıurfa":
        names.append("Sanliurfa")
    elif track == "Diyarbakır":
        names.append("Diyarbakir")
    elif track == "Elazığ":
        names.append("Elazig")

    urls = []

    for name in names:
        safe_name = quote(name)

        # Günlük program PDF klasörleri
        for folder in ["PDFOzet", "PDF"]:
            urls.append(
                f"{BASE}/raporftp/TJKPDF/{year}/{iso}/"
                f"{folder}/GunlukYarisProgrami/"
                f"{dotted}-{safe_name}-GunlukYarisProgrami-TR.pdf"
            )

        # Resmi program PDF klasörü
        urls.append(
            f"{BASE}/resmiprogram/{year}/"
            f"{compact}-resmi-program-{safe_name}.pdf"
        )

    return list(dict.fromkeys(urls))


def download_pdf(url):
    try:
        response = session.get(url, timeout=35)

        if response.status_code != 200:
            return None

        content = response.content

        if not content.startswith(b"%PDF"):
            return None

        log("PDF bulundu: " + url)
        return content

    except Exception as exc:
        log(f"PDF bağlantı hatası: {exc}")
        return None


def get_pdfs():
    found = []

    for day in date_candidates():
        log(f"Program aranıyor: {day}")

        for track in TRACKS:
            for url in pdf_urls(day, track):
                content = download_pdf(url)

                if content:
                    found.append((day, track, content, url))
                    break

            time.sleep(0.15)

        if found:
            break

    return found


def number(value):
    try:
        return float(
            str(value).strip().replace(",", ".")
        )
    except Exception:
        return None


def form_score(form):
    digits = [
        int(x) for x in re.findall(r"\d", str(form))
        if x.isdigit()
    ]

    if not digits:
        return None

    # Son yarışlarda 1 en iyi, 0 en zayıf sonuç kabul edilir.
    weights = list(range(len(digits), 0, -1))
    total = sum(weights)

    score = sum(
        weight * (100 if result == 1 else
                  75 if result == 2 else
                  55 if result == 3 else
                  35 if result == 4 else
                  20 if result == 5 else
                  5 if result == 0 else 15)
        for result, weight in zip(digits, weights)
    )

    return round(score / total, 1)


def find_column(headers, words):
    for i, header in enumerate(headers):
        h = normalize(header)
        if any(word in h for word in words):
            return i
    return None


def parse_tables(document):
    races = []
    race_number = 0

    for page in document:
        text = page.get_text("text")
        matches = list(
            re.finditer(
                r"(\d+)\s*\.\s*Koşu\s*[—–-]\s*([^\n]+)",
                text,
                flags=re.IGNORECASE
            )
        )

        if matches:
            race_number = max(
                race_number,
                max(int(m.group(1)) for m in matches)
            )

        try:
            finder = page.find_tables()
            tables = finder.tables
        except Exception:
            tables = []

        for table in tables:
            try:
                rows = table.extract()
            except Exception:
                continue

            if not rows or len(rows) < 2:
                continue

            headers = [
                normalize(x) for x in (rows[0] or [])
            ]

            horse_col = find_column(headers, ["AT ISMI", "AT ADI", "AT"])
            weight_col = find_column(headers, ["KILO", "SIKLET"])
            jockey_col = find_column(headers, ["JOKEY"])
            hp_col = find_column(headers, ["HANDIKAP", "HP"])
            form_col = find_column(headers, ["SON 6", "SON6", "SON KOD"])

            # Bazı TJK PDF tablolarında son performans
            # bilgileri tek bir "Diğer değerler" hücresinde.
            other_col = find_column(
                headers, ["DIGER DEGERLER", "DEGERLER"]
            )

            if horse_col is None:
                continue

            for row in rows[1:]:
                if not row or horse_col >= len(row):
                    continue

                horse = str(row[horse_col] or "").strip()

                if not horse or len(horse) < 2:
                    continue

                weight = (
                    number(row[weight_col])
                    if weight_col is not None and weight_col < len(row)
                    else None
                )

                jockey = (
                    str(row[jockey_col] or "").strip()
                    if jockey_col is not None and jockey_col < len(row)
                    else ""
                )

                hp = (
                    number(row[hp_col])
                    if hp_col is not None and hp_col < len(row)
                    else None
                )

                form = (
                    str(row[form_col] or "").strip()
                    if form_col is not None and form_col < len(row)
                    else ""
                )

                if other_col is not None and other_col < len(row):
                    other = str(row[other_col] or "")
                    nums = re.findall(r"\d+", other)

                    if hp is None and nums:
                        hp = number(nums[0])

                    if not form and nums:
                        possible = [
                            x for x in nums
                            if len(x) >= 3 and len(x) <= 6
                        ]
                        if possible:
                            form = possible[-1]

                races.append({
                    "horse": horse,
                    "weight": weight,
                    "jockey": jockey,
                    "hp": hp,
                    "form": form
                })

    return races


def fallback_text_parse(document):
    """
    Tablo algılama başarısız olursa PDF metninden
    son yarış formu bulunan satırları arar.
    Bu yöntem kesin tablo ayrıştırması değildir.
    """

    results = []

    for page in document:
        text = page.get_text("text")

        for line in text.splitlines():
            line = re.sub(r"\s+", " ", line).strip()

            if len(line) < 12:
                continue

            # Son altı yarış bilgisini taşıyan olası satırlar.
            match = re.search(
                r"([0-9]{3,6})\s*$",
                line
            )

            if not match:
                continue

            form = match.group(1)
            prefix = line[:match.start()].strip()

            if not prefix:
                continue

            # Sadece aday satırları kaydet; güvenilir
            # at adı/kolon eşleşmesi yoksa puan üretme.
            results.append({
                "raw": line,
                "form": form,
                "horse": prefix
            })

    return results


def score_horse(horse):
    score = 0
    evidence = []

    hp = horse.get("hp")
    if hp is not None:
        hp_points = min(max(hp, 0), 100) * 0.35
        score += hp_points
        evidence.append(f"HP {hp:g}")

    form = form_score(horse.get("form", ""))
    if form is not None:
        score += form * 0.45
        evidence.append(f"Son form {form}/100")

    weight = horse.get("weight")
    if weight is not None:
        # Kilo tek başına performans göstergesi değildir;
        # puana dahil edilmez, sadece raporda gösterilir.
        evidence.append(f"Kilo {weight:g}")

    if horse.get("jockey"):
        evidence.append("Jokey " + horse["jockey"])

    return round(score, 1), evidence


def analyze_pdf(day, track, content):
    try:
        document = pymupdf.open(
            stream=content,
            filetype="pdf"
        )
    except Exception as exc:
        log(f"PDF açılamadı: {exc}")
        return []

    horses = parse_tables(document)

    if not horses:
        log(
            f"{track}: PDF açıldı ancak tablo alanları "
            "otomatik okunamadı."
        )
        fallback_text_parse(document)
        return []

    for horse in horses:
        horse["score"], horse["evidence"] = score_horse(horse)

    horses = [
        h for h in horses
        if h["score"] > 0 and h["horse"]
    ]

    return horses


def main():
    log(f"TJK ANALİZ {VERSION} BAŞLADI")
    log("Türkiye saati: " + datetime.now(TZ).strftime("%d.%m.%Y %H:%M"))

    if not TOKEN or not CHAT_ID:
        log("Telegram secrets bulunamadı.")
        return

    pdfs = get_pdfs()

    if not pdfs:
        message = (
            "TJK ANALİZ RAPORU\n"
            "Resmi günlük program PDF'si bulunamadı.\n"
            "TJK bağlantısı veya PDF adres yapısı değişmiş olabilir.\n"
            "Tahmin üretilmedi."
        )
        telegram(message)
        log("Hiç PDF bulunamadı.")
        return

    state = load_state()
    report = [
        f"TJK AT YARIŞI ANALİZİ v{VERSION}",
        f"Tarih: {datetime.now(TZ).strftime('%d.%m.%Y %H:%M')}",
        "Veri kaynağı: TJK resmi program PDF",
        "Bu puanlar kazanma olasılığı değildir.",
        ""
    ]

    total_horses = 0

    for day, track, content, url in pdfs:
        log(f"Analiz ediliyor: {track} / {day}")

        horses = analyze_pdf(day, track, content)
        total_horses += len(horses)

        if not horses:
            report.append(
                f"{track}: PDF bulundu fakat at tablosu "
                "güvenilir biçimde ayrıştırılamadı."
            )
            continue

        horses.sort(
            key=lambda x: x["score"],
            reverse=True
        )

        report.append(f"\n{track.upper()} — {day.strftime('%d.%m.%Y')}")

        for index, horse in enumerate(horses[:10], 1):
            evidence = " | ".join(horse["evidence"])

            report.append(
                f"{index}. {horse['horse']} — "
                f"Puan: {horse['score']}/80\n"
                f"{evidence}"
            )

    if total_horses == 0:
        report.append(
            "\nPDF'ler bulundu ancak güvenilir at verisi "
            "çıkarılamadı. Bu nedenle tahmin üretilmedi."
        )

    message = "\n".join(report)
    key = datetime.now(TZ).strftime("%Y-%m-%d") + "-" + str(total_horses)

    if key in state["sent"]:
        log("Bu rapor daha önce gönderilmiş.")
        return

    if send_long(message):
        state["sent"].append(key)
        state["sent"] = state["sent"][-100:]
        save_state(state)
        log("Telegram raporu gönderildi.")
    else:
        log("Telegram raporu gönderilemedi.")


if __name__ == "__main__":
    main()
