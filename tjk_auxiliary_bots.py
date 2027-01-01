# -*- coding: utf-8 -*-
"""TJK analizinin ortak sonucunu bes Telegram botuna dagitir.
Bu dosya yeni tahmin uretmez, bahis yapmaz ve tjk_state.json dosyasini degistirmez.
"""
import hashlib
import json
import math
import os
from datetime import datetime, timezone

from urllib.parse import urlencode
from urllib.request import Request, urlopen

from telegram_archive import archive_sent_message_safely, telegram_message_metadata

STATE_FILE = "tjk_state.json"
SCHEDULE_FILE = "reports/tjk/auxiliary_schedule_state.json"
HEADERS = {"User-Agent": "TJK-Auxiliary-Bots/1.0"}
SUPPORTED_TRACK_NAMES = frozenset({
    "ADANA", "ANKARA", "ANTALYA", "BURSA", "ISTANBUL", "IZMIR", "KOCAELI",
})


def split_telegram_message(message, max_units=3900):
    """Split text below Telegram's limit using UTF-16 code units.

    Telegram's message/entity offsets use UTF-16 units. Counting Python
    characters alone can underestimate emoji-heavy messages. Prefer line
    boundaries, but hard-split unusually long single lines without losing text.
    """
    if not isinstance(message, str):
        raise TypeError("Telegram mesaji metin olmali.")
    if (
        not isinstance(max_units, int)
        or isinstance(max_units, bool)
        or max_units < 1
    ):
        raise ValueError("Telegram mesaj siniri pozitif tam sayi olmali.")

    chunks = []
    start = 0
    while start < len(message):
        units = 0
        end = start
        while end < len(message):
            char_units = 2 if ord(message[end]) > 0xFFFF else 1
            if units + char_units > max_units:
                break
            units += char_units
            end += 1

        if end == len(message):
            chunks.append(message[start:end])
            break

        # Prefer a nearby newline; include it in the preceding chunk so
        # joining the chunks reproduces the original message byte-for-byte.
        newline = message.rfind("\n", start + 1, end)
        if newline >= start + min(1000, max_units // 2):
            end = newline + 1

        # A single astral character cannot exceed a positive limit of one
        # UTF-16 unit only if it is two units; reject that impossible case.
        if end == start:
            raise ValueError("Mesaj siniri tek bir Unicode karakterinden kucuk.")
        chunks.append(message[start:end])
        start = end

    return chunks


def telegram_send(token, chat_id, message, bot_name='TJK Yardimci Bot'):
    if not token or not chat_id:
        raise RuntimeError("Telegram token veya chat ID eksik.")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = split_telegram_message(message)
    for chunk_index, chunk in enumerate(chunks, 1):
        payload = urlencode({
            "chat_id": chat_id,
            "text": chunk,
            "disable_web_page_preview": "true",
        }).encode("utf-8")
        req = Request(url, data=payload, headers=HEADERS)
        with urlopen(req, timeout=25) as response:
            result = json.loads(response.read().decode("utf-8"))
        if not result.get("ok"):
            raise RuntimeError("Telegram API mesaj gonderimini onaylamadi.")
        message_id, sent_at = telegram_message_metadata(result)
        archive_sent_message_safely("reports/tjk/telegram_messages.jsonl", bot_name, chunk, message_id, sent_at, chunk_index, len(chunks))


def message_fingerprint(message):
    return hashlib.sha256(message.encode('utf-8')).hexdigest()


def should_send_message(schedule, bot_key, message):
    return schedule.get('message_hash_' + bot_key) != message_fingerprint(message)


def load_schedule():
    try:
        with open(SCHEDULE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_schedule(data):
    os.makedirs(os.path.dirname(SCHEDULE_FILE), exist_ok=True)
    temp = SCHEDULE_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(temp, SCHEDULE_FILE)


def track_items(state):
    details = state.get("track_details", {})
    statuses = state.get("status", {})
    names = list(dict.fromkeys(list(statuses.keys()) + list(details.keys())))
    return [(name, statuses.get(name, "Durum bilgisi yok."), details.get(name, {})) for name in names]


def validate_state_freshness(state, now=None, max_age_seconds=45 * 60):
    """Eski/bozuk analiz durumunun yardimci botlara guncel diye dagitilmasini engeller."""
    if not isinstance(state, dict):
        raise RuntimeError("TJK durum dosyasi gecersiz: kok veri nesne olmali.")
    raw_date = state.get("date")
    if not isinstance(raw_date, str) or not raw_date.strip():
        raise RuntimeError("TJK durum dosyasinda analiz tarihi yok; yardimci rapor durduruldu.")
    try:
        generated_at = datetime.fromisoformat(raw_date)
    except ValueError as exc:
        raise RuntimeError("TJK durum dosyasindaki analiz tarihi okunamadi.") from exc
    if generated_at.tzinfo is None or generated_at.utcoffset() is None:
        raise RuntimeError("TJK analiz tarihi saat dilimi icermiyor; yardimci rapor durduruldu.")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now parametresi saat dilimli olmali.")
    age_seconds = (current.astimezone(timezone.utc) - generated_at.astimezone(timezone.utc)).total_seconds()
    if age_seconds > max_age_seconds:
        raise RuntimeError(
            f"TJK analiz verisi eski ({int(age_seconds // 60)} dakika); yeni analiz olmadan rapor gonderilmedi."
        )
    if age_seconds < -300:
        raise RuntimeError("TJK analiz tarihi gelecekte; yardimci rapor gonderilmedi.")
    statuses = state.get("status")
    details = state.get("track_details")
    if not isinstance(statuses, dict) or not isinstance(details, dict):
        raise RuntimeError("TJK durum dosyasi eksik/bozuk; yardimci rapor gonderilmedi.")
    if any(not isinstance(name, str) or not isinstance(value, str) for name, value in statuses.items()):
        raise RuntimeError("TJK hipodrom durum alanlari gecersiz; yardimci rapor gonderilmedi.")
    if any(not isinstance(name, str) or not isinstance(detail, dict) for name, detail in details.items()):
        raise RuntimeError("TJK hipodrom detaylari gecersiz; yardimci rapor gonderilmedi.")
    unknown_tracks = (set(statuses) | set(details)) - SUPPORTED_TRACK_NAMES
    if unknown_tracks:
        raise RuntimeError(
            "TJK durum dosyasinda desteklenmeyen hipodrom(lar) var: "
            + ", ".join(sorted(unknown_tracks))
        )
    if set(statuses) != set(details):
        raise RuntimeError("TJK hipodrom durum listesi ile detay listesi uyusmuyor.")

    # Ana rapordaki toplamlar ile hipodrom bazli detaylarin birbirini
    # dogruladigindan emin ol. Eksik/uyusmayan toplamlar sessizce dagitilmaz.
    for total_key in ("race_count", "horse_count"):
        if total_key in state and (
            not isinstance(state[total_key], int)
            or isinstance(state[total_key], bool)
            or state[total_key] < 0
        ):
            raise RuntimeError(f"TJK genel {total_key} alani gecersiz.")
    for name, detail in details.items():
        source_kind = detail.get("source_kind")
        if source_kind is not None and source_kind not in ("HTML", "PDF", "UNAVAILABLE", "NOT_PUBLISHED", "NOT_SCHEDULED"):
            raise RuntimeError(f"TJK {name} kaynak turu gecersiz.")
        if "source_url" in detail and not isinstance(detail["source_url"], str):
            raise RuntimeError(f"TJK {name} kaynak adresi gecersiz.")
        for count_key in ("race_count", "horse_count", "coupon_count"):
            if count_key in detail and (
                not isinstance(detail[count_key], int)
                or isinstance(detail[count_key], bool)
                or detail[count_key] < 0
            ):
                raise RuntimeError(f"TJK {name} {count_key} alani gecersiz.")
        if "coupon_count" in detail and (
            not isinstance(detail.get("coupons", []), list)
            or detail["coupon_count"] != len(detail.get("coupons", []))
        ):
            raise RuntimeError(f"TJK {name} kupon sayisi ile kupon listesi uyusmuyor.")

    # Her durum kaydi icin detay mevcutsa, ust toplamlarin tam eslesmesini iste.
    if details and all(name in details for name in statuses):
        for total_key in ("race_count", "horse_count"):
            if total_key in state:
                detail_total = sum(
                    detail.get(total_key, 0)
                    for detail in details.values()
                )
                if detail_total != state[total_key]:
                    raise RuntimeError(
                        f"TJK genel {total_key} ({state[total_key]}) ile "
                        f"hipodrom toplami ({detail_total}) uyusmuyor."
                    )

    for name, detail in details.items():
        coupons = detail.get("coupons", [])
        pair = detail.get("strongest_ordered_pair")
        if not isinstance(coupons, list) or (pair is not None and not isinstance(pair, dict)):
            raise RuntimeError(f"TJK {name} detaylarinda kupon/ikili veri yapisi gecersiz.")
        for coupon in coupons:
            if not isinstance(coupon, dict) or not isinstance(coupon.get("legs"), list) or not coupon["legs"]:
                raise RuntimeError(f"TJK {name} kupon verisi gecersiz.")
            combinations = coupon.get("combinations")
            cost = coupon.get("cost")
            if (
                not isinstance(combinations, int)
                or isinstance(combinations, bool)
                or combinations < 1
                or combinations > 80
            ):
                raise RuntimeError(f"TJK {name} kupon kombinasyon sayisi gecersiz veya 80 sinirini asiyor.")
            if (
                not isinstance(cost, (int, float))
                or isinstance(cost, bool)
                or not math.isfinite(cost)
                or cost < 0
                or cost > 100.0001
            ):
                raise RuntimeError(f"TJK {name} kupon maliyeti gecersiz veya 100 TL butce sinirini asiyor.")
            for numeric_key in ("coupon_number", "start_number"):
                if numeric_key in coupon and (
                    not isinstance(coupon[numeric_key], int)
                    or isinstance(coupon[numeric_key], bool)
                    or coupon[numeric_key] < 1
                ):
                    raise RuntimeError(f"TJK {name} kupon {numeric_key} alani gecersiz.")
            for leg in coupon["legs"]:
                if (
                    not isinstance(leg, dict)
                    or not isinstance(leg.get("race_number"), int)
                    or isinstance(leg.get("race_number"), bool)
                    or leg["race_number"] < 1
                    or not isinstance(leg.get("horses"), list)
                    or not leg["horses"]
                ):
                    raise RuntimeError(f"TJK {name} kupon ayagi gecersiz.")
                leg_numbers = []
                for horse in leg["horses"]:
                    if (
                        not isinstance(horse, dict)
                        or not isinstance(horse.get("number"), int)
                        or isinstance(horse.get("number"), bool)
                        or horse.get("number") < 1
                        or not isinstance(horse.get("name"), str)
                        or not horse.get("name").strip()
                    ):
                        raise RuntimeError(f"TJK {name} kupon at bilgisi gecersiz.")
                    leg_numbers.append(horse["number"])
                if len(set(leg_numbers)) != len(leg_numbers):
                    raise RuntimeError(f"TJK {name} kupon ayaginda at numaralari tekrar ediyor.")
        if pair is not None:
            race_number = pair.get("race_number")
            if not isinstance(race_number, int) or isinstance(race_number, bool) or race_number < 1:
                raise RuntimeError(f"TJK {name} sirali ikili kosu numarasi gecersiz.")
            pair_horse_numbers = []
            for key in ("first", "second", "alternative"):
                horse = pair.get(key)
                if (
                    not isinstance(horse, dict)
                    or not isinstance(horse.get("number"), int)
                    or isinstance(horse.get("number"), bool)
                    or horse.get("number") < 1
                    or not isinstance(horse.get("name"), str)
                    or not horse.get("name").strip()
                ):
                    raise RuntimeError(f"TJK {name} sirali ikili verisi eksik.")
                pair_horse_numbers.append(horse["number"])
            if len(set(pair_horse_numbers)) != 3:
                raise RuntimeError(f"TJK {name} sirali ikilide at numaralari tekrar ediyor.")
    return state


def report_haberci(state):
    lines = [
        "📰 MASA HABERCI | TJK program bilgilendirmesi",
        f"Tarih: {state.get('date', '-')}",
    ]
    for name, status, detail in track_items(state):
        source_kind = detail.get("source_kind") if isinstance(detail, dict) else None
        if source_kind == "PDF":
            source_label = "TJK resmi PDF"
        elif source_kind == "HTML":
            source_label = "tjkbulten.com"
        elif source_kind == "UNAVAILABLE":
            source_label = "HTML ve resmi PDF kaynaklari basarisiz"
        elif source_kind == "NOT_PUBLISHED":
            source_label = "Resmi program PDF'i bulunamadi (404); tekrar denenecek"
        elif source_kind == "NOT_SCHEDULED":
            source_label = "TJK resmi yillik takvimine gore sezon disi"
        else:
            source_label = "Kaynak dogrulanamadi"
        lines.append(f"{name}: {status} | Kaynak: {source_label}")
    lines.extend([
        "Bu mesaj program/veri akis bilgilendirmesidir; bahis veya tahmin garantisi degildir.",
        "Kaynak bilgisi hipodrom bazinda gosterilir; dogrulanamayan kaynak varsayilmaz.",
    ])
    return "\n".join(lines)


def report_giris_cikis(state):
    lines = [
        "🏇 MASA GIRIS-CIKIS | TJK kupon ve sirali ikili onerileri",
        "Asagidakiler yalnizca ornek analizdir; gercek bahis oynanmaz.",
    ]
    any_item = False
    for name, status, detail in track_items(state):
        pair = detail.get("strongest_ordered_pair")
        coupons = detail.get("coupons", [])
        if not pair and not coupons:
            continue
        any_item = True
        lines.append(f"\n{name}")
        if pair:
            lines.append(
                f"En guclu Sirali Ikili: {pair['race_number']}. kosu | "
                f"1) {pair['first']['number']} {pair['first']['name']} "
                f"> 2) {pair['second']['number']} {pair['second']['name']} "
                f"| Alternatif: {pair['alternative']['number']} {pair['alternative']['name']}"
            )
        else:
            lines.append("Guven/veri kosullarini karsilayan Sirali Ikili bulunamadi.")
        for coupon in coupons:
            lines.append(
                f"Altılı #{coupon.get('coupon_number', '-')}: "
                f"{coupon.get('start_number')}. kosu baslangicli | "
                f"{coupon.get('combinations', 0)} kombinasyon | "
                f"{coupon.get('cost', 0):.2f} TL / bagimsiz 100 TL butce"
            )
            for leg in coupon.get("legs", []):
                horses = ", ".join(
                    f"{h['number']}-{h['name']}" for h in leg.get("horses", [])
                )
                lines.append(f"  {leg.get('race_number')}. kosu: {horses}")
    if not any_item:
        lines.append("Bu taramada gecerli Altılı kuponu veya Sirali Ikili adayi olusmadi.")
    lines.extend([
        "Her Altılı kuponun ornek butcesi birbirinden bagimsiz 100 TL'dir.",
        "Sirali Ikili icin birinci/ikinci sira ve tek alternatif gosterilir; fiyat yazilmaz.",
        "Puanlar kazanma olasiligi degildir. Gercek bahis oynanmaz.",
    ])
    return "\n".join(lines)


def report_supheci(state):
    lines = ["🔎 MASA SUPHECI | TJK veri ve tahmin denetimi"]
    warnings = []
    for name, status, detail in track_items(state):
        if "hata" in str(status).lower() or "okunamad" in str(status).lower() or "doğrulanamad" in str(status).lower():
            warnings.append(f"{name}: kaynak/veri sorunu - {status}")
        if detail:
            if detail.get("source_kind") == "NOT_PUBLISHED":
                warnings.append(
                    f"{name}: resmi program PDF'i bulunamadi; tahmin uretilmedi."
                )
            elif detail.get("race_count", 0) == 0:
                warnings.append(f"{name}: dogrulanmis kosu yok")
            if detail.get("sixfold_starts") and not detail.get("coupons"):
                warnings.append(f"{name}: Altılı baslangici var ancak kupon olusmamis")
            if detail.get("race_count", 0) and not detail.get("strongest_ordered_pair"):
                warnings.append(f"{name}: veri/gap esiklerini gecen Sirali Ikili yok")
            for coupon in detail.get("coupons", []):
                if coupon.get("combinations", 0) > 80:
                    warnings.append(f"{name}: Altılı #{coupon.get('coupon_number')} 80 kombinasyon sinirini asiyor")
                if coupon.get("cost", 0) > 100.0001:
                    warnings.append(f"{name}: Altılı #{coupon.get('coupon_number')} 100 TL butceyi asiyor")
    if warnings:
        lines.extend(f"⚠️ {item}" for item in warnings[:20])
    else:
        lines.append("Kayitli TJK durumunda belirgin veri/butce ihlali gorulmedi.")
    lines.append("Bu denetim tahminin dogru cikacagini garanti etmez.")
    return "\n".join(lines)


def report_risk(state):
    coupons = []
    for name, _, detail in track_items(state):
        for coupon in detail.get("coupons", []):
            coupons.append((name, coupon))
    total_cost = sum(float(c.get("cost", 0) or 0) for _, c in coupons)
    violations = [
        (name, c) for name, c in coupons
        if float(c.get("cost", 0) or 0) > 100.0001 or int(c.get("combinations", 0) or 0) > 80
    ]
    lines = [
        "🛡 MASA RISK | TJK ornek butce kontrolu",
        f"Dogrulanan kosu: {state.get('race_count', 0)}",
        f"Okunan at: {state.get('horse_count', 0)}",
        f"Olusan Altılı kuponu: {len(coupons)}",
        f"Kupon maliyetleri toplami (bagimsiz kuponlar): {total_cost:.2f} TL",
        "Bu toplam tek bir bahis butcesi degildir; her kuponun 100 TL limiti ayri uygulanir.",
        "Kombinasyon siniri: kupon basina en fazla 80.",
    ]
    if violations:
        lines.append("UYARI: Butce/kombinasyon siniri asimi tespit edildi.")
        for name, c in violations:
            lines.append(f"{name} Altılı #{c.get('coupon_number')}: {c.get('combinations')} kombinasyon, {c.get('cost')} TL")
    else:
        lines.append("Kayitli kuponlarda 100 TL ve 80 kombinasyon sinirlari korunuyor.")
    lines.append("Gercek bahis veya para transferi yapilmaz.")
    return "\n".join(lines)


def report_gunlukcu(state):
    lines = [
        "📊 MASA GUNLUKCU | TJK gunluk analiz ozeti",
        f"Tarih: {state.get('date', '-')}",
        f"Toplam dogrulanan kosu: {state.get('race_count', 0)}",
        f"Toplam okunan at: {state.get('horse_count', 0)}",
    ]
    total_coupons = 0
    for name, status, detail in track_items(state):
        count = len(detail.get("coupons", []))
        total_coupons += count
        lines.append(f"{name}: {status} | olusan Altılı: {count}")
    lines.append(f"Toplam olusan ornek Altılı: {total_coupons}")
    lines.append("Bu rapor analiz/veri ozetidir; gercek bahis veya kazanc kaydi degildir.")
    return "\n".join(lines)


def main():
    if not os.path.exists(STATE_FILE):
        raise FileNotFoundError("tjk_state.json bulunamadi; once tjk_analiz.py calismali.")
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        state = validate_state_freshness(json.load(f))

    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    bucket = now.strftime("%Y-%m-%d-") + str((now.hour // 4) * 4).zfill(2)
    schedule = load_schedule()
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    bots = [
        ("GIRISCIKIS_BOT_TOKEN", "Masa Giris-Cikis", lambda: report_giris_cikis(state), None, None),
        ("SUPHECI_BOT_TOKEN", "Masa Supheci", lambda: report_supheci(state), None, None),
        ("RISK_BOT_TOKEN", "Masa Risk", lambda: report_risk(state), None, None),
        ("HABERCI_BOT_TOKEN", "Masa Haberci", lambda: report_haberci(state), "haberci_bucket", bucket),
        ("GUNLUKCU_BOT_TOKEN", "Masa Gunlukcu", lambda: report_gunlukcu(state), "gunlukcu_date", today),
    ]

    failures = []
    for env_name, label, build_message, state_key, due_value in bots:
        if state_key and schedule.get(state_key) == due_value:
            print(f"{label}: bu zaman diliminde zaten gonderildi; atlandi.")
            continue
        try:
            message = build_message()
            if not should_send_message(schedule, env_name, message):
                print(f"{label}: ayni icerik daha once gonderilmis; tekrar atlandi.")
                continue
            telegram_send(os.getenv(env_name, "").strip(), chat_id, message, label)
            print(f"{label}: TJK mesaji gonderildi.")
            schedule["message_hash_" + env_name] = message_fingerprint(message)
            if state_key:
                schedule[state_key] = due_value
            save_schedule(schedule)
        except Exception as exc:
            failures.append(label)
            print(f"{label}: GONDERIM HATASI ({type(exc).__name__}: {exc})")

    if failures:
        raise RuntimeError("TJK mesaj gonderilemeyen botlar: " + ", ".join(failures))
    print("TJK yardimci bot raporlari tamamlandi.")


if __name__ == "__main__":
    main()
