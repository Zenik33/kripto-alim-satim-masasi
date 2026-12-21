
import os
import re
import json
import time
import hashlib
import requests
from datetime import datetime
from bs4 import BeautifulSoup

VERSION = "1.0"
TJK_URL = "https://www.tjk.org/TR/YarisSever/Info/Page/GunlukYarisProgrami"
STATE_FILE = "tjk_state.json"

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
    "Accept-Language": "tr-TR,tr;q=0.9"
}

def telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram bilgileri eksik.")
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
            timeout=20
        )
        response.raise_for_status()
        return True
    except Exception as error:
        print("Telegram hatası:", error)
        return False


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"sent": [], "predictions": {}}

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
        data.setdefault("sent", [])
        data.setdefault("predictions", {})
        return data
    except Exception:
        return {"sent": [], "predictions": {}}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)


def clean(value):
    return re.sub(r"\s+", " ", value or "").strip()


def get_page():
    response = requests.get(
        TJK_URL,
        headers=HEADERS,
        timeout=40
    )
    response.raise_for_status()
    response.encoding = response.apparent_encoding
    return response.text


def find_race_tables(html):
    soup = BeautifulSoup(html, "html.parser")
    races = []

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 3:
            continue

        table_text = clean(table.get_text(" ", strip=True))

        if not any(word in table_text.upper() for word in [
            "JOKEY", "JOKEY", "KİLO", "HANDİKAP", "AT"
        ]):
            continue

        horses = []

        for row in rows:
            cells = [
                clean(cell.get_text(" ", strip=True))
                for cell in row.find_all(["td", "th"])
            ]

            if len(cells) < 4:
                continue

            joined = " ".join(cells).upper()

            if any(x in joined for x in [
                "JOKEY", "HANDİKAP", "AT İSMİ", "AT ADI",
                "SIRA", "FORMA", "SAHİP"
            ]):
                continue

            if not any(re.search(r"[A-ZÇĞİÖŞÜ]{3,}", x.upper()) for x in cells):
                continue

            horses.append(cells)

        if horses:
            races.append(horses)

    return races


def find_race_headings(html):
    soup = BeautifulSoup(html, "html.parser")
    headings = []

    for element in soup.find_all(["h2", "h3", "h4", "strong"]):
        text = clean(element.get_text(" ", strip=True))
        if re.search(r"\d+\s*\.?\s*Koşu", text, re.IGNORECASE):
            headings.append(text)

    return headings


def number(value):
    value = str(value).replace(",", ".")
    match = re.search(r"\d+(?:\.\d+)?", value)
    return float(match.group()) if match else None


def form_score(text):
    """
    Son yarış dizisindeki 1, 2, 3 gibi
    sıralara göre basit performans puanı.
    Bilinmeyen karakterler puan kazandırmaz.
    """
    text = str(text).replace(" ", "")
    digits = re.findall(r"\d", text)

    if not digits:
        return None

    points = {
        "1": 10,
        "2": 7,
        "3": 5,
        "4": 3,
        "5": 2,
        "6": 1
    }

    values = [points.get(x, 0) for x in digits[-6:]]
    return sum(values) / len(values)


def analyze_horse(cells):
    """
    Tablo sütunları TJK sayfasının yapısına göre değişebilir.
    Bu nedenle sütunların anlamı kesin olarak doğrulanmadan
    jokey veya antrenör puanı üretilmez.
    """

    text = " | ".join(cells)

    name = None
    for cell in cells:
        candidate = clean(cell)
        if (
            len(candidate) >= 3
            and re.search(r"[A-Za-zÇĞİÖŞÜçğıöşü]", candidate)
            and not re.fullmatch(r"[\d\s.,()/-]+", candidate)
        ):
            name = candidate
            break

    if not name:
        return None

    weight = None
    handicap = None
    recent_form = None

    for cell in cells:
        val = number(cell)

        if val is not None and 40 <= val <= 70 and weight is None:
            weight = val

        if val is not None and 0 <= val <= 150 and handicap is None:
            if re.fullmatch(r"\d{1,3}", cell.strip()):
                handicap = val

        score = form_score(cell)
        if score is not None and len(re.findall(r"\d", cell)) >= 2:
            recent_form = score

    score = 0
    evidence = []

    if recent_form is not None:
        score += recent_form * 5
        evidence.append("son form")

    if handicap is not None:
        score += min(handicap, 100) * 0.25
        evidence.append("handikap")

    if weight is not None:
        # Kilo tek başına başarı göstergesi değildir.
        # Bu yüzden puana doğrudan eklenmez.
        evidence.append("kilo bilgisi mevcut")

    if not evidence:
        return None

    return {
        "name": name,
        "score": round(score, 2),
        "weight": weight,
        "handicap": handicap,
        "evidence": evidence
    }


def analyze_page(html):
    tables = find_race_tables(html)
    headings = find_race_headings(html)

    results = []

    for index, table in enumerate(tables):
        horses = []

        for cells in table:
            horse = analyze_horse(cells)
            if horse:
                horses.append(horse)

        # Aynı at ismini tekrar ekleme.
        unique = {}
        for horse in horses:
            unique[horse["name"]] = horse

        horses = list(unique.values())

        if len(horses) < 2:
            continue

        horses.sort(
            key=lambda x: x["score"],
            reverse=True
        )

        race_name = (
            headings[index]
            if index < len(headings)
            else f"{index + 1}. Koşu"
        )

        results.append({
            "race": race_name,
            "horses": horses
        })

    return results


def build_report(races):
    now = datetime.now().strftime("%d.%m.%Y %H:%M")

    lines = [
        f"TJK YARIŞ ANALİZ MASASI v{VERSION}",
        f"Tarih: {now}",
        "Veri kaynağı: TJK resmi yarış programı",
        "Tahminler istatistiksel ön değerlendirmedir.",
        "Kesin sonuç veya kazanç garantisi değildir.",
        "----------------------------"
    ]

    for race in races:
        lines.append("")
        lines.append(f"🏇 {race['race']}")

        for rank, horse in enumerate(race["horses"][:3], 1):
            lines.append(
                f"{rank}. {horse['name']} "
                f"| Puan: {horse['score']:.1f}"
            )

            if horse["handicap"] is not None:
                lines.append(
                    f"   Handikap: {horse['handicap']:.0f}"
                )

            if horse["weight"] is not None:
                lines.append(
                    f"   Kilo: {horse['weight']:.1f}"
                )

        if len(race["horses"]) >= 4:
            surprise = race["horses"][3]
            lines.append(
                f"Sürpriz izleme: {surprise['name']} "
                f"({surprise['score']:.1f})"
            )

        lines.append("----------------------------")

    return "\n".join(lines)


def main():
    print("TJK analiz sistemi başlatıldı.")

    state = load_state()

    try:
        html = get_page()
        races = analyze_page(html)

        if not races:
            message = (
                "TJK ANALİZ UYARISI\n"
                "Günlük program sayfasına erişildi ancak "
                "analiz edilebilir yarış tablosu bulunamadı.\n"
                "TJK sayfa yapısı değişmiş olabilir. "
                "Tahmin üretilmedi."
            )
            telegram(message)
            print(message)
            return

        report = build_report(races)
        fingerprint = hashlib.sha256(
            report.encode("utf-8")
        ).hexdigest()

        if fingerprint in state["sent"]:
            print("Bu rapor daha önce gönderilmiş.")
            return

        if telegram(report):
            state["sent"].append(fingerprint)
            state["sent"] = state["sent"][-100:]

            state["predictions"][fingerprint] = {
                "date": datetime.now().isoformat(),
                "races": races,
                "result_checked": False
            }

            save_state(state)
            print("Analiz raporu Telegram'a gönderildi.")

    except Exception as error:
        message = (
            "TJK ANALİZ SİSTEMİ HATASI\n"
            f"{type(error).__name__}: {str(error)[:700]}"
        )
        print(message)
        telegram(message)


if __name__ == "__main__":
    main()
