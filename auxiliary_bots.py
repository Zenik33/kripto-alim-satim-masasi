# -*- coding: utf-8 -*-
"""Bes Telegram botu icin ortak kripto tarama verisini raporlar.

Bu modul Binance taramasi yapmaz, sanal portfoyu degistirmez ve emir gondermez.
Yalnizca scanner.py tarafindan uretilen latest_scan.json dosyasini okur.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from telegram_archive import archive_sent_message_safely, telegram_message_metadata

DATA_FILE = "reports/crypto/latest_scan.json"
HEADERS = {"User-Agent": "Masa-Auxiliary-Bots/1.0"}


def money(value):
    try:
        return f"{float(value):.2f} TL"
    except (TypeError, ValueError):
        return "Hesaplanamadi"


def number(value, digits=2):
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "-"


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


def telegram_send(token, chat_id, message, bot_name='Kripto Yardimci Bot'):
    if not token or not chat_id:
        raise RuntimeError("Telegram token veya chat ID eksik.")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = split_telegram_message(message)
    for chunk_index, chunk in enumerate(chunks, 1):
        payload = urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": chunk,
            "disable_web_page_preview": "true",
        }).encode("utf-8")
        request = urllib.request.Request(url, data=payload, headers=HEADERS)
        with urllib.request.urlopen(request, timeout=25) as response:
            result = json.loads(response.read().decode("utf-8"))
        if not result.get("ok"):
            raise RuntimeError("Telegram API mesaj gonderimini onaylamadi.")
        message_id, sent_at = telegram_message_metadata(result)
        archive_sent_message_safely("reports/crypto/telegram_messages.jsonl", bot_name, chunk, message_id, sent_at, chunk_index, len(chunks))


def validate_scan_freshness(data, now=None, max_age_seconds=45 * 60):
    """Reject stale or malformed scanner snapshots before auxiliary reports."""
    if not isinstance(data, dict):
        raise RuntimeError("Kripto tarama snapshot'i nesne olmali.")
    raw_timestamp = data.get("generated_at")
    if not isinstance(raw_timestamp, str) or not raw_timestamp.strip():
        raise RuntimeError("Kripto tarama snapshot'inda generated_at yok.")
    try:
        generated_at = datetime.fromisoformat(raw_timestamp)
    except ValueError as exc:
        raise RuntimeError("Kripto tarama snapshot tarihi okunamadi.") from exc
    if generated_at.tzinfo is None or generated_at.utcoffset() is None:
        raise RuntimeError("Kripto tarama snapshot tarihi saat dilimi icermiyor.")

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now parametresi saat dilimli olmali.")
    age_seconds = (
        current.astimezone(timezone.utc)
        - generated_at.astimezone(timezone.utc)
    ).total_seconds()
    if age_seconds > max_age_seconds:
        raise RuntimeError(
            f"Kripto tarama verisi eski ({int(age_seconds // 60)} dakika); "
            "yardimci rapor gonderilmedi."
        )
    if age_seconds < -300:
        raise RuntimeError(
            "Kripto tarama tarihi gelecekte; yardimci rapor gonderilmedi."
        )
    if not isinstance(data.get("approved_candidates"), list):
        raise RuntimeError("Kripto snapshot aday listesi gecersiz.")
    if not isinstance(data.get("portfolio"), dict):
        raise RuntimeError("Kripto snapshot portfoy verisi gecersiz.")
    return data


def fetch_news():
    url = "https://www.coindesk.com/arc/outboundfeeds/rss/"
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=20) as response:
        raw = response.read()
    root = ET.fromstring(raw)
    items = []
    for item in root.findall(".//item")[:5]:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if title:
            items.append((title, link))
    return items


def report_haberci(token, chat_id):
    lines = ["\U0001f4f0 MASA HABERCI | Kripto haberleri"]
    try:
        items = fetch_news()
        if not items:
            lines.append("RSS kaynaginda su anda okunabilir haber bulunamadi.")
        else:
            for i, (title, link) in enumerate(items, 1):
                lines.append(f"{i}. {title}")
                if link:
                    lines.append(link)
    except Exception as exc:
        lines.append(f"Haber akisi su anda okunamadi: {type(exc).__name__}.")
        lines.append("Kaynak: CoinDesk RSS")
    lines.append("Haberler tek basina al/sat sinyali degildir.")
    telegram_send(token, chat_id, "\n".join(lines), "Masa Haberci")


def report_giris_cikis(token, chat_id, data):
    candidates = data.get("approved_candidates", [])
    lines = ["\U0001f4c8 MASA GIRIS-CIKIS | Onay bekleyen sinyaller"]
    if not candidates:
        lines.append("Bu taramada birlesik AL adayi cikmadi.")
    else:
        for item in candidates[:8]:
            lines.append(
                f"{item.get('symbol')}: puan {number(item.get('score'))} | "
                f"fiyat {number(item.get('price'), 8)} USDT | "
                f"stop {number(item.get('stop'), 8)} | "
                f"hedef {number(item.get('target'), 8)} | "
                f"net R/R {number(item.get('reward_risk'))}"
            )
    lines.extend([
        "Bunlar analiz onerileridir; otomatik gercek emir gonderilmez.",
        "Islem karari kullanici onayi gerektirir.",
        "Sinyal puani kazanc olasiligi degildir.",
    ])
    telegram_send(token, chat_id, "\n".join(lines), "Masa Giris-Cikis")


def shadow_performance_lines(data):
    """Show fee-adjusted outcomes plus pending cohorts and filter diagnostics."""
    stats_by_horizon = data.get("shadow_statistics", {})
    lines = []
    if not isinstance(stats_by_horizon, dict):
        return lines

    def safe_count(stats, key):
        value = stats.get(key, 0) if isinstance(stats, dict) else 0
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return 0
        return value

    def top_groups(mapping, limit=3):
        if not isinstance(mapping, dict):
            return []
        candidates = []
        for key, group in mapping.items():
            if not isinstance(key, str) or not isinstance(group, dict):
                continue
            count = safe_count(group, "count")
            pending = safe_count(group, "pending")
            missed = safe_count(group, "missed")
            invalid = safe_count(group, "invalid")
            total = count + pending + missed + invalid
            if total:
                candidates.append((total, key, group))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        return candidates[:limit]

    for horizon in ("4h", "12h", "24h"):
        stats = stats_by_horizon.get(horizon)
        if not isinstance(stats, dict):
            continue
        count = safe_count(stats, "count")
        pending = safe_count(stats, "pending")
        missed = safe_count(stats, "missed")
        invalid = safe_count(stats, "invalid")
        sample = stats.get("sample_strength", "belirsiz")
        if not isinstance(sample, str):
            sample = "belirsiz"

        interval = stats.get("win_rate_ci_95")
        if (
            isinstance(interval, (list, tuple))
            and len(interval) == 2
            and all(
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                for value in interval
            )
        ):
            ci_text = f"%{number(interval[0])}-%{number(interval[1])}"
        else:
            ci_text = "-"

        lines.append(
            f"Golge {horizon}: {count} olcum | "
            f"net basari %{number(stats.get('win_rate'))} "
            f"(GA95 {ci_text}) | ortalama net %{number(stats.get('average'))} | "
            f"PF {number(stats.get('profit_factor'))} | "
            f"bekleyen {pending} | kacirilan {missed} | "
            f"bozuk {invalid} | orneklem {sample}"
        )

        cohorts = stats.get("cohorts", {})
        if isinstance(cohorts, dict):
            for key, label in (
                ("approved", "Onayli"),
                ("rejected_near_miss", "Yakin red"),
            ):
                cohort = cohorts.get(key)
                if not isinstance(cohort, dict):
                    continue
                cohort_count = safe_count(cohort, "count")
                cohort_pending = safe_count(cohort, "pending")
                cohort_missed = safe_count(cohort, "missed")
                if cohort_count or cohort_pending or cohort_missed:
                    lines.append(
                        f"  {label}: {cohort_count} olcum, "
                        f"{cohort_pending} bekleyen, {cohort_missed} kacirilan"
                    )

        if horizon == "4h":
            for key, label in (
                ("score_bands", "Puan"),
                ("rejection_reasons", "Red nedeni"),
                ("market_regimes", "Rejim"),
            ):
                groups = top_groups(stats.get(key, {}), limit=3)
                for _, group_name, group in groups:
                    lines.append(
                        f"  {label} {group_name}: "
                        f"{safe_count(group, 'count')} olcum, "
                        f"{safe_count(group, 'pending')} bekleyen, "
                        f"{safe_count(group, 'missed')} kacirilan"
                    )

    return lines


def report_supheci(token, chat_id, data):
    candidates = data.get("approved_candidates", [])
    lines = ["\U0001f50e MASA SUPHECI | Sinyal denetimi"]
    lines.append(f"Strateji: {data.get('strategy_version', 'unknown')}")
    lines.append(f"BTC piyasa rejimi: {data.get('market_regime', 'unknown')}")
    lines.extend(shadow_performance_lines(data))
    if not candidates:
        lines.append("Denetlenecek onayli aday yok.")
    for item in candidates[:10]:
        flags = []
        weekly = item.get("weekly_score")
        if weekly is None:
            flags.append("haftalik veri yok")
        daily = item.get("daily_score")
        four = item.get("four_hour_score")
        if daily is not None and four is not None and abs(float(daily) - float(four)) >= 20:
            flags.append("gunluk/4s puan farki yuksek")
        rr = item.get("reward_risk")
        if rr is not None and float(rr) < 1.30:
            flags.append("odul/risk esige yakin")
        if not flags:
            flags.append("belirgin ek celiski yok")
        lines.append(
            f"{item.get('symbol')} ({number(item.get('score'))}): "
            + ", ".join(flags)
        )
    lines.append("Bu denetim sinyali garanti etmez; son karar kullanicidadir.")
    telegram_send(token, chat_id, "\n".join(lines), "Masa Supheci")


def report_risk(token, chat_id, data):
    p = data.get("portfolio", {})
    snap = p.get("snapshot", {})
    positions = p.get("positions", {})
    lines = [
        "\U0001f6e1 MASA RISK | Sanal portfoy kontrolu",
        f"Toplam deger: {money(snap.get('equity'))}",
        f"Nakit: {money(p.get('cash'))}",
        f"Acik pozisyon: {len(positions)}",
        f"Gunluk degisim: %{number(p.get('daily_change_percent'))}",
        f"Gunluk zarar kilidi: {'AKTIF' if p.get('daily', {}).get('locked') else 'PASIF'}",
        f"Muhasebe donduruldu: {'EVET' if p.get('accounting_frozen') else 'HAYIR'}",
        f"Pozisyon yonetimi: {'ACIK' if p.get('management_allowed') else 'DURDURULDU'}",
    ]
    anomalies = snap.get("anomalies", [])
    if anomalies:
        lines.append("FIYAT ANOMALISI: " + ", ".join(str(x.get("symbol", "?")) for x in anomalies))
    if p.get("daily", {}).get("locked") or p.get("accounting_frozen") or anomalies:
        lines.append("UYARI: Risk/guvenlik kontrolu nedeniyle yeni sanal islem acilmasin.")
    else:
        lines.append("Tarama snapshot'inda kritik guvenlik kilidi gorunmuyor.")
    lines.append("Bu bot gercek emir gondermez.")
    telegram_send(token, chat_id, "\n".join(lines), "Masa Risk")


def report_gunlukcu(token, chat_id, data):
    p = data.get("portfolio", {})
    perf = p.get("performance", {})
    lines = [
        "\U0001f4ca MASA GUNLUKCU | Performans ozeti",
        f"Baslangic sermayesi: {money(p.get('initial_balance'))}",
        f"Nakit: {money(p.get('cash'))}",
        f"Gerceklesmis sonuc: {money(p.get('realized_pnl_total'))}",
        f"Kapanan sanal islem: {perf.get('total', 0)}",
        f"Kazanan / kaybeden: {perf.get('wins', 0)} / {perf.get('losses', 0)}",
        f"Basari orani: %{number(perf.get('win_rate'))}",
        f"Kar faktoru: {number(perf.get('profit_factor'), 3)}",
        f"Bugunku portfoy degisimi: %{number(p.get('daily_change_percent'))}",
        "Bu rapor sanal portfoy verisidir; gercek hesap bakiyesi degildir.",
    ]
    lines.extend(shadow_performance_lines(data))
    telegram_send(token, chat_id, "\n".join(lines), "Masa Gunlukcu")


SCHEDULE_FILE = "reports/crypto/auxiliary_schedule_state.json"


def load_schedule_state():
    if not os.path.exists(SCHEDULE_FILE):
        return {}
    try:
        with open(SCHEDULE_FILE, "r", encoding="utf-8") as file:
            value = json.load(file)
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_schedule_state(state):
    os.makedirs(os.path.dirname(SCHEDULE_FILE), exist_ok=True)
    temporary = SCHEDULE_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)
    os.replace(temporary, SCHEDULE_FILE)


def main():
    if not os.path.exists(DATA_FILE):
        raise FileNotFoundError(f"{DATA_FILE} bulunamadi; once scanner.py calismali.")
    with open(DATA_FILE, "r", encoding="utf-8") as file:
        data = validate_scan_freshness(json.load(file))

    now = datetime.now(timezone.utc)
    today_key = now.strftime("%Y-%m-%d")
    news_bucket = now.strftime("%Y-%m-%d-") + str((now.hour // 4) * 4).zfill(2)
    schedule = load_schedule_state()
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    # Haberci: 4 saatlik UTC diliminde bir kez.
    # Gunlukcu: UTC takvim gununde bir kez.
    # Giris-Cikis, Supheci ve Risk: her basarili taramada.
    bots = [
        ("GIRISCIKIS_BOT_TOKEN", "Masa Giris-Cikis",
         lambda t: report_giris_cikis(t, chat_id, data), None, None),
        ("SUPHECI_BOT_TOKEN", "Masa Supheci",
         lambda t: report_supheci(t, chat_id, data), None, None),
        ("RISK_BOT_TOKEN", "Masa Risk",
         lambda t: report_risk(t, chat_id, data), None, None),
        ("HABERCI_BOT_TOKEN", "Masa Haberci",
         lambda t: report_haberci(t, chat_id),
         "haberci_bucket", news_bucket),
        ("GUNLUKCU_BOT_TOKEN", "Masa Gunlukcu",
         lambda t: report_gunlukcu(t, chat_id, data),
         "gunlukcu_date", today_key),
    ]

    failures = []
    for env_name, label, action, state_key, due_value in bots:
        if state_key and schedule.get(state_key) == due_value:
            print(f"{label}: bu zaman diliminde zaten gonderildi; atlandi.")
            continue
        token = os.getenv(env_name)
        try:
            action(token)
            print(f"{label}: mesaj gonderildi.")
            if state_key:
                schedule[state_key] = due_value
                save_schedule_state(schedule)
        except Exception as exc:
            failures.append(label)
            print(f"{label}: GONDERIM HATASI ({type(exc).__name__}).")

    if failures:
        # A helper-bot delivery failure must not discard the main scanner's
        # already-updated virtual portfolio/state. Failed scheduled reports
        # are deliberately not marked as sent, so the next run retries them.
        print(
            "UYARI: Bazi yardimci bot mesajlari gonderilemedi: "
            + ", ".join(failures)
            + ". Ana tarama kayitlari korunacak; uygun raporlar sonraki "
              "calismada yeniden denenecek."
        )
    else:
        print("Yardimci bot raporlari tamamlandi.")
    return failures


if __name__ == "__main__":
    main()
