# -*- coding: utf-8 -*-
# ============================================================
# TJK ANALIZ BOTU v3.20
# v2.4 VERI CEKME VE TELEGRAM YAPISI KORUNDU
# DUZELTILENLER:
# - HP yapay min-max normalizasyonu kaldirildi
# - Son formda en yeni yaris en yuksek agirlikta
# - Az form verisine guven cezasi
# - Dogrulanmamis Puan sutunu skorlamadan cikarildi
# - Gecerli olmayan Altılı baslangiclari elendi
# - Sirali ikili seciminde ilk iki at araligi dikkate alindi
# - Form alaninda yil/blok ayiracli degerler guvenli okunur
# - Her Altılı icin bagimsiz 100 TL butce
# - Gercek bahis yoktur
# - HTML erişimi/ayrıştırması başarısızsa doğrulanmış resmî PDFOzet yedeği kullanılır
# - Canlı Türkçe tarih slug'ları program ve sonuç PDF adreslerinde desteklenir
# ============================================================

import os
import re
import json
import time
import hashlib
import math
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import pymupdf as fitz

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from telegram_archive import archive_sent_message_safely, telegram_message_metadata
from urllib.parse import quote
from bs4 import BeautifulSoup

def archive_pre_race_predictions(
    track_slug,
    races,
    coupons,
    pair,
    now,
    root="reports/tjk/predictions",
):
    """
    Her kosu icin, start saatinden onceki ilk tahmini degistirilemez kaydeder.
    Sonradan gelen bulten degisiklikleri onceki tahmin kaydini ezmez.
    """
    archived = 0
    # Beklenmeyen API/parser tipleri rapor arşivleme adımını düşürmesin.
    if not isinstance(races, (list, tuple)):
        races = []
    if not isinstance(coupons, (list, tuple)):
        coupons = []

    pair_race_number = None
    if isinstance(pair, dict):
        pair_race = pair.get("race")
        pair_first = pair.get("first")
        pair_second = pair.get("second")
        pair_alternative = pair.get("alternative")
        if (
            isinstance(pair_race, dict)
            and isinstance(pair_first, dict)
            and isinstance(pair_second, dict)
            and isinstance(pair_alternative, dict)
        ):
            candidate_race_number = pair_race.get("number")
            candidate_horse_numbers = [
                pair_first.get("number"),
                pair_second.get("number"),
                pair_alternative.get("number"),
            ]
            # Arşive yalnızca yarış ve üç at numarası açıkça geçerliyse yaz.
            # bool, Python'da int alt sınıfı olduğu için ayrıca reddedilir.
            if (
                _is_plain_int(candidate_race_number)
                and candidate_race_number > 0
                and all(
                    _is_plain_int(number) and number > 0
                    for number in candidate_horse_numbers
                )
                and len(set(candidate_horse_numbers)) == 3
            ):
                pair_race_number = candidate_race_number

    coupon_legs = {}
    for coupon in coupons or []:
        if not isinstance(coupon, dict):
            continue

        coupon_number = coupon.get("coupon_number")
        start_number = coupon.get("start_number")
        coupon_races = coupon.get("races")
        coupon_picks = coupon.get("picks")
        if (
            not _is_plain_int(coupon_number)
            or coupon_number < 1
            or not _is_plain_int(start_number)
            or start_number < 1
            or not isinstance(coupon_races, list)
            or not isinstance(coupon_picks, list)
            or len(coupon_races) != 6
            or len(coupon_picks) != 6
        ):
            continue

        validated_legs = []
        valid_coupon = True
        for race, picks in zip(coupon_races, coupon_picks):
            if (
                not isinstance(race, dict)
                or not isinstance(picks, list)
                or any(not isinstance(horse, dict) for horse in picks)
            ):
                valid_coupon = False
                break
            number = race.get("number")
            selected_numbers = [
                horse.get("number")
                for horse in picks
            ]
            if (
                not _is_plain_int(number)
                or number < 1
                or not selected_numbers
                or any(
                    not _is_plain_int(value) or value < 1
                    for value in selected_numbers
                )
                or len(selected_numbers) != len(set(selected_numbers))
            ):
                valid_coupon = False
                break
            validated_legs.append((number, selected_numbers))

        expected_races = list(range(start_number, start_number + 6))
        actual_races = [number for number, _ in validated_legs]
        if not valid_coupon or actual_races != expected_races:
            continue

        for number, selected_numbers in validated_legs:
            coupon_legs.setdefault(number, []).append({
                "coupon_number": coupon_number,
                "start_number": start_number,
                "race_number": number,
                "selected_numbers": selected_numbers,
            })

    for race in races:
        if not isinstance(race, dict):
            continue
        if race.get("data_warning"):
            continue

        race_number = race.get("number")
        race_time = str(race.get("time") or "").strip()
        if not _is_plain_int(race_number) or race_number < 1 or not re.fullmatch(
            r"\d{1,2}:\d{2}", race_time
        ):
            continue

        try:
            parsed_time = datetime.strptime(race_time, "%H:%M").time()
        except ValueError:
            continue

        scheduled_start = datetime.combine(
            now.date(),
            parsed_time,
            tzinfo=now.tzinfo,
        )
        if scheduled_start <= now:
            continue

        directory = os.path.join(
            root,
            now.strftime("%Y-%m-%d"),
            track_slug,
        )
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"{race_number:02d}.json")

        # Bir kosunun ilk zamaninda kaydedilen tahmini asla ezme.
        if os.path.exists(path):
            continue

        ranked = [
            horse for horse in race.get("horses", [])
            if isinstance(horse, dict)
            and has_rankable_data(horse)
        ]
        ranked.sort(
            key=lambda horse: horse["score"],
            reverse=True,
        )

        snapshot = {
            "schema_version": 1,
            "date": now.strftime("%Y-%m-%d"),
            "track": track_slug,
            "race_number": race_number,
            "scheduled_start": scheduled_start.isoformat(),
            "captured_at": now.isoformat(),
            "source": race.get("source"),
            # Yarış koşulları, geçmiş tahmin performansını sonradan
            # pist ve mesafe bazında ayırabilmek için tahmin anında sabitlenir.
            "surface": race.get("surface"),
            "distance": race.get("distance"),
            "race_type": race.get("race_type"),
            "horses": [
                {
                    "number": horse.get("number"),
                    "name": horse.get("name"),
                    "score": horse.get("score"),
                    "hp": horse.get("hp"),
                    "form": horse.get("form"),
                    "data_confidence": horse.get("data_confidence"),
                }
                for horse in ranked
            ],
            "ordered_pair": (
                {
                    "first": pair["first"].get("number"),
                    "second": pair["second"].get("number"),
                    "alternative": pair["alternative"].get("number"),
                }
                if pair_race_number == race_number
                else None
            ),
            "sixfold_legs": coupon_legs.get(race_number, []),
        }

        temporary_path = path + ".tmp"
        try:
            with open(temporary_path, "w", encoding="utf-8") as file:
                json.dump(
                    snapshot,
                    file,
                    ensure_ascii=False,
                    indent=2,
                )
            os.replace(temporary_path, path)
            archived += 1
        finally:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)

    return archived



def _is_plain_int(value):
    """bool degerlerini sayisal at/sira kimligi olarak kabul etme."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value):
    """Buyuk tamsayilarda OverflowError olusturmadan sonluluk denetle."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def parse_race_results(html):
    """
    Sonuc tablosundan yayinlanan bitiris sirasini ve at numaralarini okur.
    Eksik, tekrarlanan veya tanimlanamayan tabloyu kabul etmez.
    """
    soup = BeautifulSoup(html, "html.parser")

    for table in soup.find_all("table"):
        header_row = table.find("tr")
        if not header_row:
            continue

        headers = [
            clean_text(cell.get_text(" ", strip=True))
            for cell in header_row.find_all(
                ["th", "td"],
                recursive=False
            )
        ]
        position_col = find_column(headers, ["Sira", "Sıra"])
        if position_col is None:
            position_col = next(
                (
                    index for index, header in enumerate(headers)
                    if normalize_header(header) == "s"
                ),
                None,
            )
        horse_col = find_column(headers, ["At", "At İsmi", "At Adı"])

        if position_col is None or horse_col is None:
            continue

        rows = []
        seen_numbers = set()
        seen_positions = set()

        for row in table.find_all("tr")[1:]:
            cells = row.find_all(
                ["td", "th"],
                recursive=False
            )
            if len(cells) < len(headers):
                # Sonuc satiri baslik satirindan daha az hucre tasiyorsa
                # eksik tablo kabul et. Colspan ile sunulan aciklama satirlari
                # veri satiri olmadigindan atlanabilir.
                if not any(cell.has_attr("colspan") for cell in cells):
                    if any(clean_text(cell.get_text(" ", strip=True)) for cell in cells):
                        return None
                continue
            if max(position_col, horse_col) >= len(cells):
                return None

            position_text = clean_text(
                cells[position_col].get_text(" ", strip=True)
            )
            horse_text = clean_text(
                cells[horse_col].get_text(" ", strip=True)
            )

            # Bitiris derecesi yalnizca tek ve tam bir sayisal deger
            # olmali. Genel parse_number() metin icindeki ilk sayiyi
            # buldugu icin "1/2" veya "1 (...)" gibi belirsiz
            # degerleri yanlislikla birinci olarak yorumlayabilirdi.
            position_value = parse_number(position_text)
            if position_value is None:
                # ÇK, K, DNF gibi derece taşimayan bitiris disi durumlar.
                continue
            if not re.fullmatch(r"\d+(?:[.,]\d+)?", position_text):
                return None
            number_match = re.search(r"\((\d{1,2})\)", horse_text)

            # Kosmayan/elenen atlar sayisal bitiris sirasi tasimayabilir.
            # Ancak sayisal bir derece var ve at numarasi okunamiyorsa
            # tabloyu kismi kabul et; eksik siralamayi performansa yazma.
            if position_value is None:
                continue
            if (
                not math.isfinite(position_value)
                or not float(position_value).is_integer()
                or not number_match
            ):
                return None

            position = int(position_value)
            number = int(number_match.group(1))

            if position < 1 or number < 1 or number > 30:
                return None
            if position in seen_positions or number in seen_numbers:
                return None

            seen_positions.add(position)
            seen_numbers.add(number)
            rows.append({
                "position": position,
                "number": number,
                "name": re.sub(r"\s+", " ", horse_text),
            })

        if len(rows) < 2:
            return None

        rows.sort(key=lambda item: item["position"])
        # Bitis sirasi 1'den baslayip kesintisiz ilerlemeli.
        # Eksik ara derece varsa ikinci/ucuncu sirayi tahmin performansina yazma.
        if [item["position"] for item in rows] != list(range(1, len(rows) + 1)):
            return None  # incomplete published finish order
        return rows

    return None


def _normalized_result_horse_name(value, horse_number=None):
    """At adini kaynaklar arasinda karsilastirmak icin normalize eder."""
    if not isinstance(value, str):
        return ""
    name = clean_text(value)
    if horse_number is not None:
        name = re.sub(
            rf"\s*\(\s*{int(horse_number)}\s*\)\s*$",
            "",
            name,
        )
    name = normalize(name).casefold()
    return re.sub(r"[^a-z0-9]+", "", name)


def evaluate_prediction_snapshot(snapshot, result_rows, archive_race_number=None):
    """Tahminleri yayinlanan bitiris sirasi ile karsilastirir; olasilik iddiasi uretmez."""
    if not isinstance(snapshot, dict) or not isinstance(result_rows, list):
        return None

    positions = {}
    seen_positions = set()
    for item in result_rows:
        if not isinstance(item, dict):
            return None
        number = item.get("number")
        position = item.get("position")
        if (
            not _is_plain_int(number)
            or not _is_plain_int(position)
            or number < 1
            or position < 1
            or number in positions
            or position in seen_positions
        ):
            # Berabere bitis / celiskili siralama otomatik puanlanmaz.
            return None
        positions[number] = position
        seen_positions.add(position)

    if len(positions) < 2:
        return None
    # Sira numaralarinda bosluk varsa tablo eksik/ambiguous kabul edilir.
    if sorted(seen_positions) != list(range(1, len(seen_positions) + 1)):
        return None  # incomplete finish order is not scored

    horses = snapshot.get("horses")
    if not isinstance(horses, list) or not horses:
        return None

    # Sıralama listesindeki tek bir bozuk satırı filtreleyip kalan
    # atların derecesini olduğundan iyi göstermeyelim. Tahmin arşivi
    # bütün olarak doğrulanmıyorsa bu yarış performans hesabına girmez.
    if any(
        not isinstance(horse, dict)
        or not _is_plain_int(horse.get("number"))
        or horse.get("number") < 1
        for horse in horses
    ):
        return None
    ranked_numbers = [horse["number"] for horse in horses]
    if len(set(ranked_numbers)) != len(ranked_numbers):
        return None

    # At numarasi eslesmesi tek basina yanlis/karisik bir sonuc kaydini
    # performansa sokmamalidir. Her iki kaynak da ad veriyorsa, ayni
    # numaradaki at adlari da normalize edilerek dogrulanir. Eski arsivlerde
    # veya bazi resmi sonuc ciktilarinda ad yoksa geriye donuk uyumluluk korunur.
    snapshot_names = {
        horse["number"]: horse.get("name")
        for horse in horses
        if isinstance(horse.get("name"), str) and horse.get("name").strip()
    }
    for item in result_rows:
        number = item["number"]
        archived_name = snapshot_names.get(number)
        result_name = item.get("name")
        if archived_name and isinstance(result_name, str) and result_name.strip():
            archived_identity = _normalized_result_horse_name(
                archived_name, number
            )
            result_identity = _normalized_result_horse_name(
                result_name, number
            )
            # Iki kaynak da ad verdiyse, normalize edilemeyen bos/yalnizca
            # noktalama adlarini da sessizce eslesmis sayma.
            if (
                not archived_identity
                or not result_identity
                or archived_identity != result_identity
            ):
                return None

    winner_number = next(
        (number for number, position in positions.items() if position == 1),
        None,
    )
    if winner_number is None:
        return None

    winner_prediction_rank = (
        ranked_numbers.index(winner_number) + 1
        if winner_number in ranked_numbers
        else None
    )

    pair = snapshot.get("ordered_pair")
    pair_result = None
    if isinstance(pair, dict):
        first = pair.get("first")
        second = pair.get("second")
        alternative = pair.get("alternative")
        if (
            _is_plain_int(first)
            and _is_plain_int(second)
            and first > 0
            and second > 0
            and first != second
            and first in ranked_numbers
            and second in ranked_numbers
            and (
                alternative is None
                or (
                    _is_plain_int(alternative)
                    and alternative > 0
                    and alternative not in (first, second)
                    and alternative in ranked_numbers
                )
            )
        ):
            pair_result = {
                "first_finished_first": positions.get(first) == 1,
                "exact_ordered_pair": (
                    positions.get(first) == 1
                    and positions.get(second) == 2
                ),
                "alternative_finished_second": (
                    positions.get(first) == 1
                    and positions.get(alternative) == 2
                    if _is_plain_int(alternative)
                    else None
                ),
            }

    coupon_results = []
    grouped_coupons = {}
    conflicted_coupons = set()
    snapshot_legs = snapshot.get("sixfold_legs", [])
    if not isinstance(snapshot_legs, list):
        snapshot_legs = []
    snapshot_race = snapshot.get("race_number")
    if not _is_plain_int(snapshot_race):
        snapshot_race = (
            archive_race_number
            if _is_plain_int(archive_race_number) and archive_race_number > 0
            else None
        )
    for leg in snapshot_legs:
        if not isinstance(leg, dict):
            continue
        coupon_number = leg.get("coupon_number")
        start_number = leg.get("start_number", 0)
        race_number = leg.get("race_number", snapshot_race)
        selected = leg.get("selected_numbers")
        if (
            not _is_plain_int(coupon_number)
            or coupon_number < 1
            or not _is_plain_int(start_number)
            or start_number < 0
            or not _is_plain_int(race_number)
            or race_number < 1
            or (
                _is_plain_int(snapshot_race)
                and race_number != snapshot_race
            )
            or not isinstance(selected, list)
            or not selected
            or any(not _is_plain_int(number) or number < 1 for number in selected)
            or len(set(selected)) != len(selected)
        ):
            continue

        leg_winner = winner_number
        coupon_key = (start_number, coupon_number)
        record = {
            "start_number": start_number,
            "race_number": race_number,
            "winner": leg_winner,
            "selected_numbers": tuple(sorted(selected)),
            "hit": leg_winner in selected,
        }
        by_race = grouped_coupons.setdefault(coupon_key, {})
        previous = by_race.get(race_number)
        if previous is not None:
            if previous != record:
                conflicted_coupons.add(coupon_key)
        else:
            by_race[race_number] = record

    for (start_number, coupon_number), by_race in sorted(grouped_coupons.items()):
        if (start_number, coupon_number) in conflicted_coupons:
            continue
        legs = [by_race[number] for number in sorted(by_race)]
        inferred_start = start_number if start_number > 0 else min(by_race)
        expected_races = list(range(inferred_start, inferred_start + 6))
        complete = sorted(by_race) == expected_races
        coupon_results.append({
            "start_number": start_number,
            "coupon_number": coupon_number,
            "evaluated_legs": len(legs),
            "hit_legs": sum(1 for leg in legs if leg["hit"]),
            "all_legs_hit": all(leg["hit"] for leg in legs)
                if complete else None,
            "complete": complete,
            "legs": [
                {
                    "start_number": leg["start_number"],
                    "race_number": leg["race_number"],
                    "winner": leg["winner"],
                    "hit": leg["hit"],
                }
                for leg in legs
            ],
        })

    return {
        "schema_version": 1,
        "winner_number": winner_number,
        "winner_prediction_rank": winner_prediction_rank,
        "winner_in_top3": winner_prediction_rank is not None
            and winner_prediction_rank <= 3,
        "winner_in_top5": winner_prediction_rank is not None
            and winner_prediction_rank <= 5,
        "ordered_pair": pair_result,
        "sixfold_coupons": coupon_results,
        "resulting_horses": len(positions),
    }


def archive_race_result(
    track_slug,
    date_slug,
    race_number,
    result_rows,
    now,
    root="reports/tjk/predictions",
    prediction_date=None,
):
    """Yalnizca mevcut start-oncesi tahmin kaydini yayinlanan sonuc ile eslestirir."""
    expected_date = (
        prediction_date.strftime("%Y-%m-%d")
        if hasattr(prediction_date, "strftime")
        else str(prediction_date)
        if prediction_date
        else now.strftime("%Y-%m-%d")
    )
    try:
        if (
            datetime.strptime(expected_date, "%Y-%m-%d").strftime("%Y-%m-%d")
            != expected_date
        ):
            return False
    except (TypeError, ValueError):
        return False
    if track_slug not in TRACKS.values():
        return False
    if not _is_plain_int(race_number) or race_number < 1:
        return False

    path = os.path.join(
        root,
        expected_date,
        track_slug,
        f"{race_number:02d}.json",
    )
    if not os.path.exists(path):
        return False

    with open(path, "r", encoding="utf-8") as file:
        snapshot = json.load(file)

    if not isinstance(snapshot, dict):
        return False

    # Dosya yolu ile snapshot kimliği uyuşmuyorsa başka yarışın sonucu
    # bu tahmine bağlanmamalı. Eski kayıtlarda bulunmayan alanlar serbesttir.
    if (
        (
            "race_number" in snapshot
            and (
                not _is_plain_int(snapshot.get("race_number"))
                or snapshot.get("race_number") != race_number
            )
        )
        or ("track" in snapshot and snapshot.get("track") != track_slug)
        or ("date" in snapshot and snapshot.get("date") != expected_date)
    ):
        return False

    evaluation = evaluate_prediction_snapshot(
        snapshot,
        result_rows,
        archive_race_number=race_number,
    )
    if evaluation is None:
        return False

    existing = snapshot.get("published_result")
    if isinstance(existing, dict):
        # Daha once kaydedilen yayinlanmis sonuc sessizce degistirilmez.
        return False

    snapshot["result_status"] = "matched"
    snapshot["result_matched_at"] = now.isoformat()
    snapshot.pop("result_last_error", None)
    snapshot.pop("result_expired_at", None)
    snapshot["published_result"] = {
        "source": (
            f"{BASE_URL}/sonuclar/{date_slug}/{track_slug}/"
            f"{race_number}-kosu"
        ),
        "captured_at": now.isoformat(),
        "finish_order": result_rows,
        "evaluation": evaluation,
    }

    temporary_path = path + ".tmp"
    try:
        with open(temporary_path, "w", encoding="utf-8") as file:
            json.dump(
                snapshot,
                file,
                ensure_ascii=False,
                indent=2,
            )
        os.replace(temporary_path, path)
        return True
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)



def aggregate_sixfold_coupon_results(
    track_slug,
    now,
    root="reports/tjk/predictions",
    prediction_date=None,
):
    """
    Alti ayri kosunun arsivlenmis sonucunu birlestirerek kuponu puanlar.
    Eksik ayaklari kayip saymaz; tum alti sonuc olmadan tamamlandi demez.
    """
    target_date = (
        prediction_date.strftime("%Y-%m-%d")
        if hasattr(prediction_date, "strftime")
        else str(prediction_date)
        if prediction_date
        else now.strftime("%Y-%m-%d")
    )
    try:
        if (
            datetime.strptime(target_date, "%Y-%m-%d").strftime("%Y-%m-%d")
            != target_date
        ):
            return []
    except (TypeError, ValueError):
        return []

    if track_slug not in TRACKS.values():
        return []

    directory = os.path.join(
        root,
        target_date,
        track_slug,
    )
    if not os.path.isdir(directory):
        return []

    grouped = {}
    conflicted_coupons = set()
    for filename in os.listdir(directory):
        if not re.fullmatch(r"\d{2}\.json", filename):
            continue
        path = os.path.join(directory, filename)
        try:
            with open(path, "r", encoding="utf-8") as file:
                snapshot = json.load(file)
        except (OSError, ValueError):
            continue
        if not isinstance(snapshot, dict):
            continue
        snapshot_race_present = "race_number" in snapshot
        snapshot_race = snapshot.get("race_number")
        filename_race = os.path.splitext(filename)[0]
        filename_race = int(filename_race) if filename_race.isdigit() else None
        if (
            not _is_plain_int(filename_race)
            or filename_race < 1
            or (
                snapshot_race_present
                and (
                    not _is_plain_int(snapshot_race)
                    or snapshot_race < 1
                )
            )
            or ("track" in snapshot and snapshot.get("track") != track_slug)
            or ("date" in snapshot and snapshot.get("date") != target_date)
        ):
            continue

        # Eski arsivlerde race_number bulunmayabilir; dosya adi kimlik kaynagidir.
        # Yeni arsivlerde de snapshot kimligi dosya adi ile birebir eslesmelidir.
        if not snapshot_race_present:
            snapshot_race = filename_race

        published = snapshot.get("published_result")
        evaluation = (
            published.get("evaluation")
            if isinstance(published, dict)
            else None
        )
        winner = (
            evaluation.get("winner_number")
            if isinstance(evaluation, dict)
            else None
        )
        if not _is_plain_int(winner) or winner < 1:
            continue

        # Ham bitiris sirasi bulunan yeni arsivlerde kupon ayagi sonucu da
        # tahmin kaydindan yeniden hesaplanir. Bozulmus evaluation, alti ayak
        # istatistigine yanlis isabet ekleyemez. Eski ham verisiz arsivler korunur.
        if isinstance(published, dict) and "finish_order" in published:
            verified_evaluation = evaluate_prediction_snapshot(
                snapshot,
                published.get("finish_order"),
                archive_race_number=snapshot_race,
            )
            if (
                verified_evaluation is None
                or verified_evaluation != evaluation
            ):
                continue

        snapshot_legs = snapshot.get("sixfold_legs", [])
        if not isinstance(snapshot_legs, list):
            continue
        # Sonucun ait oldugu kosu, arsiv kimligiyle ayni olmali.
        for leg in snapshot_legs:
            if not isinstance(leg, dict):
                continue
            coupon_number = leg.get("coupon_number")
            race_number = leg.get("race_number", snapshot_race)
            selected = leg.get("selected_numbers")
            start_number = leg.get("start_number", 0)
            if (
                not _is_plain_int(coupon_number)
                or coupon_number < 1
                or not _is_plain_int(start_number)
                or start_number < 0
                or not _is_plain_int(race_number)
                or race_number < 1
                or not isinstance(selected, list)
                or not selected
                or any(
                    not _is_plain_int(number) or number < 1
                    for number in selected
                )
                or len(selected) != len(set(selected))
                or (
                    _is_plain_int(snapshot_race)
                    and race_number != snapshot_race
                )
            ):
                # Kismi/bozuk secim listesini sessizce duzeltip isabet
                # yazmak yerine bu ayagi performans disinda birak.
                continue
            key = (start_number, coupon_number)
            grouped.setdefault(key, {})
            record = {
                "race_number": race_number,
                "winner": winner,
                "selected_numbers": sorted(set(selected)),
                "hit": winner in selected,
            }
            previous = grouped[key].get(race_number)
            if previous is not None:
                # Ayni ayak yalnizca secim ve sonuc birebir ayniysa tekrar sayilmaz.
                if (
                    previous["winner"] != record["winner"]
                    or previous["selected_numbers"] != record["selected_numbers"]
                    or previous["hit"] != record["hit"]
                ):
                    conflicted_coupons.add(key)
            else:
                grouped[key][race_number] = record

    summaries = []
    for (start_number, coupon_number), legs_by_race in sorted(grouped.items()):
        if (start_number, coupon_number) in conflicted_coupons:
            continue
        legs = [
            legs_by_race[number]
            for number in sorted(legs_by_race)
        ]
        evaluated = len(legs)
        hit_count = sum(1 for leg in legs if leg["hit"])
        actual_races = set(legs_by_race)
        inferred_start = start_number if start_number > 0 else (min(actual_races) if actual_races else 0)
        expected_races = set(range(inferred_start, inferred_start + 6))
        # Baslangic bilgisi olmayan eski kayitlarda da yalnizca alti kesintisiz
        # ve farkli kosu numarasi varsa tamamlanmis kupon sayilir.
        complete = len(actual_races) == 6 and actual_races == expected_races
        summaries.append({
            "start_number": start_number,
            "coupon_number": coupon_number,
            "evaluated_legs": evaluated,
            "hit_legs": hit_count,
            "missed_legs": evaluated - hit_count,
            "complete": complete,
            "all_legs_hit": all(leg["hit"] for leg in legs)
                if complete else None,
            "legs": legs,
        })

    # Gecerli kupon kalmasa bile eski coupons.json dosyasini bosalt.
    # Aksi halde onceki calistirmadan kalan basarili kupon, artik gecersiz
    # arsiv verisi nedeniyle halen gecerliymis gibi gorunebilir.
    output_path = os.path.join(directory, "coupons.json")
    payload = {
        "schema_version": 1,
        "date": target_date,
        "track": track_slug,
        "updated_at": now.isoformat(),
        "coupons": summaries,
    }
    temporary_path = output_path + ".tmp"
    try:
        with open(temporary_path, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False, indent=2)
        os.replace(temporary_path, output_path)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)

    return summaries


def aggregate_prediction_performance(root="reports/tjk/predictions"):
    """
    Tum tarih/hipodrom arsivlerinden yalnizca sonuc ile eslesen tahminleri olcer.
    Orneklem sayilari her metrik icin ayri tutulur; bos orneklem %0 sayilmaz.
    """
    def new_bucket():
        return {
            "evaluated_races": 0,
            "winner_rank_sample": 0,
            "winner_rank_sum": 0,
            "winner_reciprocal_rank_sum": 0.0,
            "winner_not_ranked": 0,
            "top1_hits": 0,
            "top3_hits": 0,
            "top5_hits": 0,
            "pair_first_sample": 0,
            "pair_first_hits": 0,
            "pair_exact_sample": 0,
            "pair_exact_hits": 0,
            "pair_alternative_sample": 0,
            "pair_alternative_hits": 0,
            "sixfold_leg_sample": 0,
            "sixfold_leg_hits": 0,
            "coupon_leg_records": {},
            "conflicted_coupon_groups": set(),
            "race_prediction_records": {},
            "conflicted_race_predictions": set(),
            "confidence_cohorts": {
                "low": {"sample": 0, "top1_hits": 0, "top3_hits": 0},
                "medium": {"sample": 0, "top1_hits": 0, "top3_hits": 0},
                "high": {"sample": 0, "top1_hits": 0, "top3_hits": 0},
            },
            "surface_cohorts": {},
            "distance_cohorts": {},
            "race_type_cohorts": {},
        }

    overall = new_bucket()
    tracks = {}
    if not os.path.isdir(root):
        return {"overall": overall, "tracks": tracks}

    for date_name in sorted(os.listdir(root)):
        date_path = os.path.join(root, date_name)
        if not os.path.isdir(date_path) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_name):
            continue
        try:
            if datetime.strptime(date_name, "%Y-%m-%d").strftime("%Y-%m-%d") != date_name:
                continue
        except ValueError:
            continue
        for track_slug in sorted(os.listdir(date_path)):
            # Yalnizca desteklenen hipodromlar genel performans metriklerine
            # katilsin; beklenmeyen arsiv klasorleri sonucu kirletmesin.
            if track_slug not in TRACKS.values():
                continue
            track_path = os.path.join(date_path, track_slug)
            if not os.path.isdir(track_path):
                continue
            bucket = tracks.setdefault(track_slug, new_bucket())
            for filename in sorted(os.listdir(track_path)):
                if not re.fullmatch(r"\d{2}\.json", filename):
                    continue
                try:
                    with open(os.path.join(track_path, filename), "r", encoding="utf-8") as file:
                        snapshot = json.load(file)
                except (OSError, ValueError):
                    continue
                if not isinstance(snapshot, dict):
                    continue
                if (
                    (
                        "race_number" in snapshot
                        and not _is_plain_int(snapshot.get("race_number"))
                    )
                    or ("track" in snapshot and snapshot.get("track") != track_slug)
                    or ("date" in snapshot and snapshot.get("date") != date_name)
                ):
                    continue
                # Snapshot kimligi olmayan eski kayitlarda dosya adi kosu
                # numarasini tasir. Ham sonuc dogrulamasinda da ayni kimligi kullan.
                race_number = snapshot.get("race_number")
                filename_race = os.path.splitext(filename)[0]
                filename_race = int(filename_race) if filename_race.isdigit() else None
                if (
                    not _is_plain_int(filename_race)
                    or filename_race < 1
                    or (
                        "race_number" in snapshot
                        and (
                            not _is_plain_int(race_number)
                            or race_number < 1
                        )
                    )
                ):
                    continue
                if "race_number" not in snapshot:
                    race_number = filename_race

                published = snapshot.get("published_result")
                evaluation = published.get("evaluation") if isinstance(published, dict) else None
                winner = evaluation.get("winner_number") if isinstance(evaluation, dict) else None
                if not _is_plain_int(winner) or winner < 1:
                    continue

                # Yeni arsivlerde ham bitiris sirasi varsa, saklanan puanlama
                # sonucunu yeniden hesaplayip dogrula. Sonradan bozulmus veya
                # tutarsiz evaluation alanlari performans istatistigini kirletmesin.
                # Eski arsivlerde finish_order yoksa geriye donuk uyumluluk korunur.
                if "finish_order" in published:
                    verified_evaluation = evaluate_prediction_snapshot(
                        snapshot,
                        published.get("finish_order"),
                        archive_race_number=race_number,
                    )
                    if (
                        verified_evaluation is None
                        or verified_evaluation != evaluation
                    ):
                        continue

                rank = evaluation.get("winner_prediction_rank")
                if not _is_plain_int(rank) or rank < 1:
                    rank = None
                pair = evaluation.get("ordered_pair")
                if isinstance(pair, dict):
                    first_hit = pair.get("first_finished_first")
                    exact_hit = pair.get("exact_ordered_pair")
                    alternative_hit = pair.get("alternative_finished_second")
                    first_hit = first_hit if isinstance(first_hit, bool) else None
                    exact_hit = exact_hit if isinstance(exact_hit, bool) else None
                    alternative_hit = (
                        alternative_hit if isinstance(alternative_hit, bool) else None
                    )
                else:
                    first_hit = exact_hit = alternative_hit = None

                # Aynı koşunun kopya arşiv dosyaları Top-N örneklemini
                # çoğaltmamalı. Çelişkili kopyalarda koşuyu tamamen dışarıda bırak.
                race_key = (date_name, track_slug, race_number)
                top_horse = snapshot.get("horses", [])
                top_confidence = (
                    top_horse[0].get("data_confidence")
                    if isinstance(top_horse, list)
                    and top_horse
                    and isinstance(top_horse[0], dict)
                    else None
                )
                confidence_band = None
                if _is_finite_number(top_confidence) and 0 <= top_confidence <= 100:
                    confidence_band = (
                        "low" if top_confidence < 50
                        else "medium" if top_confidence < 75
                        else "high"
                    )
                surface = snapshot.get("surface")
                if surface not in ("Çim", "Kum", "Sentetik"):
                    surface = None
                distance_value = snapshot.get("distance")
                distance_match = (
                    re.fullmatch(r"\s*(\d{3,4})\s*m\s*", distance_value, re.IGNORECASE)
                    if isinstance(distance_value, str)
                    else None
                )
                distance_band = None
                if distance_match:
                    distance_m = int(distance_match.group(1))
                    distance_band = (
                        "<1200 m" if distance_m < 1200
                        else "1200–1599 m" if distance_m < 1600
                        else "1600–1999 m" if distance_m < 2000
                        else "≥2000 m"
                    )
                race_type = snapshot.get("race_type")
                if not isinstance(race_type, str):
                    race_type = None
                else:
                    race_type = race_type.strip()[:60] or None
                race_record = (
                    winner, rank, first_hit, exact_hit, alternative_hit,
                    confidence_band, surface, distance_band, race_type,
                )
                for target in (overall, bucket):
                    previous = target["race_prediction_records"].get(race_key)
                    if race_key not in target["race_prediction_records"]:
                        target["race_prediction_records"][race_key] = race_record
                    elif previous != race_record:
                        target["race_prediction_records"][race_key] = None
                        target["conflicted_race_predictions"].add(race_key)

                legs = snapshot.get("sixfold_legs", [])
                if not isinstance(legs, list):
                    continue
                race_number = snapshot.get("race_number")
                if not _is_plain_int(race_number):
                    filename_race = os.path.splitext(filename)[0]
                    race_number = int(filename_race) if filename_race.isdigit() else None
                if not _is_plain_int(race_number) or race_number < 1:
                    continue
                for leg in legs:
                    if not isinstance(leg, dict):
                        continue
                    coupon_number = leg.get("coupon_number")
                    leg_race = leg.get("race_number", race_number)
                    selected = leg.get("selected_numbers")
                    start_number = leg.get("start_number", 0)
                    if (
                        not _is_plain_int(coupon_number)
                        or coupon_number < 1
                        or not _is_plain_int(start_number)
                        or start_number < 0
                        or not _is_plain_int(leg_race)
                        or leg_race != race_number
                        or not isinstance(selected, list)
                        or not selected
                        or any(
                            not _is_plain_int(number) or number < 1
                            for number in selected
                        )
                        or len(selected) != len(set(selected))
                    ):
                        continue
                    hit = winner in selected
                    coupon_key = (date_name, track_slug, start_number, coupon_number)
                    leg_key = coupon_key + (leg_race,)
                    record = (winner, tuple(sorted(set(selected))), hit)
                    for target in (overall, bucket):
                        previous = target["coupon_leg_records"].get(leg_key)
                        if previous is None and leg_key not in target["coupon_leg_records"]:
                            target["coupon_leg_records"][leg_key] = record
                        elif previous != record:
                            # Aynı kupon ayağı farklı tahmin/sonuçla tekrarlandıysa belirsizdir.
                            target["coupon_leg_records"][leg_key] = None
                            target["conflicted_coupon_groups"].add(coupon_key)

    def summarize(bucket):
        for race_record in bucket["race_prediction_records"].values():
            if race_record is None:
                continue
            (
                winner, rank, first_hit, exact_hit, alternative_hit,
                confidence_band, surface, distance_band, race_type,
            ) = race_record
            bucket["evaluated_races"] += 1
            if confidence_band in bucket["confidence_cohorts"]:
                cohort = bucket["confidence_cohorts"][confidence_band]
                cohort["sample"] += 1
                cohort["top1_hits"] += int(rank == 1)
                cohort["top3_hits"] += int(rank is not None and rank <= 3)
            for cohort_name, cohort_key in (
                ("surface_cohorts", surface),
                ("distance_cohorts", distance_band),
                ("race_type_cohorts", race_type),
            ):
                if cohort_key is None:
                    continue
                cohort = bucket[cohort_name].setdefault(
                    cohort_key, {"sample": 0, "top1_hits": 0, "top3_hits": 0}
                )
                cohort["sample"] += 1
                cohort["top1_hits"] += int(rank == 1)
                cohort["top3_hits"] += int(rank is not None and rank <= 3)
            if rank is not None:
                bucket["winner_rank_sample"] += 1
                bucket["winner_rank_sum"] += rank
                bucket["winner_reciprocal_rank_sum"] += 1.0 / rank
                if rank == 1:
                    bucket["top1_hits"] += 1
                if rank <= 3:
                    bucket["top3_hits"] += 1
                if rank <= 5:
                    bucket["top5_hits"] += 1
            else:
                bucket["winner_not_ranked"] += 1
            if first_hit is not None:
                bucket["pair_first_sample"] += 1
                bucket["pair_first_hits"] += int(first_hit)
            if exact_hit is not None:
                bucket["pair_exact_sample"] += 1
                bucket["pair_exact_hits"] += int(exact_hit)
            if alternative_hit is not None:
                bucket["pair_alternative_sample"] += 1
                bucket["pair_alternative_hits"] += int(alternative_hit)

        coupons_by_key = {}
        leg_sample = 0
        leg_hits = 0
        for leg_key, record in bucket["coupon_leg_records"].items():
            coupon_key = leg_key[:4]
            if record is None:
                bucket["conflicted_coupon_groups"].add(coupon_key)
                continue
            winner, selected_numbers, hit = record
            leg_sample += 1
            leg_hits += int(hit)
            coupons_by_key.setdefault(coupon_key, {})[leg_key[4]] = hit

        coupons = []
        for coupon_key, legs in coupons_by_key.items():
            if coupon_key in bucket["conflicted_coupon_groups"]:
                continue
            race_numbers = sorted(legs)
            start_number = coupon_key[2]
            expected_start = (
                start_number if start_number > 0
                else race_numbers[0] if race_numbers else 0
            )
            expected_races = list(range(expected_start, expected_start + 6))
            if len(race_numbers) == 6 and race_numbers == expected_races:
                coupons.append(legs)
        coupon_hits = sum(1 for legs in coupons if all(legs.values()))
        result = {
            key: value for key, value in bucket.items()
            if key not in (
                "coupon_leg_records", "conflicted_coupon_groups",
                "race_prediction_records", "conflicted_race_predictions",
            )
        }
        result["sixfold_leg_sample"] = leg_sample
        result["sixfold_leg_hits"] = leg_hits
        result["complete_coupons"] = len(coupons)
        result["successful_complete_coupons"] = coupon_hits
        result["confidence_cohorts"] = bucket["confidence_cohorts"]
        result["surface_cohorts"] = bucket["surface_cohorts"]
        result["distance_cohorts"] = bucket["distance_cohorts"]
        result["race_type_cohorts"] = bucket["race_type_cohorts"]
        return result

    return {
        "overall": summarize(overall),
        "tracks": {
            track: summarize(bucket)
            for track, bucket in sorted(tracks.items())
        },
    }


def format_prediction_performance(metrics):
    """Orneklem sayisini her basari oraninin yaninda gosterir."""
    overall = metrics.get("overall", {}) if isinstance(metrics, dict) else {}
    evaluated = overall.get("evaluated_races", 0)
    if not evaluated:
        return [
            "📊 GEÇMİŞ TAHMİN PERFORMANSI",
            "Henüz sonuçla eşleşen tahmin arşivi yok; başarı oranı hesaplanmadı.",
        ]

    def ratio(hits, sample, annotate_small_sample=False):
        if (
            not isinstance(sample, int) or isinstance(sample, bool)
            or sample <= 0 or not isinstance(hits, int)
            or isinstance(hits, bool) or not 0 <= hits <= sample
        ):
            return "veri yok (n=0)"
        rate = hits / sample
        z = 1.96
        denominator = 1 + z * z / sample
        center = (rate + z * z / (2 * sample)) / denominator
        margin = z * math.sqrt(
            rate * (1 - rate) / sample + z * z / (4 * sample * sample)
        ) / denominator
        lower = max(0.0, (center - margin) * 100)
        upper = min(100.0, (center + margin) * 100)
        result = (
            f"{hits}/{sample} (%{100.0 * rate:.1f}; "
            f"%{lower:.1f}-%{upper:.1f} %95 güven aralığı)"
        )
        if annotate_small_sample and sample < 10:
            result += " ⚠️ çok küçük örneklem"
        elif annotate_small_sample and sample < 30:
            result += " ⚠️ küçük örneklem"
        return result

    if evaluated < 10:
        sample_note = "⚠️ Çok küçük örneklem: oranlar yalnızca ön gözlemdir."
    elif evaluated < 30:
        sample_note = "⚠️ Küçük örneklem: başarı oranları henüz güvenilir performans ölçüsü değildir."
    elif evaluated < 100:
        sample_note = "ℹ️ Sınırlı örneklem: oranları ihtiyatla değerlendirin."
    else:
        sample_note = "ℹ️ Genişleyen örneklem: geçmiş sonuçtur, gelecek yarış olasılığı değildir."

    lines = [
        "📊 GEÇMİŞ TAHMİN PERFORMANSI",
        sample_note,
        f"Sonuçla eşleşen koşu: {evaluated}",
        "Kazanan ilk sıradaki tahminde: " + ratio(overall.get("top1_hits", 0), evaluated),
        "Kazanan ilk 3 tahminde: " + ratio(overall.get("top3_hits", 0), evaluated),
        "Kazanan ilk 5 tahminde: " + ratio(overall.get("top5_hits", 0), evaluated),
        "Kazanan tahmin listesinde yok: " + ratio(
            overall.get("winner_not_ranked", 0), evaluated
        ),
        (
            "Listelenen kazananların ortalama tahmin sırası: "
            + (
                f"{overall['winner_rank_sum'] / overall['winner_rank_sample']:.2f} "
                f"(n={overall['winner_rank_sample']})"
                if overall.get("winner_rank_sample", 0)
                else "veri yok (n=0)"
            )
        ),
        (
            "Ortalama ters sıra puanı (MRR): "
            + (
                f"{overall['winner_reciprocal_rank_sum'] / overall['winner_rank_sample']:.3f} "
                f"(n={overall['winner_rank_sample']})"
                if overall.get("winner_rank_sample", 0)
                else "veri yok (n=0)"
            )
        ),
        "İlk tahminin veri güveni kırılımı (ilk 1 / ilk 3):",
        *[
            (
                f"- {label}: veri yok (n=0)"
                if not overall.get("confidence_cohorts", {}).get(key, {}).get("sample", 0)
                else (
                    f"- {label}: ilk 1 "
                    f"{overall['confidence_cohorts'][key]['top1_hits']}/"
                    f"{overall['confidence_cohorts'][key]['sample']}; ilk 3 "
                    f"{overall['confidence_cohorts'][key]['top3_hits']}/"
                    f"{overall['confidence_cohorts'][key]['sample']}"
                )
            )
            for key, label in (
                ("low", "düşük (<%50)"),
                ("medium", "orta (%50–74)"),
                ("high", "yüksek (≥%75)"),
            )
        ],
        "Not: Veri güveni grupları yalnızca arşivlenmiş ilk tahminin veri yeterliliğini gösterir; kazanma olasılığı değildir.",
        "Sıralı İkili ilk atı kazandı: " + ratio(
            overall.get("pair_first_hits", 0), overall.get("pair_first_sample", 0)
        ),
        "Sıralı İkili tam sıra tuttu: " + ratio(
            overall.get("pair_exact_hits", 0), overall.get("pair_exact_sample", 0)
        ),
        "Alternatif at ikinci oldu: " + ratio(
            overall.get("pair_alternative_hits", 0), overall.get("pair_alternative_sample", 0)
        ),
        "Altılı ayak isabeti: " + ratio(
            overall.get("sixfold_leg_hits", 0), overall.get("sixfold_leg_sample", 0)
        ),
        "Tamamlanan Altılı kupon başarısı: " + ratio(
            overall.get("successful_complete_coupons", 0), overall.get("complete_coupons", 0)
        ),
    ]
    for cohort_name, title in (
        ("surface_cohorts", "Pist türü kırılımı:"),
        ("distance_cohorts", "Mesafe kırılımı:"),
        ("race_type_cohorts", "Yarış sınıfı kırılımı:"),
    ):
        cohorts = overall.get(cohort_name, {})
        if cohorts:
            lines.append(title)
            for label, cohort in sorted(cohorts.items()):
                lines.append(
                    f"- {label}: ilk 1 {ratio(cohort['top1_hits'], cohort['sample'], True)}; "
                    f"ilk 3 {ratio(cohort['top3_hits'], cohort['sample'], True)}"
                )
    if metrics.get("tracks"):
        lines.append("Hipodrom kırılımı:")
        for track, values in metrics["tracks"].items():
            lines.append(
                f"- {track.upper()}: "
                f"ilk 3 {ratio(values.get('top3_hits', 0), values.get('evaluated_races', 0), True)}; "
                f"Altılı ayak {ratio(values.get('sixfold_leg_hits', 0), values.get('sixfold_leg_sample', 0), True)}"
            )
    return lines


def parse_tjk_date_slug(date_slug):
    """Hem URL testlerinde kullanılan sayısal tarihi hem canlı Türkçe tarih slug'ını okur."""
    month_numbers = {
        "ocak": 1,
        "subat": 2,
        "mart": 3,
        "nisan": 4,
        "mayis": 5,
        "haziran": 6,
        "temmuz": 7,
        "agustos": 8,
        "eylul": 9,
        "ekim": 10,
        "kasim": 11,
        "aralik": 12,
    }
    if not isinstance(date_slug, str):
        raise ValueError("TJK tarihi GG-AA-YYYY veya GG-ay-YYYY biçiminde olmalı")

    try:
        return datetime.strptime(date_slug, "%d-%m-%Y").date()
    except ValueError:
        match = re.fullmatch(r"(\d{1,2})-([a-z]+)-(\d{4})", date_slug.strip().lower())
        if not match or match.group(2) not in month_numbers:
            raise ValueError("TJK tarihi GG-AA-YYYY veya GG-ay-YYYY biçiminde olmalı")
        day, month_name, year = match.groups()
        try:
            return datetime(int(year), month_numbers[month_name], int(day)).date()
        except ValueError as exc:
            raise ValueError("TJK tarihi geçerli bir takvim tarihi olmalı") from exc


def official_pdf_result_url(track_name, date_slug):
    """TJK resmî günlük sonuç PDF adresini doğrulanmış URL düzeniyle üretir."""
    try:
        race_date = parse_tjk_date_slug(date_slug)
    except (TypeError, ValueError) as exc:
        raise ValueError("Sonuç PDF tarihi GG-AA-YYYY biçiminde olmalı") from exc

    track_labels = {
        "ADANA": "Adana",
        "ANKARA": "Ankara",
        "ANTALYA": "Antalya",
        "BURSA": "Bursa",
        "ISTANBUL": "İstanbul",
        "IZMIR": "İzmir",
        "KOCAELI": "Kocaeli",
    }
    track_label = track_labels.get(normalize(track_name).upper())
    if not track_label:
        raise ValueError(f"Sonuç PDF için desteklenmeyen hipodrom: {track_name}")

    date_path = race_date.strftime("%Y-%m-%d")
    date_file = race_date.strftime("%d.%m.%Y")
    filename = f"{date_file}-{track_label}-GunlukYarisSonuclari-TR.pdf"
    return (
        "https://medya-cdn.tjk.org/raporftp/TJKPDF/"
        f"{race_date.year}/{date_path}/PDFOzetSonuc/GunlukYarisSonuclari/"
        f"{quote(filename)}"
    )


def parse_pdf_race_results(pdf_bytes, track_name, expected_date):
    """
    TJK resmî sonuç PDF tablolarını bitiriş sırasına dönüştürür.
    Her tablo bir koşu olmalı; eksik/çelişkili satırlar kabul edilmez.
    """
    if (
        not isinstance(pdf_bytes, (bytes, bytearray))
        or not bytes(pdf_bytes).startswith(b"%PDF-")
    ):
        raise ValueError("Sonuç kaynağı geçerli bir PDF değil")

    expected_date = clean_text(expected_date)
    if not expected_date:
        raise ValueError("Sonuç PDF doğrulaması için tarih zorunludur")

    try:
        document = fitz.open(stream=bytes(pdf_bytes), filetype="pdf")
    except Exception as exc:
        raise ValueError(f"Sonuç PDF açılamadı: {type(exc).__name__}") from exc

    try:
        document_text = clean_text(" ".join(page.get_text() for page in document))
        normalized_document = normalize(document_text).lower()
        if normalize(expected_date).lower() not in normalized_document:
            raise ValueError("Sonuç PDF tarihi istenen günle eşleşmiyor")
        if normalize(track_name).lower() not in normalized_document:
            raise ValueError("Sonuç PDF hipodromu istenen pistle eşleşmiyor")

        results = {}
        for page in document:
            try:
                tables = page.find_tables().tables
            except Exception as exc:
                raise ValueError(
                    f"Sonuç PDF tablo yapısı okunamadı: {type(exc).__name__}"
                ) from exc

            for table in tables:
                rows = table.extract()
                if not rows or not rows[0]:
                    continue

                # PDFOzetSonuc: tek tabloda koşu numarası ve "Netice"
                # sütunu bulunur. Bu, tüm bitiriş sırasını doğrudan verir.
                normalized_rows = [
                    [normalize_header(clean_text(value)) for value in row]
                    for row in rows
                ]
                summary_header_index = next(
                    (
                        index for index, row in enumerate(normalized_rows)
                        if "kosu" in row and "netice" in row
                    ),
                    None,
                )
                if summary_header_index is not None:
                    summary_headers = normalized_rows[summary_header_index]
                    race_col = summary_headers.index("kosu")
                    result_col = summary_headers.index("netice")
                    for raw_row in rows[summary_header_index + 1:]:
                        if (
                            not raw_row
                            or max(race_col, result_col) >= len(raw_row)
                        ):
                            continue
                        race_text = clean_text(raw_row[race_col])
                        result_text = clean_text(raw_row[result_col])
                        if not race_text and not result_text:
                            continue
                        if not re.fullmatch(r"\d{1,2}", race_text):
                            raise ValueError("Sonuç özetinde belirsiz koşu numarası")
                        race_number = int(race_text)
                        number_tokens = re.split(r"\s*-\s*", result_text)
                        if (
                            race_number < 1
                            or not result_text
                            or len(number_tokens) < 2
                            or any(not re.fullmatch(r"\d{1,2}", token) for token in number_tokens)
                        ):
                            raise ValueError(
                                f"{race_number}. koşu sonuç özetinde bitiriş sırası eksik: "
                                f"race={race_text!r}, result={result_text!r}, tokens={number_tokens!r}"
                            )
                        horse_numbers = [int(token) for token in number_tokens]
                        if (
                            any(number < 1 or number > 30 for number in horse_numbers)
                            or len(horse_numbers) != len(set(horse_numbers))
                            or race_number in results
                        ):
                            raise ValueError(
                                f"{race_number}. koşu sonuç özetinde yinelenen/geçersiz at"
                            )
                        results[race_number] = [
                            {
                                "position": position,
                                "number": number,
                                "name": "",
                            }
                            for position, number in enumerate(horse_numbers, start=1)
                        ]
                    continue

                headers = normalized_rows[0]
                number_col = next(
                    (i for i, value in enumerate(headers) if value in ("no", "s", "forma")),
                    None,
                )
                horse_col = next(
                    (i for i, value in enumerate(headers) if value in ("at adi", "at ismi", "at")),
                    None,
                )
                time_col = next(
                    (i for i, value in enumerate(headers) if value in ("derece", "drce")),
                    None,
                )
                if number_col is None or horse_col is None or time_col is None:
                    continue

                # Koşu numarasını tablonun hemen üstündeki resmî başlıktan al.
                # Tablo sayısını koşu numarası yerine kullanmak, eksik bir
                # tablonun sonraki tüm yarışları kaydırmasına neden olabilir.
                table_y0 = table.bbox[1]
                race_headers = []
                for block in page.get_text("blocks"):
                    if len(block) < 5 or block[3] > table_y0 + 2:
                        continue
                    match = re.search(
                        r"(\d{1,2})\s*\.\s*kosu",
                        normalize(block[4]).lower(),
                    )
                    if match:
                        race_headers.append((block[3], int(match.group(1))))
                if not race_headers:
                    raise ValueError("Sonuç PDF tablosunun koşu başlığı doğrulanamadı")
                race_number = max(race_headers, key=lambda item: item[0])[1]
                if race_number in results:
                    raise ValueError("Sonuç PDF içinde yinelenen koşu tablosu")
                finishers = []
                seen_numbers = set()
                for raw_row in rows[1:]:
                    if not raw_row or max(number_col, horse_col, time_col) >= len(raw_row):
                        continue
                    number_text = clean_text(raw_row[number_col])
                    horse_text = clean_text(raw_row[horse_col])
                    time_text = clean_text(raw_row[time_col])
                    if not number_text and not horse_text and not time_text:
                        continue
                    if normalize(time_text).lower() in {
                        "kosmaz", "kosmadi", "disqualified", "dnf", "çekildi", "cekildi"
                    }:
                        continue
                    if not re.fullmatch(r"\d{1,2}", number_text):
                        raise ValueError(
                            f"{race_number}. koşu sonuç PDF'sinde belirsiz at numarası"
                        )
                    number = int(number_text)
                    if number < 1 or number > 30 or not horse_text:
                        raise ValueError(
                            f"{race_number}. koşu sonuç PDF'sinde geçersiz at kaydı"
                        )
                    if number in seen_numbers:
                        raise ValueError(
                            f"{race_number}. koşu sonuç PDF'sinde yinelenen at numarası"
                        )
                    # Bitiriş derecesi olan satırlar sıralı sonuç tablosunda
                    # geldikleri sırayla değerlendirilir.
                    if not re.fullmatch(r"\d{1,2}[.:]\d{2}[.:]\d{2}", time_text):
                        raise ValueError(
                            f"{race_number}. koşu sonuç PDF'sinde belirsiz bitiriş derecesi"
                        )
                    seen_numbers.add(number)
                    finishers.append({
                        "position": len(finishers) + 1,
                        "number": number,
                        "name": horse_text,
                    })

                if len(finishers) >= 2:
                    if race_number in results:
                        raise ValueError("Sonuç PDF içinde yinelenen koşu tablosu")
                    results[race_number] = finishers

        if not results:
            raise ValueError("Sonuç PDF içinde doğrulanabilir koşu tablosu bulunamadı")
        if sorted(results) != list(range(1, max(results) + 1)):
            raise ValueError("Sonuç PDF koşu tabloları eksik veya sırasız")
        return results
    finally:
        document.close()


def fetch_race_results(track_slug, date_slug, race_number):
    """Önce HTML sonucunu, erişilemezse TJK resmî sonuç PDF'sini dener."""
    url = (
        f"{BASE_URL}/sonuclar/{date_slug}/"
        f"{track_slug}/{race_number}-kosu"
    )
    try:
        response = session.get(url, timeout=25)
        response.raise_for_status()
        parsed = parse_race_results(response.text)
        if parsed:
            return parsed
    except requests.RequestException as exc:
        print(
            f"{track_slug} {race_number}. koşu HTML sonucu erişilemedi: {exc}",
            flush=True,
        )

    track_name = next(
        (name for name, slug in TRACKS.items() if slug == track_slug),
        None,
    )
    if not track_name:
        raise ValueError(f"Bilinmeyen sonuç hipodromu: {track_slug}")

    result_url = official_pdf_result_url(track_name, date_slug)
    pdf_response = session.get(result_url, timeout=35)
    pdf_response.raise_for_status()
    expected_date = parse_tjk_date_slug(date_slug).strftime("%d.%m.%Y")
    parsed_results = parse_pdf_race_results(
        getattr(pdf_response, "content", b""),
        track_name,
        expected_date,
    )
    return parsed_results.get(race_number)

def save_report_archive(report):
    """Telegram'a gonderilen raporun aynisini GitHub arsivine kaydeder."""
    os.makedirs("reports/tjk", exist_ok=True)
    now = datetime.now(ZoneInfo("Europe/Istanbul"))
    filename = now.strftime("%Y-%m-%d_%H-%M-%S") + ".txt"
    path = os.path.join("reports/tjk", filename)
    with open(path, "w", encoding="utf-8") as file:
        file.write(report.rstrip() + "\n")
    with open("reports/tjk/latest.txt", "w", encoding="utf-8") as file:
        file.write(report.rstrip() + "\n")
    print(f"TJK raporu arsivlendi: {path}", flush=True)


VERSION = "3.20"
BASE_URL = "https://tjkbulten.com"

TRACKS = {
    "ADANA": "adana",
    "ANKARA": "ankara",
    "ANTALYA": "antalya",
    "BURSA": "bursa",
    "ISTANBUL": "istanbul",
    "IZMIR": "izmir",
    "KOCAELI": "kocaeli",
}

# TJK 2027 resmi yillik yaris takvimindeki sezon araliklari.
# Sezon disi tarihleri kesin olarak ayirt eder; sezon icindeki gunlerde
# gunluk program yine resmi HTML/PDF kaynagindan dogrulanir.
OFFICIAL_CALENDAR_SOURCE_URL = "https://medya-cdn.tjk.org/medyaftp/docs/2027takvim.pdf"
OFFICIAL_SEASON_WINDOWS = {
    "ADANA": (("2027-01-02", "2027-04-11"), ("2027-04-18", "2027-11-14"), ("2027-11-16", "2027-12-28")),
    "ANKARA": (("2027-04-15", "2027-11-13"),),
    "ANTALYA": (("2027-01-01", "2027-04-09"), ("2027-04-15", "2027-11-09"), ("2027-11-16", "2027-12-31")),
    "BURSA": (("2027-01-04", "2027-04-05"), ("2027-04-12", "2027-11-12"), ("2027-11-15", "2027-12-27")),
    "ISTANBUL": (("2027-01-02", "2027-04-10"), ("2027-04-14", "2027-11-14"), ("2027-11-17", "2027-12-29")),
    "IZMIR": (("2027-01-01", "2027-04-11"), ("2027-04-17", "2027-11-13"), ("2027-11-18", "2027-12-31")),
    "KOCAELI": (("2027-01-07", "2027-04-08"), ("2027-04-13", "2027-11-09"), ("2027-11-18", "2027-12-30")),
}


def track_is_in_official_season(track_name, race_date):
    """Return True/False for known official seasons, or None if unknown."""
    track_key = normalize(track_name).upper()
    windows = OFFICIAL_SEASON_WINDOWS.get(track_key)
    if windows is None or getattr(race_date, "year", None) != 2027:
        return None
    day = race_date.strftime("%Y-%m-%d")
    return any(start <= day <= end for start, end in windows)

BUDGET_PER_COUPON = 100.0
UNIT_PRICE = 1.25
MAX_COMBINATIONS = int(BUDGET_PER_COUPON / UNIT_PRICE)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
}

# Gecici ag hatalarinda yalnizca guvenli GET isteklerini yeniden dene.
# 403 bilerek tekrar listesinde yok: erisim engelini agresif isteklerle zorlamayiz.
TJK_HTTP_RETRY = Retry(
    total=3,
    connect=3,
    read=3,
    status=3,
    backoff_factor=0.8,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
    respect_retry_after_header=True,
    raise_on_status=False,
)

session = requests.Session()
session.headers.update(HEADERS)
http_adapter = HTTPAdapter(max_retries=TJK_HTTP_RETRY)
session.mount("https://", http_adapter)
session.mount("http://", http_adapter)


# ============================================================
# TEMEL YARDIMCILAR
# ============================================================

def normalize(text):
    text = str(text or "").strip()

    replacements = {
        "İ": "I", "ı": "i",
        "Ş": "S", "ş": "s",
        "Ğ": "G", "ğ": "g",
        "Ü": "U", "ü": "u",
        "Ö": "O", "ö": "o",
        "Ç": "C", "ç": "c",
    }

    for old, new in replacements.items():
        text = text.replace(old, new)

    return re.sub(r"\s+", " ", text).strip()


def clean_text(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def parse_number(value):
    value = clean_text(value)

    if not value or value in ("-", "—", "–", "None"):
        return None

    value = value.replace(",", ".")

    match = re.search(r"-?\d+(?:\.\d+)?", value)

    if not match:
        return None

    try:
        return float(match.group(0))
    except (ValueError, TypeError):
        return None


def normalize_header(value):
    return normalize(value).lower().replace(".", "").strip()


def find_column(headers, alternatives):
    normalized_headers = [
        normalize_header(value)
        for value in headers
    ]

    for alternative in alternatives:
        target = normalize_header(alternative)

        for index, header in enumerate(normalized_headers):
            if header == target:
                return index

    for alternative in alternatives:
        target = normalize_header(alternative)

        for index, header in enumerate(normalized_headers):
            if target and target in header:
                return index

    return None


def find_hp_column(headers, surface):
    """
    Pist bilgisine uygun HP sütununu tercih eder.
    Ayrı pist HP sütunları yoksa genel HP/Hnd sütununa döner.
    """

    normalized_headers = [
        normalize_header(value)
        for value in headers
    ]

    preferred = []

    if surface == "Çim":
        preferred = [
            "Hnd Çim",
            "Handikap Çim",
            "HP Çim",
        ]

    elif surface == "Kum":
        preferred = [
            "Hnd Kum",
            "Handikap Kum",
            "HP Kum",
        ]

    for name in preferred:
        target = normalize_header(name)

        for index, header in enumerate(normalized_headers):
            if header == target:
                return index

    return find_column(
        headers,
        ["Hnd", "HP", "Handikap"]
    )


# ============================================================
# FORM OKUMA VE PUANLAMA
# ============================================================

def parse_form(value):
    value = clean_text(value)

    if not value:
        return []

    # Acik ayiricili "10-1-2" kaydinda 10+ siralar 0 olarak tutulur.
    # TJK'nin yil ayracli "158-477" biciminde ise bloklar rakam
    # rakam acilir: [1, 5, 8, 4, 7, 7].
    tokens = re.findall(r"\d+", value)

    # Bazi resmi programlarda yil/blok ayiraci kullanilir:
    # "4600-68" ve "0-78863" gibi degerler alti tek haneli
    # form sonucudur. En az bir blok 3+ haneliyse tum rakamlari
    # koru; aksi halde "10-1-2" icindeki 10, 10. veya daha kotu
    # dereceyi temsil eder ve formda 0 sayilir.
    if any(len(token) >= 3 for token in tokens):
        compact = re.sub(r"[^0-9]", "", value)
        if compact:
            return [int(char) for char in compact[-6:]]

    # Tek basamakli ayiricisiz iki haneli sonuc (10., 11., 12. vb.)
    # iki ayri derece gibi okunmamali; 10+ derece formda 0 kabul edilir.
    if len(tokens) == 1 and len(tokens[0]) == 2 and int(tokens[0]) >= 10:
        return [0]

    if len(tokens) > 1 and any(
        len(token) == 2 and int(token) >= 10
        for token in tokens
    ):
        return [
            0 if int(token) >= 10 else int(token)
            for token in tokens
        ][-6:]

    compact = re.sub(r"[\s\-–—/]+", "", value)
    if re.fullmatch(r"\d{1,6}", compact):
        return [int(char) for char in compact[-6:]]

    results = []
    for token in tokens:
        if len(token) == 1:
            results.append(int(token))
        else:
            results.extend(int(char) for char in token)

    return results[-6:]


def form_score(form):
    """
    Form soldan saga eskiden yeniye okunur.
    En sagdaki son yaris en yuksek agirligi alir.
    """

    if not isinstance(form, (list, tuple)) or not form:
        return None

    points_map = {
        1: 100,
        2: 84,
        3: 70,
        4: 58,
        5: 46,
        6: 35,
        7: 25,
        8: 16,
        9: 10,
        0: 5,
    }

    total = 0.0
    total_weight = 0.0

    for index, result in enumerate(form):
        weight = index + 1
        # bool, Python'da int alt sınıfıdır; True yanlışlıkla 1. sıra
        # gibi 100 puan almamalı. Bozuk form girdisi nötr kabul edilir.
        points = points_map.get(result, 5) if _is_plain_int(result) else 5

        total += points * weight
        total_weight += weight

    if total_weight <= 0:
        return None

    return total / total_weight


def form_reliability(form):
    """
    Form gecmisi azsa form bilgisinin puana etkisini azaltir.
    Bu katsayi kazanma olasiligi degildir.
    """
    if (
        not isinstance(form, (list, tuple))
        or any(
            not _is_plain_int(result) or result < 0 or result > 9
            for result in form
        )
    ):
        return 0.0
    count = len(form)

    if count >= 6:
        return 1.00
    if count == 5:
        return 0.95
    if count == 4:
        return 0.88
    if count == 3:
        return 0.78
    if count == 2:
        return 0.62
    if count == 1:
        return 0.40
    return 0.0


def has_complete_data(horse):
    """Ana siralama ve kupon icin en az iki form sonucu ve gecerli HP gerekir."""
    if not isinstance(horse, dict):
        return False
    form = horse.get("form") or []
    hp = horse.get("hp")
    return (
        isinstance(form, (list, tuple))
        and len(form) >= 2
        and all(
            _is_plain_int(result) and 0 <= result <= 9
            for result in form
        )
        and isinstance(hp, (int, float))
        and not isinstance(hp, bool)
        and _is_finite_number(hp)
        and 0 < hp <= 140
    )


def has_valid_score(horse):
    if not isinstance(horse, dict):
        return False
    score = horse.get("score")
    return (
        isinstance(score, (int, float))
        and not isinstance(score, bool)
        and _is_finite_number(score)
    )


def has_rankable_data(horse):
    return has_complete_data(horse) and has_valid_score(horse)


def rankable_score(horse):
    return horse["score"] if has_valid_score(horse) else -1


def score_race(horses):
    """
    Form %55, HP %35, kilo %10 agirliklarini uygular.
    Eksik bilesenlerin agirligi mevcut bilesenlere yeniden dagitilir.
    Kilo puani ayni kosudaki tasinan kiloya gore ters dogrusal hesaplanir;
    en hafif at 100, en agir at 0, esit kilolar 50 alir.
    """
    valid_weights = []
    for horse in horses:
        if not isinstance(horse, dict):
            continue
        weight = horse.get("weight")
        if (
            isinstance(weight, (int, float))
            and not isinstance(weight, bool)
            and _is_finite_number(weight)
            and 35.0 <= weight <= 80.0
        ):
            valid_weights.append(float(weight))

    min_weight = min(valid_weights) if valid_weights else None
    max_weight = max(valid_weights) if valid_weights else None

    for horse in horses:
        if not isinstance(horse, dict):
            continue
        form = horse.get("form")
        fs = form_score(form)
        hp = horse.get("hp")
        weight = horse.get("weight")
        valid_hp = (
            isinstance(hp, (int, float))
            and not isinstance(hp, bool)
            and _is_finite_number(hp)
            and 0 < hp <= 140
        )
        valid_weight = (
            isinstance(weight, (int, float))
            and not isinstance(weight, bool)
            and _is_finite_number(weight)
            and 35.0 <= weight <= 80.0
        )

        components = []
        reliability = form_reliability(form)
        valid_form = fs is not None and reliability > 0.0

        if valid_form:
            adjusted_form = 50.0 + (fs - 50.0) * reliability
            components.append((adjusted_form, 0.55))

        if valid_hp:
            hp_score = max(0.0, min(100.0, (hp / 140.0) * 100.0))
            components.append((hp_score, 0.35))

        if valid_weight:
            if min_weight is None or max_weight is None or max_weight == min_weight:
                weight_score = 50.0
            else:
                weight_score = 100.0 * (
                    (max_weight - float(weight)) / (max_weight - min_weight)
                )
            components.append((weight_score, 0.10))

        if not components:
            horse["score"] = None
            horse["reliability"] = 0.0
            horse["data_confidence"] = 0.0
            continue

        total_weight = sum(component_weight for _, component_weight in components)
        raw_score = sum(
            value * component_weight
            for value, component_weight in components
        ) / total_weight

        if valid_form and valid_hp:
            coverage_factor = 1.0
            confidence = 45.0 + 55.0 * reliability
        elif valid_form:
            coverage_factor = 0.65
            confidence = 30.0 + 50.0 * reliability
        else:
            coverage_factor = 0.70
            confidence = 30.0

        # Kilo verisi yoksa mevcut form/HP guven puani korunur; varsa
        # veri kapsami en fazla 10 puanlik ek guven olarak yansitilir.
        if valid_weight:
            confidence = min(100.0, confidence + 10.0)

        adjusted_score = 50.0 + (raw_score - 50.0) * coverage_factor
        horse["raw_score"] = round(raw_score, 2)
        horse["coverage_factor"] = coverage_factor
        data_coverage = (
            (0.55 * reliability if valid_form else 0.0)
            + (0.35 if valid_hp else 0.0)
            + (0.10 if valid_weight else 0.0)
        )
        horse["score"] = round(adjusted_score, 2)
        horse["reliability"] = round(confidence, 1)
        # Veri yeterliligi, puanlamada kullanilabilen bilesenlerin gercek
        # agirlikli kapsamini ve form gecmisinin uzunlugunu yansitir.
        # Bu deger kazanma olasiligi veya tahmin gucu degildir.
        horse["data_confidence"] = round(data_coverage * 100.0, 1)

    horses.sort(
        key=lambda horse: (
            has_rankable_data(horse),
            rankable_score(horse)
        ),
        reverse=True
    )
    return horses


# ============================================================
# AT ISMI TEMIZLEME
# ============================================================

def parse_horse_name(value):
    value = clean_text(value)

    # At numarası ayrı sütunda olsa bile hücre/link metninde tek başına
    # kalabilen kapanış noktalama işaretlerini de temizle.
    value = re.sub(
        r"^\s*\d+\s*(?:[.)-]\s*)*",
        "",
        value
    )
    value = re.sub(r"^\s*[.)-]+\s*", "", value)

    gear_patterns = [
        r"(?:KG|DB|SKG|SK|GKR)\s*(?="
        r"Kapalı|Dil Bağı|Starta|K Kulaklık|"
        r"Göz Koruyucu|Önden Giriş"
        r")",
        r"Kapalı Gözlük",
        r"Dil Bağı",
        r"Starta Kadar",
        r"K Kulaklık",
        r"Göz Koruyucu",
        r"Önden Giriş",
        r"\bÖG\b",
    ]

    cut_positions = []

    for pattern in gear_patterns:
        match = re.search(
            pattern,
            value,
            flags=re.IGNORECASE
        )

        if match:
            cut_positions.append(match.start())

    if cut_positions:
        value = value[:min(cut_positions)]

    value = re.sub(
        r"(?:KG|DB|SKG|SK|GKR)$",
        "",
        value,
        flags=re.IGNORECASE
    )

    value = re.sub(r"₺.*$", "", value)

    return clean_text(value)


def get_horse_name_from_cell(cell):
    links = cell.find_all("a")

    for link in links:
        link_text = clean_text(
            link.get_text(" ", strip=True)
        )

        if len(link_text) >= 2:
            cleaned = parse_horse_name(link_text)

            if cleaned:
                return cleaned

    return parse_horse_name(
        cell.get_text(" ", strip=True)
    )


# ============================================================
# AT SATIRI OKUMA
# ============================================================


def parse_compact_statistics(value, form_is_separate=False):
    """
    PDFOzet'teki birleşik İstatistik alanını güvenli biçimde ayırır.

    Dört parça: HP, KGS, s20, form.
    Üç parça: HP yok; KGS, s20, form.
    Belirsiz veya eksik biçimler tahmin edilmez.
    """
    value = clean_text(value)
    if not value:
        return None

    parts = value.split()
    if len(parts) not in (3, 4):
        return None

    # Standart PDFOzet'te "Derece/İstatistik" alanı HP/KGS/s20,
    # "Son Değer" alanı ise formu ayrı verir. Alternatif özet
    # şablonunda dört değer aynı hücreye birleştirilir.
    if form_is_separate and len(parts) == 3:
        if not all(re.fullmatch(r"\d{1,3}", part) for part in parts):
            return None
        hp, kgs, s20 = [int(part) for part in parts]
        form = []
    else:
        if not all(re.fullmatch(r"\d{1,3}", part) for part in parts[:-1]):
            return None
        if not re.fullmatch(r"[0-9\-–—/]+", parts[-1]):
            return None
        numeric = [int(part) for part in parts[:-1]]
        if len(parts) == 4:
            hp, kgs, s20 = numeric
        else:
            hp = None
            kgs, s20 = numeric

        # İki kısa rakam (örn. 87), ayraçsız iki form derecesi olabilir.
        if re.fullmatch(r"[1-9]{2}", parts[-1]):
            form = [int(char) for char in parts[-1]]
        else:
            form = parse_form(parts[-1])
        if not form:
            return None

    # KGS gün sayısıdır; s20 son 20 yarış içindeki start sayısıdır.
    if not 0 <= kgs <= 999 or not 0 <= s20 <= 20:
        return None
    if hp is not None and not 0 <= hp <= 200:
        return None

    return {
        "hp": float(hp) if hp is not None else None,
        "kgs": kgs,
        "s20": s20,
        "form": form,
    }


def parse_horse_row(row, headers, surface=""):
    cells = row.find_all(
        ["td", "th"],
        recursive=False
    )

    # Sutun indeksleri yalnizca satir hucre sayisi baslikla ayniysa
    # guvenlidir. Eksik hucreli satiri okumak HP/form alanlarini kaydirabilir.
    if not cells or len(cells) != len(headers):
        return None

    values = [
        clean_text(cell.get_text(" ", strip=True))
        for cell in cells
    ]

    no_col = find_column(
        headers,
        ["No", "Forma No", "At No"]
    )

    name_col = find_column(
        headers,
        ["At İsmi", "At Adı", "At"]
    )

    age_col = find_column(headers, ["Yaş"])
    weight_col = find_column(headers, ["Kilo", "Siklet"])
    jockey_col = find_column(headers, ["Jokey"])
    start_col = find_column(headers, ["St", "Start"])
    form_col = find_column(headers, ["Son 6", "Son 6 Y.", "Son Değer", "Son Deger", "Form"])
    hp_col = find_hp_column(headers, surface)
    statistics_col = find_column(headers, ["İstatistik", "Istatistik"])
    kgs_col = find_column(headers, ["KGS"])
    s20_col = find_column(headers, ["s20", "Son 20"])

    if name_col is None or name_col >= len(cells):
        return None

    name = get_horse_name_from_cell(cells[name_col])

    if not name or len(name) < 2:
        return None

    number = None

    if no_col is not None and no_col < len(values):
        number = parse_number(values[no_col])

    if number is None:
        match = re.match(
            r"^\s*(\d+)",
            values[name_col]
        )

        if match:
            number = float(match.group(1))

    if (
        number is None
        or not math.isfinite(number)
        or not float(number).is_integer()
        or number < 1
        or number > 30
    ):
        return None

    weight = (
        parse_number(values[weight_col])
        if weight_col is not None and weight_col < len(values)
        else None
    )

    hp = (
        parse_number(values[hp_col])
        if hp_col is not None and hp_col < len(values)
        else None
    )

    start = (
        clean_text(values[start_col])
        if start_col is not None and start_col < len(values)
        else ""
    )

    form = (
        parse_form(values[form_col])
        if form_col is not None and form_col < len(values)
        else []
    )

    kgs = None
    s20 = None
    if kgs_col is not None and kgs_col < len(values):
        candidate = parse_number(values[kgs_col])
        if candidate is not None and math.isfinite(candidate) and candidate.is_integer() and 0 <= candidate <= 999:
            kgs = int(candidate)
    if s20_col is not None and s20_col < len(values):
        candidate = parse_number(values[s20_col])
        if candidate is not None and math.isfinite(candidate) and candidate.is_integer() and 0 <= candidate <= 20:
            s20 = int(candidate)

    if (
        statistics_col is not None
        and statistics_col < len(values)
        and (hp is None or not form or kgs is None or s20 is None)
    ):
        compact_stats = parse_compact_statistics(
            values[statistics_col],
            form_is_separate=form_col is not None,
        )
        if compact_stats:
            if hp is None:
                hp = compact_stats["hp"]
            if not form:
                form = compact_stats["form"]
            if kgs is None:
                kgs = compact_stats["kgs"]
            if s20 is None:
                s20 = compact_stats["s20"]

    jockey = (
        clean_text(values[jockey_col])
        if jockey_col is not None and jockey_col < len(values)
        else ""
    )

    age = (
        clean_text(values[age_col])
        if age_col is not None and age_col < len(values)
        else ""
    )

    return {
        "number": int(number),
        "name": name,
        "age": age,
        "weight": weight,
        "jockey": jockey,
        "start": start,
        "hp": hp,
        "form": form,
        "kgs": kgs,
        "s20": s20,
        "score": None,
        "reliability": 0.0,
        "data_confidence": 0.0,
    }


# ============================================================
# SAYFA ERISIMI
# ============================================================

def get_page(track_slug, date_slug):
    urls = [
        f"{BASE_URL}/{track_slug}/{date_slug}",
        f"{BASE_URL}/{track_slug}",
    ]

    last_error = "Sayfa bulunamadı"

    for url in urls:
        for attempt in range(3):
            try:
                response = session.get(
                    url,
                    timeout=25
                )

                if response.status_code == 404:
                    last_error = (
                        "Bu tarihte program sayfası bulunamadı"
                    )
                    break

                response.raise_for_status()

                if len(response.text) < 1000:
                    last_error = "Sayfa içeriği yetersiz"
                    break

                # Tarihli adres 404 verirse pist ana sayfası yedek olarak
                # denenebilir; ancak bu sayfanın istenen güne ait olduğu
                # içerikten doğrulanmadan eski/başka gün programı kullanılmaz.
                if url.endswith(f"/{track_slug}"):
                    page_text = normalize(
                        BeautifulSoup(
                            response.text,
                            "html.parser",
                        ).get_text(" ", strip=True)
                    ).lower()
                    expected_date = normalize(
                        date_slug.replace("-", " ")
                    ).lower()
                    if expected_date not in page_text:
                        last_error = (
                            "Pist ana sayfasındaki tarih istenen "
                            "yarış günüyle eşleşmiyor"
                        )
                        break

                return response.text, url

            except requests.RequestException as exc:
                status_code = getattr(
                    getattr(exc, "response", None),
                    "status_code",
                    None,
                )

                # 401/403 erisim/yetki hatalari gecici degildir.
                # Ayni kaynaga tekrar istek atmak yerine hizlica dur.
                if status_code in (401, 403):
                    last_error = (
                        f"HTTP {status_code}: Kaynak erisimi reddedildi"
                    )
                    raise RuntimeError(last_error) from exc

                last_error = str(exc)

                if attempt < 2:
                    wait_seconds = 1 + attempt * 2
                    print(
                        f"Sayfa gecici erisim hatasi; "
                        f"{wait_seconds} sn sonra tekrar denenecek: "
                        f"{url} | {exc}",
                        flush=True
                    )
                    time.sleep(wait_seconds)

    raise RuntimeError(last_error)


def official_pdf_program_url(track_name, date_slug):
    """TJK'nin doğrulanmış PDFOzet URL düzeninden günlük program adresi üretir."""
    try:
        race_date = parse_tjk_date_slug(date_slug)
    except (TypeError, ValueError) as exc:
        raise ValueError("PDF program tarihi GG-AA-YYYY biçiminde olmalı") from exc

    track_labels = {
        "ADANA": "Adana",
        "ANKARA": "Ankara",
        "ANTALYA": "Antalya",
        "BURSA": "Bursa",
        "ISTANBUL": "İstanbul",
        "IZMIR": "İzmir",
        "KOCAELI": "Kocaeli",
    }
    track_key = normalize(track_name).upper()
    track_label = track_labels.get(track_key)
    if not track_label:
        raise ValueError(f"PDF için desteklenmeyen hipodrom: {track_name}")

    date_path = race_date.strftime("%Y-%m-%d")
    date_file = race_date.strftime("%d.%m.%Y")
    filename = f"{date_file}-{track_label}-GunlukYarisProgrami-TR.pdf"
    return (
        "https://medya-cdn.tjk.org/raporftp/TJKPDF/"
        f"{race_date.year}/{date_path}/PDFOzet/GunlukYarisProgrami/"
        f"{quote(filename)}"
    )


def official_pdf_program_fallback_url(track_name, date_slug):
    """TJK'nin yeni resmiprogram günlük PDF adresini üretir."""
    try:
        race_date = parse_tjk_date_slug(date_slug)
    except (TypeError, ValueError) as exc:
        raise ValueError("Resmî program tarihi GG-AA-YYYY biçiminde olmalı") from exc

    track_labels = {
        "ADANA": "Adana",
        "ANKARA": "Ankara",
        "ANTALYA": "Antalya",
        "BURSA": "Bursa",
        "ISTANBUL": "İstanbul",
        "IZMIR": "İzmir",
        "KOCAELI": "Kocaeli",
    }
    track_key = normalize(track_name).upper()
    track_label = track_labels.get(track_key)
    if not track_label:
        raise ValueError(f"Resmî PDF için desteklenmeyen hipodrom: {track_name}")

    date_file = race_date.strftime("%Y%m%d")
    filename = f"{date_file}-resmi-program-{track_label}.pdf"
    return (
        "https://medya-cdn.tjk.org/resmiprogram/"
        f"{race_date.year}/{quote(filename)}"
    )


class OfficialProgramNotFoundError(RuntimeError):
    """Bu hipodrom/tarih icin iki resmi program PDF adresi de 404 dondu."""


def get_official_pdf_program(track_name, date_slug):
    """Eski PDFOzet ve yeni resmiprogram adreslerini sırayla dener."""
    urls = [
        official_pdf_program_url(track_name, date_slug),
        official_pdf_program_fallback_url(track_name, date_slug),
    ]
    expected_date = parse_tjk_date_slug(date_slug).strftime("%d.%m.%Y")
    failures = []
    not_found_urls = []

    for source_url in urls:
        try:
            response = session.get(source_url, timeout=25)
            response.raise_for_status()
            payload = getattr(response, "content", b"")
            races = parse_pdf_races(
                payload,
                track_name,
                source_url,
                expected_date,
            )
            if not races:
                raise ValueError("Resmî PDF içinde doğrulanabilir koşu bulunamadı")
            return races
        except requests.HTTPError as exc:
            response = getattr(exc, "response", None)
            if getattr(response, "status_code", None) == 404:
                not_found_urls.append(source_url)
            failures.append(f"{source_url}: {type(exc).__name__}: {exc}")
        except Exception as exc:
            failures.append(f"{source_url}: {type(exc).__name__}: {exc}")

    if len(not_found_urls) == len(urls):
        raise OfficialProgramNotFoundError(
            "Bu tarih/hipodrom icin resmi program PDF'i bulunamadi (tum adresler 404): "
            + " | ".join(not_found_urls)
        )

    raise RuntimeError(
        "Tüm resmî PDF adresleri başarısız: " + " | ".join(failures)
    )


def get_track_program(track_name, track_slug, date_slug):
    """
    Önce mevcut HTML kaynağını dener; erişim/ayrıştırma başarısızsa
    doğrulanmış resmî PDFOzet kaynağına geçer.
    """
    html_error = None
    try:
        html, page_url = get_page(track_slug, date_slug)
        races = parse_races(html, track_name, page_url)
        if races:
            return races, html, page_url, "HTML"
        html_error = RuntimeError("HTML kaynağında doğrulanabilir koşu bulunamadı")
    except Exception as exc:
        html_error = exc

    try:
        races = get_official_pdf_program(track_name, date_slug)
        if not races:
            raise ValueError("Resmî PDF içinde doğrulanabilir koşu bulunamadı")
        return races, "", races[0].get("source", ""), "PDF"
    except OfficialProgramNotFoundError as pdf_error:
        html_response = getattr(html_error, "response", None)
        html_status = getattr(html_response, "status_code", None)
        html_message = str(html_error)
        wrapped_status = re.search(
            r"\bHTTP\s+(404)\b",
            html_message,
            flags=re.IGNORECASE,
        )
        html_program_not_found = (
            "bu tarihte program sayfası bulunamadı" in html_message.lower()
        )
        if (
            (
                isinstance(html_error, requests.HTTPError)
                and html_status == 404
            )
            or wrapped_status is not None
            or html_program_not_found
        ):
            status_label = (
                f"HTTP {html_status}"
                if html_status in (403, 404)
                else (
                    f"HTTP {wrapped_status.group(1)}"
                    if wrapped_status is not None
                    else "program sayfası 404"
                )
            )
            raise OfficialProgramNotFoundError(
                f"HTML kaynağı {status_label} döndürdü; {pdf_error}"
            ) from pdf_error
        raise RuntimeError(
            f"HTML kaynağı erişim/ayrıştırma sorunu "
            f"({type(html_error).__name__}: {html_error}); "
            f"resmî PDF de bulunamadı ({pdf_error})"
        ) from pdf_error
    except Exception as pdf_error:
        raise RuntimeError(
            f"HTML kaynağı başarısız ({type(html_error).__name__}: {html_error}); "
            f"resmî PDF kaynağı da başarısız ({type(pdf_error).__name__}: {pdf_error})"
        ) from pdf_error


# ============================================================
# KOSU BAGLAMI
# ============================================================

def get_race_context(table):
    context_parts = []

    for element in table.previous_elements:
        if getattr(element, "name", None) == "table":
            break

        if isinstance(element, str):
            value = clean_text(element)

            if value:
                context_parts.append(value)

    context_parts.reverse()

    return clean_text(" ".join(context_parts))


def get_race_following_context(table):
    context_parts = []

    for element in table.next_elements:
        parent = getattr(element, "parent", None)
        inside_current_table = False

        while parent is not None:
            if parent is table:
                inside_current_table = True
                break

            parent = getattr(parent, "parent", None)

        if inside_current_table:
            continue

        if getattr(element, "name", None) == "table":
            break

        if isinstance(element, str):
            value = clean_text(element)

            if value:
                context_parts.append(value)

    return clean_text(" ".join(context_parts))


# ============================================================
# ALTILI BASLANGIC ISARETI
# ============================================================

def has_sixfold_marker(text):
    normalized = normalize(text).lower()

    patterns = [
        r"6\s*['’]?\s*li\s*ganyan\s*bu\s*kosudan\s*baslar",
        r"6\s*['’]?\s*li\s*ganyan\s*bu\s*kosudan\s*itibaren",
        r"6\s*['’]?\s*li\s*ganyan\s*\d+\s*\.?\s*kosudan\s*baslar",
        r"alt[iı]l[iı]\s*ganyan\s*bu\s*kosudan\s*baslar",
        r"alt[iı]l[iı]\s*ganyan\s*\d+\s*\.?\s*kosudan\s*baslar",
    ]

    for pattern in patterns:
        if re.search(pattern, normalized):
            return True

    if (
        re.search(r"6\s*['’]?\s*li\s*ganyan", normalized)
        and re.search(r"bu\s*kosudan\s*baslar", normalized)
    ):
        return True

    return False


def get_race_info(table, race_number):
    info = {
        "number": race_number,
        "time": "",
        "distance": "",
        "surface": "",
        "race_type": "",
        "expected_horses": None,
        "sixfold_start": False,
        "horses": [],
        "source": "",
        "data_warning": "",
    }

    context = get_race_context(table)
    normalized = normalize(context).lower()

    following_context = get_race_following_context(table)

    # Resmi TJK PDF/PDFOzet ciktilarinda saat hem 17:45
    # hem de 17.45 biciminde gorulebilir. Arsiv icin tek HH:MM
    # bicimine normalize et.
    time_matches = re.findall(
        r"\bkosu\b[^0-9]{0,40}(\d{1,2})[:.](\d{2})\b",
        normalized
    )

    if time_matches:
        hour, minute = time_matches[-1]
        info["time"] = f"{int(hour):02d}:{minute}"

    distance_matches = re.findall(
        r"\b(\d{3,4})\s*m\b",
        normalized,
        flags=re.IGNORECASE
    )

    if distance_matches:
        info["distance"] = distance_matches[-1] + " m"

    surface_matches = list(
        re.finditer(
            r"\b(sentetik|kum|cim)\b",
            normalized,
            flags=re.IGNORECASE
        )
    )

    if surface_matches:
        surface = surface_matches[-1].group(1)

        if surface == "cim":
            info["surface"] = "Çim"
        elif surface == "kum":
            info["surface"] = "Kum"
        elif surface == "sentetik":
            info["surface"] = "Sentetik"

    count_matches = re.findall(
        r"[·|]\s*(\d{1,2})\s*at\b",
        normalized
    )

    if count_matches:
        info["expected_horses"] = int(count_matches[-1])

    info["sixfold_start"] = has_sixfold_marker(
        following_context
    )

    info["race_type"] = context[-220:]

    return info


# ============================================================
# YARIS TABLOLARINI BULMA
# ============================================================

def is_horse_table(table):
    header_row = table.find("tr")

    if not header_row:
        return False

    headers = [
        clean_text(cell.get_text(" ", strip=True))
        for cell in header_row.find_all(
            ["th", "td"],
            recursive=False
        )
    ]

    normalized_headers = [
        normalize_header(value)
        for value in headers
    ]

    has_number_column = "no" in normalized_headers
    # Resmî PDFOzet düzeninde at adı bazen yalnızca "At" başlığıyla,
    # numara ise ayrı "No" sütununda verilir.
    has_named_horse_column = (
        any(
            header in ("at ismi", "at adi")
            for header in normalized_headers
        )
        or ("at" in normalized_headers and has_number_column)
    )

    # Resmi TJK programlarinda bazi tablolarda ayri "No" sutunu yoktur;
    # at numarasi "At" hucre metninin basinda yer alir (orn. "1 ALTINBORA").
    # Bu bicimi yalnizca Kilo + HP + Son 6 Y. sutunlari da varsa kabul et.
    # Ayrıntılı resmî TJK PDF tablolarında at numarası bazen ayrı
    # "No" sütununda değil, "At İsmi" hücresinin başında yer alır:
    # ör. "1.ÇEŞME KALESİ". Bu düzeni yalnızca Kilo/Siklet, HP ve
    # form sütunları da mevcutsa kabul et; sıradan metin tablolarını
    # yanlışlıkla yarış tablosu sayma.
    embedded_name_header = next(
        (
            header for header in ("at", "at ismi", "at adi")
            if header in normalized_headers
        ),
        None,
    )
    embedded_number_layout = (
        embedded_name_header is not None
        and not has_number_column
        and any(header in ("kilo", "siklet") for header in normalized_headers)
        and any(header in ("hp", "h p", "handikap", "hnd") for header in normalized_headers)
        and any(
            "son 6" in header
            or header in ("son deger", "form")
            for header in normalized_headers
        )
    )

    if has_named_horse_column and has_number_column:
        return True

    if not embedded_number_layout:
        return False

    name_index = normalized_headers.index(embedded_name_header)
    for row in table.find_all("tr")[1:]:
        cells = row.find_all(["td", "th"], recursive=False)
        if len(cells) != len(headers):
            continue
        value = clean_text(cells[name_index].get_text(" ", strip=True))
        # TJK PDF metin katmaninda numara ile isim arasinda bosluk
        # olmayabilir: "1.ÇEŞME KALESİ" ve "2.SİYAH PENÇE".
        if re.match(r"^\s*\d{1,2}\s*[.)-]?\s*\S", value):
            return True

    return False


def parse_races(html, track_name, source_url):
    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    races = []
    race_table_number = 0

    tables = soup.find_all("table")

    for table in tables:
        if not is_horse_table(table):
            continue

        # Bos/bozuk bir kosu tablosu atlansa bile sonraki kosularin
        # numarasi kaydirilmaz; tablo sirasi korunur.
        race_table_number += 1

        header_row = table.find("tr")

        headers = [
            clean_text(cell.get_text(" ", strip=True))
            for cell in header_row.find_all(
                ["th", "td"],
                recursive=False
            )
        ]

        race_number = race_table_number

        info = get_race_info(
            table,
            race_number
        )

        horses = []

        for row in table.find_all("tr")[1:]:
            horse = parse_horse_row(
                row,
                headers,
                info["surface"]
            )

            if horse:
                horses.append(horse)

        if not horses:
            continue

        # Tekrarlanan at numaralarini sessizce ezme; kosuyu kuskulu
        # olarak isaretle ve bu kosudan kupon cikarma.
        seen_numbers = set()
        duplicate_numbers = set()
        for horse in horses:
            number = horse["number"]
            if number in seen_numbers:
                duplicate_numbers.add(number)
            seen_numbers.add(number)

        unique = {}
        for horse in horses:
            unique.setdefault(horse["number"], horse)
        horses = list(unique.values())

        if len(horses) < 2:
            continue

        if duplicate_numbers:
            info["data_warning"] = (
                "Tekrarlanan at numarasi: "
                + ", ".join(str(x) for x in sorted(duplicate_numbers))
            )

        info["horses"] = score_race(horses)
        info["source"] = source_url
        info["track"] = track_name

        if info["expected_horses"] is not None:
            if info["expected_horses"] != len(horses):
                count_warning = (
                    f"Beklenen {info['expected_horses']} at, "
                    f"okunan {len(horses)} at"
                )
                existing_warning = info.get("data_warning")
                info["data_warning"] = (
                    f"{existing_warning}; {count_warning}"
                    if existing_warning
                    else count_warning
                )

        races.append(info)

    return races


def _validate_pdf_race_sequence(races):
    """Eksik, yinelenen veya 1'den başlamayan PDF koşu dizisini reddeder."""
    if not isinstance(races, list) or not races:
        raise ValueError("PDF içinde doğrulanabilir koşu tablosu bulunamadı")
    numbers = [race.get("number") for race in races if isinstance(race, dict)]
    if len(numbers) != len(races):
        raise ValueError("PDF koşu listesinde bozuk kayıt var")
    if (
        any(not _is_plain_int(number) or number < 1 for number in numbers)
        or numbers != list(range(1, len(numbers) + 1))
    ):
        raise ValueError("PDF koşu numaraları eksik, yinelenmiş veya sırasız")
    return races


def parse_pdf_race_time(race_header, nearby_blocks=()):
    """PDF kosu basligindan yalnizca gecerli HH:MM saatini alir."""
    candidates = [race_header]
    if isinstance(nearby_blocks, (list, tuple)):
        candidates.extend(
            value for value in nearby_blocks if isinstance(value, str)
        )

    for candidate in candidates:
        normalized = normalize(candidate).lower()
        for match in re.finditer(
            r"(?<!\d)(\d{1,2})[.:](\d{2})(?!\d)",
            normalized,
        ):
            hour = int(match.group(1))
            minute = int(match.group(2))
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return f"{hour:02d}:{minute:02d}"
    return ""


def pdf_program_date_matches(document_text, expected_date):
    """Eski sayısal ve yeni Türkçe uzun tarihli resmî PDF biçimlerini doğrular."""
    normalized_document = normalize(document_text).lower()
    normalized_expected = normalize(expected_date).lower()
    if normalized_expected and normalized_expected in normalized_document:
        return True

    try:
        race_date = datetime.strptime(expected_date, "%d.%m.%Y").date()
    except (TypeError, ValueError):
        return False

    month_names = (
        "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
        "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
    )
    long_date = normalize(
        f"{race_date.day} {month_names[race_date.month - 1]} {race_date.year}"
    ).lower()
    return long_date in normalized_document


def map_resmiprogram_horse_row(raw_row):
    """Map the current official resmiprogram 11-column horse row to parser fields."""
    if not isinstance(raw_row, (list, tuple)) or len(raw_row) != 11:
        return None
    # Official layout: No, At adı, yaş/orijin, kilo, jokey, sahip,
    # antrenör, start, H.P., Son 6 Y., takı.
    return [
        raw_row[0], raw_row[1], raw_row[10], raw_row[2], raw_row[3],
        raw_row[4], raw_row[5], raw_row[8], "", "", raw_row[9],
    ]

def map_pdfozet_horse_row(raw_row):
    """Map supported PDFOzet horse-row layouts to the shared parser schema."""
    if not isinstance(raw_row, (list, tuple)):
        return None
    if len(raw_row) == 11:
        # Legacy layout without the empty image column.
        return list(raw_row)
    if len(raw_row) == 12:
        # Standard layout: the third cell is an empty image column.
        return [
            raw_row[0], raw_row[1], raw_row[3], raw_row[4], raw_row[5],
            raw_row[6], raw_row[7], raw_row[8], raw_row[9], raw_row[10],
            raw_row[11],
        ]
    if len(raw_row) == 13:
        # New PDFOzet layout adds the trainer column before H.P.
        # Keep the established scoring schema; trainer is not scored.
        return [
            raw_row[0], raw_row[1], raw_row[3], raw_row[4], raw_row[5],
            raw_row[6], raw_row[7], raw_row[9], raw_row[10], raw_row[11],
            raw_row[12],
        ]
    return None


def extract_pdf_race_metadata(metadata):
    """Extract distance and surface from old abbreviations or new METRE labels."""
    metadata = clean_text(metadata)
    normalized = normalize(metadata).lower()
    distance_match = re.search(r"\b(\d{3,4})\s*(?:m|metre)\b", normalized)
    surface_match = re.search(r"(sentetik|kum|cim)", normalized)
    surface = ""
    if surface_match:
        surface = {
            "sentetik": "Sentetik",
            "kum": "Kum",
            "cim": "Çim",
        }[surface_match.group(1)]
    race_type = metadata
    if distance_match:
        race_type = metadata[:distance_match.start()].strip(" ,;-")
    distance = distance_match.group(1) + " m" if distance_match else ""
    return distance, surface, race_type



def resmiprogram_metadata_table_info(table):
    """Read the small race-header table that precedes a resmiprogram horse table."""
    rows = table.extract()
    if not rows or not rows[0] or len(rows[0]) > 5:
        return None

    race_numbers = []
    text_parts = []
    for row in rows:
        for cell in row:
            value = clean_text(cell)
            if not value:
                continue
            if re.fullmatch(r"\d{1,2}", value):
                number = int(value)
                if 1 <= number <= 15:
                    race_numbers.append(number)
            else:
                text_parts.append(value)

    if not race_numbers:
        return None
    return race_numbers[0], clean_text(" ".join(text_parts))


def extract_resmiprogram_horse_chunks(page_blocks, table_bbox):
    """Extract horse records from text blocks overlapping the official horse table."""
    chunks = []
    for block in page_blocks:
        if (
            len(block) < 5
            or block[1] < table_bbox[1] - 1
            or block[3] > table_bbox[3] + 2
        ):
            continue

        lines = [
            clean_text(value)
            for value in str(block[4]).splitlines()
            if clean_text(value)
        ]
        starts = []
        for index, line in enumerate(lines[:-1]):
            match = re.match(r"^(\d{1,2})\s+(.+)$", line)
            if match and re.match(r"^\d+\s*y\b", lines[index + 1], re.IGNORECASE):
                starts.append((index, match))

        for start_index, (line_index, match) in enumerate(starts):
            end_index = (
                starts[start_index + 1][0]
                if start_index + 1 < len(starts)
                else len(lines)
            )
            chunks.append((
                int(match.group(1)),
                match.group(2).strip(),
                lines[line_index + 1:end_index],
            ))

    return chunks


def map_resmiprogram_horse_chunk(number, name, lines):
    """Map a text-extracted official horse record to the common scoring row."""
    if (
        not _is_plain_int(number)
        or not 1 <= number <= 30
        or not isinstance(name, str)
        or not name.strip()
        or not isinstance(lines, (list, tuple))
        or not lines
    ):
        return None

    age = clean_text(lines[0])
    remaining = [clean_text(value) for value in lines[1:] if clean_text(value)]
    weight = ""

    # Some PDF rows append the weight to the end of the age/origin line.
    trailing_weight = re.search(r"\s+(\d{2}(?:[.,]\d)?)$", age)
    if trailing_weight:
        try:
            value = float(trailing_weight.group(1).replace(",", "."))
            if 40 <= value <= 80:
                weight = trailing_weight.group(1)
                age = age[:trailing_weight.start()].strip()
        except (TypeError, ValueError, OverflowError):
            pass

    if not weight and remaining and re.fullmatch(r"\d{2}(?:[.,]\d)?", remaining[0]):
        try:
            value = float(remaining[0].replace(",", "."))
            if 40 <= value <= 80:
                weight = remaining.pop(0)
        except (TypeError, ValueError, OverflowError):
            pass

    if len(remaining) < 4:
        return None

    if (
        len(remaining) == 6
        and re.fullmatch(r"\d{1,2}", remaining[2])
        and 1 <= int(remaining[2]) <= 30
    ):
        # PyMuPDF sometimes joins the owner and trainer columns into one
        # text line. A trainer's initial (e.g. "O. Taşdemir") marks the split.
        jockey = remaining[0]
        combined_owner_trainer = remaining[1]
        split_matches = list(re.finditer(
            r"\s+((?:[A-ZÇĞİÖŞÜ]\.\s*){1,2}[^ ]+.*)$",
            combined_owner_trainer,
        ))
        if split_matches:
            split_at = split_matches[-1].start()
            owner = combined_owner_trainer[:split_at].strip()
            trainer = combined_owner_trainer[split_at:].strip()
        else:
            owner = combined_owner_trainer
            trainer = ""
        start = remaining[2]
        tail = remaining[3:]
    else:
        jockey, owner, trainer, start = remaining[:4]
        tail = remaining[4:]

    if not re.fullmatch(r"\d{1,2}", start):
        return None
    if not 1 <= int(start) <= 30:
        return None

    hp = ""
    form = ""
    tack = ""
    if len(tail) >= 3:
        hp, form, tack = tail[:3]
    elif len(tail) == 2:
        # A missing HP is represented by an omitted line in some PDFs.
        form, tack = tail
    elif len(tail) == 1:
        if re.search(r"\b(?:KG|DB|SK|KUL|SKG|GKR|YP)\b", tail[0], re.IGNORECASE):
            tack = tail[0]
        else:
            form = tail[0]

    return [
        str(number), name.strip(), tack, age, weight,
        jockey, owner, hp, "", "", form,
    ]


def extract_resmiprogram_table_horses(rows, surface):
    """Parse the alternate official layout with column values inside header cells."""
    if not rows or len(rows) < 2:
        return []

    name_values = []
    for cell in rows[0]:
        lines = [
            clean_text(value)
            for value in str(cell or "").splitlines()
            if clean_text(value)
        ]
        if lines and normalize(lines[0]).lower() == "at":
            name_values = lines[1:]
            break

    names = []
    for value in name_values:
        match = re.match(r"^(\d{1,2})\s+(.+)$", value)
        if match:
            names.append((int(match.group(1)), match.group(2).strip()))

    if len(names) < 2:
        return []

    def column_values(label):
        target = normalize_header(label)
        for column_index, cell in enumerate(rows[0]):
            lines = [
                clean_text(value)
                for value in str(cell or "").splitlines()
                if clean_text(value)
            ]
            if not lines or normalize_header(lines[0]) != target:
                continue

            values = lines[1:]
            if len(values) >= len(names):
                return values[:len(names)]

            if column_index < len(rows[1]) and rows[1][column_index]:
                values = [
                    clean_text(value)
                    for value in str(rows[1][column_index]).splitlines()
                    if clean_text(value)
                ]
                if len(values) >= len(names):
                    return values[:len(names)]
            return values

        return []

    columns = {
        "age": column_values("Yaş / Don / Cinsiyet / Orijin"),
        "weight": column_values("Kilo"),
        "jockey": column_values("Jokey"),
        "owner": column_values("Sahip"),
        "trainer": column_values("Antrenör"),
        "start": column_values("Start"),
        "hp": column_values("H.P."),
        "form": column_values("Son 6 Y."),
        "tack": column_values("Takı"),
    }

    horses = []
    for index, (number, name) in enumerate(names):
        values = {
            key: items[index] if index < len(items) else ""
            for key, items in columns.items()
        }
        mapped = [
            str(number), name, values["tack"], values["age"],
            values["weight"], values["jockey"], values["owner"],
            values["hp"], "", "", values["form"],
        ]
        row_soup = BeautifulSoup("<tr></tr>", "html.parser")
        row = row_soup.find("tr")
        for value in mapped:
            cell = row_soup.new_tag("td")
            cell.string = clean_text(value)
            row.append(cell)

        horse = parse_horse_row(row, [
            "No", "At İsmi", "Takı", "Yaş", "Kilo", "Jokey",
            "Sahip", "HP", "KGS", "s20", "Son Değer",
        ], surface)
        if horse is None:
            raise ValueError(
                f"{number} numaralı atın sütun verileri doğrulanamadı"
            )
        horses.append(horse)

    return horses


def pdf_race_has_sixfold_start(metadata):
    """Detect a sixfold start even when another pool is named in between."""
    normalized = normalize(metadata).lower()
    return bool(re.search(
        r"6\s*['’]?\s*li\s+ganyan\b.{0,120}\bbu\s+kosudan\s+baslar",
        normalized,
    ))


def parse_resmiprogram_document(document, track_name, source_url):
    """Parse the current official TJK resmiprogram layout without guessing columns."""
    headers = [
        "No", "At İsmi", "Takı", "Yaş", "Kilo", "Jokey",
        "Sahip", "HP", "KGS", "s20", "Son Değer",
    ]
    races = []

    for page in document:
        try:
            tables = page.find_tables().tables
        except Exception as exc:
            raise ValueError(
                f"Resmî PDF tablo yapısı okunamadı: {type(exc).__name__}"
            ) from exc

        page_blocks = [
            block for block in page.get_text("blocks") if len(block) >= 5
        ]

        for table_index, horse_table in enumerate(tables):
            rows = horse_table.extract()
            if not rows or len(rows) < 2 or len(rows[0]) < 12:
                continue

            table_bbox = horse_table.bbox
            metadata_candidates = []
            for previous_table in tables[:table_index]:
                info = resmiprogram_metadata_table_info(previous_table)
                if (
                    info
                    and previous_table.bbox[3] <= table_bbox[1] + 2
                    and table_bbox[1] - previous_table.bbox[3] <= 100
                ):
                    metadata_candidates.append((
                        previous_table.bbox[3],
                        previous_table,
                        info,
                    ))

            if not metadata_candidates:
                continue

            _, metadata_table, (race_number, metadata_text) = max(
                metadata_candidates,
                key=lambda item: item[0],
            )

            if metadata_text.startswith(f"{race_number} "):
                metadata_text = metadata_text[len(str(race_number)) + 1:]

            context_blocks = [
                (block[1], clean_text(block[4]))
                for block in page_blocks
                if (
                    block[1] >= metadata_table.bbox[1] - 2
                    and block[3] <= table_bbox[1] + 2
                    and clean_text(block[4])
                )
            ]
            metadata = clean_text(
                " ".join(
                    [metadata_text]
                    + [value for _, value in sorted(context_blocks)]
                )
            )

            race_time = parse_pdf_race_time(metadata)
            distance, surface, race_type = extract_pdf_race_metadata(metadata)
            if not distance or not surface:
                raise ValueError(
                    f"{race_number}. koşunun resmî PDF mesafe/pist bilgisi doğrulanamadı"
                )

            if len(rows[0]) == 12:
                # Bazı resmiprogram PDF'lerinde her sütunun değerleri
                # doğrudan başlık hücresinde çok satırlı saklanır.
                horses = extract_resmiprogram_table_horses(rows, surface)
            else:
                horse_chunks = extract_resmiprogram_horse_chunks(
                    page_blocks,
                    table_bbox,
                )
                if len(horse_chunks) < 2:
                    raise ValueError(
                        f"{race_number}. koşuda resmî PDF at satırları bulunamadı"
                    )

                horses = []
                for number, name, horse_lines in horse_chunks:
                    mapped_values = map_resmiprogram_horse_chunk(
                        number,
                        name,
                        horse_lines,
                    )
                    if mapped_values is None:
                        raise ValueError(
                            f"{race_number}. koşuda {number} numaralı at satırı çözümlenemedi"
                        )

                    row_soup = BeautifulSoup("<tr></tr>", "html.parser")
                    row = row_soup.find("tr")
                    for value in mapped_values:
                        cell = row_soup.new_tag("td")
                        cell.string = clean_text(value)
                        row.append(cell)

                    horse = parse_horse_row(row, headers, surface)
                    if horse is None:
                        raise ValueError(
                            f"{race_number}. koşuda {number} numaralı at güvenle ayrıştırılamadı"
                        )
                    horses.append(horse)

            if len(horses) < 2:
                raise ValueError(
                    f"{race_number}. koşuda en az iki doğrulanmış at bulunamadı"
                )

            seen_numbers = set()
            duplicates = set()
            unique_horses = []
            for horse in horses:
                number = horse["number"]
                if number in seen_numbers:
                    duplicates.add(number)
                    continue
                seen_numbers.add(number)
                unique_horses.append(horse)

            sixfold_start = pdf_race_has_sixfold_start(metadata)

            warnings = []
            if duplicates:
                warnings.append(
                    "Tekrarlanan at numarası: "
                    + ", ".join(str(value) for value in sorted(duplicates))
                )
            if not race_time:
                warnings.append(f"{race_number}. koşu saati doğrulanamadı")

            races.append({
                "number": race_number,
                "time": race_time,
                "distance": distance,
                "surface": surface,
                "race_type": race_type,
                "expected_horses": None,
                "sixfold_start": sixfold_start,
                "horses": score_race(unique_horses),
                "source": source_url,
                "track": track_name,
                "data_warning": "; ".join(warnings),
            })

    races.sort(key=lambda race: race["number"])
    return _validate_pdf_race_sequence(races)


def pdf_marker_belongs_to_race_table(
    marker_bbox,
    table_bbox,
    previous_race_table_bottom=float("-inf"),
):
    """Associate a sixfold marker with the next race table in its section."""
    if (
        not isinstance(marker_bbox, (tuple, list))
        or len(marker_bbox) < 4
        or not isinstance(table_bbox, (tuple, list))
        or len(table_bbox) < 4
    ):
        return False

    marker_x0, marker_y0, marker_x1, marker_y1 = marker_bbox[:4]
    table_x0, table_y0, table_x1, _ = table_bbox[:4]
    try:
        coordinates = (
            marker_x0, marker_y0, marker_x1, marker_y1,
            table_x0, table_y0, table_x1,
        )
        if not all(math.isfinite(float(value)) for value in coordinates):
            return False
        previous_bottom = float(previous_race_table_bottom)
        if math.isnan(previous_bottom) or previous_bottom == float("inf"):
            return False
    except (TypeError, ValueError, OverflowError):
        return False

    horizontal_overlap = (
        min(float(table_x1), float(marker_x1))
        > max(float(table_x0), float(marker_x0))
    )
    marker_is_after_previous_race = (
        float(marker_y0) >= previous_bottom - 2
    )
    marker_belongs_to_current_table = (
        float(marker_y0) >= float(table_y0) - 2
        and float(marker_y0) <= float(table_bbox[3]) + 30
    )
    return (
        horizontal_overlap
        and marker_is_after_previous_race
        and marker_belongs_to_current_table
    )


def parse_pdf_races(pdf_bytes, track_name, source_url, expected_date):
    """
    Resmî TJK PDFOzet/resmiprogram PDF tablolarını PyMuPDF ile okur.
    Tarih/hipodrom doğrulanmadan ve at satırları eşleşmeden tahmin üretmez.
    """
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not bytes(pdf_bytes).startswith(b"%PDF-"):
        raise ValueError("Kaynak geçerli bir PDF ikili dosyası değil")

    expected_date = clean_text(expected_date)
    if not expected_date:
        raise ValueError("PDF doğrulaması için beklenen tarih zorunludur")

    try:
        document = fitz.open(stream=bytes(pdf_bytes), filetype="pdf")
    except Exception as exc:
        raise ValueError(f"PDF açılamadı: {type(exc).__name__}") from exc

    try:
        page_texts = [page.get_text() for page in document]
        document_text = clean_text(" ".join(page_texts))
        normalized_document = normalize(document_text).lower()
        if not pdf_program_date_matches(document_text, expected_date):
            raise ValueError("PDF tarihi istenen yarış günüyle eşleşmiyor")
        normalized_track = normalize(track_name).lower()
        if not normalized_track or normalized_track not in normalized_document:
            raise ValueError("PDF hipodrom adı istenen pistle eşleşmiyor")

        if "/resmiprogram/" in source_url:
            return parse_resmiprogram_document(
                document,
                track_name,
                source_url,
            )

        headers = [
            "No", "At İsmi", "Takı", "Yaş", "Kilo", "Jokey",
            "Sahip", "HP", "KGS", "s20", "Son Değer",
        ]
        races = []
        seen_race_numbers = set()

        for page in document:
            try:
                tables = page.find_tables().tables
            except Exception as exc:
                raise ValueError(f"PDF tablo yapısı okunamadı: {type(exc).__name__}") from exc

            page_blocks = [
                block for block in page.get_text("blocks") if len(block) >= 5
            ]
            sixfold_marker_blocks = []
            for block in page_blocks:
                block_text = normalize(block[4]).lower()
                if re.search(r"6\s*['’]?\s*li\s+ganyan\s+bu\s+kosudan\s+baslar", block_text):
                    sixfold_marker_blocks.append(block[:4])

            processed_race_table_bboxes = []
            for table in tables:
                rows = table.extract()
                if not rows or not rows[0]:
                    continue

                table_bbox = table.bbox
                race_header = clean_text(rows[0][0])
                race_match = re.search(
                    r"(\d{1,2})\s*\.\s*kosu\b",
                    normalize(race_header).lower(),
                )
                race_block = None

                # Yeni resmiprogram PDF'lerinde koşu başlığı tablo dışında
                # ayrı metin bloğudur. Tabloya en yakın önceki başlığı kullan.
                if not race_match and "/resmiprogram/" in source_url:
                    candidates = []
                    for block in page_blocks:
                        block_text = clean_text(block[4])
                        block_match = re.search(
                            r"(\d{1,2})\s*\.\s*kosu\b",
                            normalize(block_text).lower(),
                        )
                        if (
                            block_match
                            and block[3] <= table_bbox[1] + 2
                            and table_bbox[1] - block[3] <= 400
                        ):
                            candidates.append((block[3], block, block_match))
                    if candidates:
                        _, race_block, race_match = max(
                            candidates, key=lambda item: item[0]
                        )
                        race_header = clean_text(race_block[4])

                if not race_match:
                    continue

                race_number = int(race_match.group(1))
                nearby_race_blocks = []
                context_blocks = []
                for block in page_blocks:
                    block_text = clean_text(block[4])
                    block_match = re.search(
                        r"(\d{1,2})\s*\.\s*kosu\b",
                        normalize(block_text).lower(),
                    )
                    if (
                        block_match
                        and int(block_match.group(1)) == race_number
                        and block[3] <= table_bbox[1] + 2
                        and table_bbox[1] - block[3] <= 400
                    ):
                        nearby_race_blocks.append(block_text)
                    if (
                        "/resmiprogram/" in source_url
                        and race_block is not None
                        and block[1] >= race_block[1]
                        and block[3] <= table_bbox[1] + 2
                    ):
                        context_blocks.append((block[1], block_text))

                race_time = parse_pdf_race_time(
                    race_header,
                    nearby_race_blocks,
                )
                metadata = clean_text(rows[0][2] if len(rows[0]) > 2 else "")
                if "/resmiprogram/" in source_url and context_blocks:
                    metadata = clean_text(
                        " ".join(value for _, value in sorted(context_blocks))
                    )
                if not metadata:
                    metadata = race_header
                distance, surface, race_type = extract_pdf_race_metadata(metadata)

                if race_number in seen_race_numbers:
                    raise ValueError(f"PDF içinde yinelenen koşu tablosu: {race_number}")
                seen_race_numbers.add(race_number)

                horses = []
                for raw_row in rows[1:]:
                    if not raw_row or not any(clean_text(value) for value in raw_row):
                        continue
                    if "/resmiprogram/" in source_url:
                        mapped_values = map_resmiprogram_horse_row(raw_row)
                    else:
                        mapped_values = map_pdfozet_horse_row(raw_row)
                    if mapped_values is None:
                        raise ValueError(
                            f"{race_number}. koşuda beklenmeyen PDF sütun sayısı: {len(raw_row)}"
                        )
                    row_soup = BeautifulSoup("<tr></tr>", "html.parser")
                    row = row_soup.find("tr")
                    for value in mapped_values:
                        cell = row_soup.new_tag("td")
                        cell.string = clean_text(value)
                        row.append(cell)

                    horse = parse_horse_row(row, headers, surface)
                    if horse is None:
                        raise ValueError(
                            f"{race_number}. koşuda PDF at satırı güvenle ayrıştırılamadı"
                        )
                    horses.append(horse)

                if len(horses) < 2:
                    raise ValueError(f"{race_number}. koşuda yeterli at satırı bulunamadı")

                seen_horses = set()
                duplicates = set()
                unique_horses = []
                for horse in horses:
                    number = horse["number"]
                    if number in seen_horses:
                        duplicates.add(number)
                        continue
                    seen_horses.add(number)
                    unique_horses.append(horse)
                horses = unique_horses

                table_bbox = table.bbox
                previous_race_table_bottoms = [
                    previous_bbox[3]
                    for previous_bbox in processed_race_table_bboxes
                    if (
                        previous_bbox[1] < table_bbox[1]
                        and min(previous_bbox[2], table_bbox[2])
                        > max(previous_bbox[0], table_bbox[0])
                    )
                ]
                previous_race_table_bottom = max(
                    previous_race_table_bottoms,
                    default=float("-inf"),
                )
                sixfold_start = any(
                    pdf_marker_belongs_to_race_table(
                        marker_bbox,
                        table_bbox,
                        previous_race_table_bottom,
                    )
                    for marker_bbox in sixfold_marker_blocks
                )

                info = {
                    "number": race_number,
                    "time": race_time,
                    "distance": distance,
                    "surface": surface,
                    "race_type": race_type,
                    "expected_horses": None,
                    "sixfold_start": sixfold_start,
                    "horses": score_race(horses),
                    "source": source_url,
                    "track": track_name,
                    "data_warning": "; ".join(
                        warning for warning in (
                            (
                                "Tekrarlanan at numarası: "
                                + ", ".join(str(value) for value in sorted(duplicates))
                            ) if duplicates else "",
                            (
                                f"{race_number}. koşu saati doğrulanamadı"
                                if not race_time else ""
                            ),
                        ) if warning
                    ),
                }
                races.append(info)
                processed_race_table_bboxes.append(table_bbox)

        races.sort(key=lambda race: race["number"])
        return _validate_pdf_race_sequence(races)
    finally:
        document.close()


# ============================================================
# ALTILI BASLANGICLARINI BUL
# ============================================================

def find_sixfold_starts(html, races):
    marked_races = []
    available_numbers = {
        race.get("number")
        for race in races
        if isinstance(race, dict)
        and _is_plain_int(race.get("number"))
        and race.get("number") > 0
    }

    for race in races:
        if not isinstance(race, dict):
            continue
        start = race.get("number")
        if not _is_plain_int(start) or start < 1:
            continue

        # Altılı icin altı kosunun tamamı gerçekten okunmuş olmalı.
        required_numbers = set(range(start, start + 6))
        if not required_numbers.issubset(available_numbers):
            continue

        if race.get("sixfold_start"):
            marked_races.append(start)

    return sorted(set(marked_races))


# ============================================================
# ALTILI KUPON HESAPLAMA
# ============================================================

def build_coupon(races, start_number):
    # Disaridan gelen kupon girdisini de dogrula; bool, tekrarlanan
    # kosu numarasi veya belirsiz at numarasi kupona giremez.
    if (
        not _is_plain_int(start_number)
        or start_number < 1
        or not isinstance(races, (list, tuple))
    ):
        return None

    races_by_number = {}
    for race in races:
        if not isinstance(race, dict):
            return None
        race_number = race.get("number")
        if not _is_plain_int(race_number) or race_number < 1:
            return None
        if race_number in races_by_number:
            return None
        races_by_number[race_number] = race

    required_numbers = range(start_number, start_number + 6)
    selected_races = [
        races_by_number.get(number)
        for number in required_numbers
    ]

    # Eksik kosuyu sonraki kosuyla kaydirarak doldurmak yasak:
    # boylece kupon ayaklari gercek kosu numaralariyla eslesir.
    if any(race is None for race in selected_races):
        return None

    if any(
        race.get("data_warning")
        for race in selected_races
    ):
        return None

    usable_horses = []

    for race in selected_races:
        horses = race.get("horses")
        if not isinstance(horses, list) or not horses:
            return None

        seen_horse_numbers = set()
        for horse in horses:
            if not isinstance(horse, dict):
                return None
            horse_number = horse.get("number")
            if not _is_plain_int(horse_number) or horse_number < 1:
                return None
            if horse_number in seen_horse_numbers:
                return None
            seen_horse_numbers.add(horse_number)

        valid_horses = [
            horse for horse in horses
            if (
                has_valid_score(horse)
                and has_complete_data(horse)
            )
        ]
        valid_horses.sort(key=lambda horse: horse["score"], reverse=True)

        if len(valid_horses) < 1:
            return None

        leader_score = valid_horses[0]["score"]

        # Liderden cok gerideki atlari sirf butce dolsun diye ekleme.
        eligible = [
            horse for horse in valid_horses
            if (
                leader_score - horse["score"] <= 14.0
                and has_complete_data(horse)
            )
        ]

        if not eligible:
            return None

        usable_horses.append(eligible)

    picks = [
        [horses[0]]
        for horses in usable_horses
    ]

    # Yalnizca liderden en fazla 14 puan gerideki ve veri guveni
    # yeterli atlar arasinda, en az puan kaybiyla genislet.
    while True:
        combinations = 1

        for leg in picks:
            combinations *= len(leg)

        if combinations >= MAX_COMBINATIONS:
            break

        best_choice = None
        best_gap = None

        for index, horses in enumerate(usable_horses):
            if len(picks[index]) >= min(5, len(horses)):
                continue

            candidate_index = len(picks[index])
            candidate = horses[candidate_index]
            previous = picks[index][-1]

            gap = previous["score"] - candidate["score"]

            trial_counts = [
                len(leg)
                for leg in picks
            ]

            trial_counts[index] += 1

            trial_combinations = 1

            for count in trial_counts:
                trial_combinations *= count

            if trial_combinations > MAX_COMBINATIONS:
                continue

            if best_gap is None or gap < best_gap:
                best_gap = gap
                best_choice = (index, candidate)

        if best_choice is None:
            break

        index, candidate = best_choice
        picks[index].append(candidate)

    combinations = 1

    for leg in picks:
        combinations *= len(leg)

    cost = combinations * UNIT_PRICE

    if cost > BUDGET_PER_COUPON:
        return None

    return {
        "start_number": start_number,
        "races": selected_races,
        "picks": picks,
        "combinations": combinations,
        "cost": round(cost, 2),
        "remaining": round(BUDGET_PER_COUPON - cost, 2),
        "budget": BUDGET_PER_COUPON,
    }


def build_all_coupons(races, sixfold_starts):
    coupons = []

    for index, start_number in enumerate(
        sixfold_starts,
        start=1
    ):
        coupon = build_coupon(
            races,
            start_number
        )

        if coupon:
            coupon["coupon_number"] = index
            coupons.append(coupon)

    return coupons


# ============================================================
# EN GUCLU SIRALI IKILI
# ============================================================

def select_archived_ordered_pair(races):
    """Raporla aynı ölçüte göre tüm hipodromdaki en güçlü ikiliyi arşivle."""
    return strongest_ordered_pair(races)


def strongest_ordered_pair(races):
    candidates = []

    for race in races:
        # Veri butunlugu uyarisi olan kosudan sirali ikili de uretme.
        if race.get("data_warning"):
            continue

        valid = [
            horse for horse in race["horses"]
            if (
                has_rankable_data(horse)
            )
        ]

        if len(valid) < 3:
            continue

        valid.sort(
            key=lambda horse: horse["score"],
            reverse=True
        )

        first = valid[0]
        second = valid[1]
        alternative = valid[2]

        gap = first["score"] - second["score"]

        # Ilk iki at arasindaki fark buyudukce sirali ikili
        # tahmininin guveni azalir.
        closeness = max(0.0, 100.0 - gap * 2.0)

        average_score = (
            first["score"] * 0.45
            + second["score"] * 0.35
            + alternative["score"] * 0.20
        )

        reliability = (
            first["reliability"] * 0.45
            + second["reliability"] * 0.35
            + alternative["reliability"] * 0.20
        )

        confidence = (
            average_score * 0.65
            + closeness * 0.20
            + reliability * 0.15
        )

        # Sirali ikili icin cok buyuk lider farkini veya zayif
        # veri guvenini tasiyan kosulari aday yapma.
        if gap > 18.0 or reliability < 65.0:
            continue

        candidates.append({
            "race": race,
            "first": first,
            "second": second,
            "alternative": alternative,
            "confidence": confidence,
            "gap": gap,
        })

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: item["confidence"],
        reverse=True
    )

    return candidates[0]


# ============================================================
# RAPOR OLUSTURMA
# ============================================================

def race_is_upcoming(race, now):
    """Yalnizca saati henuz gelmemis kosulari guncel secim kabul et."""
    if not isinstance(race, dict) or not isinstance(now, datetime):
        return False
    if now.tzinfo is None or now.utcoffset() is None:
        return False
    race_time = str(race.get("time") or "").strip()
    if not re.fullmatch(r"\d{1,2}:\d{2}", race_time):
        return False
    try:
        scheduled_time = datetime.strptime(race_time, "%H:%M").time()
    except ValueError:
        return False
    scheduled_start = datetime.combine(
        now.date(),
        scheduled_time,
        tzinfo=now.tzinfo,
    )
    return scheduled_start > now


def filter_upcoming_sixfold_starts(races, sixfold_starts, now):
    """Yalnizca henuz baslamamis kosularin Altılı başlangıçlarini döndür."""
    race_by_number = {
        race.get("number"): race
        for race in races
        if isinstance(race, dict)
    }
    return [
        start for start in sixfold_starts
        if race_is_upcoming(race_by_number.get(start), now)
    ]


def format_report(
    track_name,
    races,
    sixfold_starts,
    coupons,
    pair,
    source_kind=None,
    now=None,
):
    lines = []
    # Eski test/harici cagri davranisi korunur; canli akis now gonderir.
    display_coupons = [
        coupon for coupon in coupons
        if now is None or all(
            race_is_upcoming(race, now)
            for race in coupon.get("races", [])
        )
    ]
    display_pair = (
        pair
        if pair and (
            now is None or race_is_upcoming(pair.get("race"), now)
        )
        else None
    )

    lines.append(
        f"🏇 TJK AT YARIŞI ANALİZİ v{VERSION}"
    )

    lines.append(
        f"Hipodrom: {track_name}"
    )

    lines.append(
        f"Okunan koşu: {len(races)}"
    )

    if sixfold_starts:
        start_text = ", ".join(
            f"{number}. koşu"
            for number in sixfold_starts
        )

        lines.append(
            f"Altılı başlangıçları: {start_text}"
        )
    else:
        lines.append(
            "Altılı başlangıcı: Doğrulanamadı"
        )

    lines.append("")

    for race in races:
        heading = f"🏁 {race['number']}. KOŞU"

        if race["time"]:
            heading += f" | {race['time']}"

        lines.append(heading)

        details = []

        if race["distance"]:
            details.append(race["distance"])

        if race["surface"]:
            details.append(race["surface"])

        if details:
            lines.append(" | ".join(details))
        else:
            lines.append("Mesafe/pist bilgisi okunamadı.")

        if race.get("data_warning"):
            lines.append(
                "⚠️ " + race["data_warning"]
            )

        if now is not None and not race_is_upcoming(race, now):
            lines.append(
                "⏱️ Koşu saati geçti; tahmin ve kupon önerisi gösterilmiyor."
            )
            lines.append("")
            continue

        valid = [
            horse
            for horse in race["horses"]
            if (
                has_rankable_data(horse)
            )
        ]
        valid.sort(key=lambda horse: horse["score"], reverse=True)

        total_horses = len(race["horses"])
        excluded_count = total_horses - len(valid)
        missing_hp_count = sum(
            1 for horse in race["horses"]
            if not (
                isinstance(horse.get("hp"), (int, float))
                and not isinstance(horse.get("hp"), bool)
                and _is_finite_number(horse.get("hp"))
                and 0 < horse.get("hp") <= 140
            )
        )
        insufficient_form_count = sum(
            1 for horse in race["horses"]
            if not (
                isinstance(horse.get("form"), (list, tuple))
                and len(horse.get("form")) >= 2
                and all(
                    _is_plain_int(result) and 0 <= result <= 9
                    for result in horse.get("form")
                )
            )
        )
        lines.append(
            f"Veri kapsamı: {len(valid)}/{total_horses} at ana sıralamaya uygun; "
            f"{excluded_count} at dışarıda "
            f"(HP eksik/geçersiz: {missing_hp_count}, "
            f"form yetersiz: {insufficient_form_count}; "
            "neden sayımları aynı at için çakışabilir)."
        )

        if not valid:
            lines.append(
                "Ana sıralama için yeterli form + HP verisi bulunamadı."
            )
        else:
            for index, horse in enumerate(valid[:5], start=1):
                hp_text = str(int(horse["hp"]))
                form_text = "".join(map(str, horse["form"]))

                lines.append(
                    f"{index}) {horse['number']} - "
                    f"{horse['name']} "
                    f"| Puan: {horse['score']:.1f} "
                    f"| HP: {hp_text} "
                    f"| Form: {form_text} "
                    f"| Veri yeterliliği: %{horse['data_confidence']:.0f} "
                    f"| FORM+HP UYGUN"
                )

        excluded = [
            horse for horse in race["horses"]
            if not has_rankable_data(horse)
        ]
        if excluded:
            lines.append("⚠️ EKSİK VERİ - SIRALAMA VE KUPON DIŞI:")
            for horse in excluded[:5]:
                hp_text = (
                    str(int(horse["hp"]))
                    if isinstance(horse.get("hp"), (int, float))
                    else "Veri yok"
                )
                form_text = (
                    "".join(map(str, horse.get("form") or []))
                    or "Veri yok"
                )
                lines.append(
                    f"- {horse['number']} - {horse['name']} "
                    f"| HP: {hp_text} | Form: {form_text} "
                    f"| Ana seçim dışı"
                )

        lines.append("")

    if display_coupons:
        for coupon in display_coupons:
            coupon_number = coupon["coupon_number"]

            lines.append(
                f"🎟️ {coupon_number}. ALTILI GANYAN"
            )

            lines.append(
                f"Başlangıç: {coupon['start_number']}. koşu"
            )

            lines.append(
                "Gerçek bahis değildir. "
                "Bu kuponun bağımsız bütçesi 100 TL'dir."
            )

            for index, (race, picks) in enumerate(
                zip(
                    coupon["races"],
                    coupon["picks"]
                ),
                start=1
            ):
                # Kupon farkini yalnizca yeterli verili atlar arasinda hesapla.
                race_leader = max(
                    (
                        horse["score"]
                        for horse in race["horses"]
                        if (
                            has_rankable_data(horse)
                        )
                    ),
                    default=None
                )
                names = ", ".join(
                    (
                        f"{horse['number']}-{horse['name']} "
                        f"(puan {horse['score']:.1f}, "
                        f"liderden "
                        f"{max(0.0, race_leader - horse['score']):.1f} geride)"
                    )
                    if race_leader is not None and horse.get("score") is not None
                    else f"{horse['number']}-{horse['name']} (puan yok)"
                    for horse in picks
                )

                lines.append(
                    f"{index}. Ayak "
                    f"({race['number']}. koşu): {names}"
                )

            lines.append(
                f"Kombinasyon: {coupon['combinations']}"
            )

            lines.append(
                f"Birim fiyat: {UNIT_PRICE:.2f} TL"
            )

            lines.append(
                f"Bu Altılının bütçesi: "
                f"{coupon['budget']:.2f} TL"
            )

            lines.append(
                f"Örnek tutar: {coupon['cost']:.2f} TL"
            )

            lines.append(
                f"Kullanılmayan bütçe: "
                f"{coupon['remaining']:.2f} TL"
            )

            lines.append("")

    else:
        lines.append(
            "🎟️ ALTILI: Güvenilir veriyle kupon oluşturulamadı."
        )

        if now is not None and coupons:
            lines.append(
                "Saati geçmiş koşu içeren kuponlar güncel öneri olarak gösterilmedi."
            )
        elif not sixfold_starts:
            lines.append(
                "Altılı başlangıç işareti doğrulanamadı."
            )
        else:
            lines.append(
                "Altı koşunun tamamı doğrulanamadı veya "
                "veri uyuşmazlığı bulundu."
            )

        lines.append("")

    if display_pair:
        pair = display_pair
        lines.append("🥇 EN GÜÇLÜ SIRALI İKİLİ")

        lines.append(
            f"Koşu: {pair['race']['number']}. koşu"
        )

        lines.append(
            f"1. At: {pair['first']['number']} "
            f"{pair['first']['name']} "
            f"(puan {pair['first']['score']:.1f})"
        )

        lines.append(
            f"2. At: {pair['second']['number']} "
            f"{pair['second']['name']} "
            f"(puan {pair['second']['score']:.1f}; "
            f"ilk atla fark {pair['gap']:.1f})"
        )

        lines.append(
            f"Alternatif: "
            f"{pair['alternative']['number']} "
            f"{pair['alternative']['name']} "
            f"(puan {pair['alternative']['score']:.1f})"
        )

        lines.append("")

    lines.append(
        "📌 Puanlar kazanma olasılığı değildir."
    )

    lines.append(
        "📌 Veri yeterliliği puanı; form geçmişi, HP ve kilo bileşenlerinin kullanılabilir kapsamını gösterir, kazanma olasılığı değildir."
    )
    lines.append(
        "📌 Ana sıralama, Altılı ve Sıralı İkili için en az 2 form sonucu ve geçerli HP verisi zorunludur."
    )
    lines.append(
        "📌 Bu şartı karşılamayan atlar eksik veri nedeniyle ana kupon seçimlerine alınmaz."
    )
    lines.append(
        "📌 Puanlama: form %55, HP %35, kilo %10. Geçerli kilo verisi yoksa kalan ağırlıklar yeniden dağıtılır."
    )
    lines.append(
        "📌 Jokey, mesafe ve pist uyumu şu an puana dahil değildir."
    )

    lines.append(
        "📌 Gerçek bahis oynanmaz; sonuç garantisi yoktur."
    )

    lines.append(
        "📌 Tek veri kaynağı bulunan atların puanı, tam verili atlarla karşılaştırmada notr 50’ye yaklaştırılır."
    )

    lines.append(
        "📌 Her Altılı için ayrı 100 TL örnek bütçe uygulanır."
    )

    if source_kind == "PDF":
        source_text = "📌 Kaynak: TJK resmi günlük yarış programı PDF'i."
    elif source_kind == "HTML":
        source_text = "📌 Kaynak: tjkbulten.com; TJK ile resmi bağlantısı olmayan bağımsız bir bülten sitesidir."
    else:
        source_text = "📌 Kaynak türü rapor kaydında doğrulanamadı."
    lines.append(source_text)

    return "\n".join(lines)


# ============================================================
# TELEGRAM GONDERIMI
# ============================================================

def telegram_send(message):
    token = os.getenv(
        "TELEGRAM_BOT_TOKEN",
        ""
    ).strip()

    chat_id = os.getenv(
        "TELEGRAM_CHAT_ID",
        ""
    ).strip()

    if not token or not chat_id:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN veya TELEGRAM_CHAT_ID eksik."
        )

    url = (
        f"https://api.telegram.org/bot{token}/sendMessage"
    )

    chunks = []

    while len(message) > 3900:
        split_at = message.rfind("\n", 0, 3900)

        if split_at < 1000:
            split_at = 3900

        chunks.append(message[:split_at])
        message = message[split_at:].lstrip()

    chunks.append(message)

    for chunk_index, chunk in enumerate(chunks, 1):
        last_error = None

        for attempt in range(3):
            try:
                response = session.post(
                    url,
                    data={
                        "chat_id": chat_id,
                        "text": chunk,
                        "disable_web_page_preview": True,
                    },
                    timeout=30,
                )

                response.raise_for_status()
                data = response.json()

                if not isinstance(data, dict) or data.get("ok") is not True:
                    raise RuntimeError(
                        "Telegram mesaj hatası: " + str(data)
                    )

                message_id, sent_at = telegram_message_metadata(data)
                archive_sent_message_safely(
                    "reports/tjk/telegram_messages.jsonl",
                    "TJK Ana Analiz",
                    chunk,
                    message_id,
                    sent_at,
                    chunk_index,
                    len(chunks),
                )

                last_error = None
                break

            except (
                requests.RequestException,
                ValueError,
                RuntimeError
            ) as exc:
                last_error = exc

                if attempt < 2:
                    time.sleep(2 ** attempt)

        if last_error is not None:
            raise RuntimeError(
                f"Telegram gönderimi başarısız: {last_error}"
            )


# ============================================================
# TARIH
# ============================================================

def make_date_slug(date_obj):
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

    return (
        f"{date_obj.day}-"
        f"{months[date_obj.month]}-"
        f"{date_obj.year}"
    )


def process_pending_archived_results(
    now,
    root="reports/tjk/predictions",
    lookback_days=7,
    max_checks=25,
    retention_days=7,
    return_stats=False,
):
    """
    Starti gecmis tahminlerin sonucunu sinirli siklikta arar.
    Sonuc bulunamazsa kaydi pending tutar; retention_days sonrasi
    sonucu bulunamayan kaydi expired olarak isaretler. Expired kayit
    basarisiz tahmin sayilmaz ve performans hesabina girmez.
    """
    stats = {"checked": 0, "archived": 0, "pending": 0, "expired": 0}
    if not os.path.isdir(root):
        return stats if return_stats else 0

    def save_snapshot(path, snapshot):
        temporary_path = path + ".tmp"
        try:
            with open(temporary_path, "w", encoding="utf-8") as file:
                json.dump(snapshot, file, ensure_ascii=False, indent=2)
            os.replace(temporary_path, path)
        finally:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)

    # bool, float ve sayisal metinleri sessizce int'e cevirmek
    # yanlis saklama/polling politikasi uygulanmasina yol acabilir.
    if any(
        not _is_plain_int(value)
        for value in (lookback_days, max_checks, retention_days)
    ):
        raise ValueError("Sonuc kontrol sinirlari pozitif/tam sayi olmali")
    if lookback_days < 0 or max_checks < 0 or retention_days < 0:
        raise ValueError("Sonuc kontrol sinirlari negatif olamaz")
    retention_days = max(lookback_days, retention_days)

    first_scan_date = now.date() - timedelta(days=lookback_days)
    oldest_retained_date = now.date() - timedelta(days=retention_days)
    pending = []

    for date_name in sorted(os.listdir(root)):
        date_dir = os.path.join(root, date_name)
        if not os.path.isdir(date_dir) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_name):
            continue
        try:
            prediction_date = datetime.strptime(date_name, "%Y-%m-%d").date()
        except ValueError:
            continue
        if prediction_date > now.date():
            continue

        for track_slug in TRACKS.values():
            track_dir = os.path.join(date_dir, track_slug)
            if not os.path.isdir(track_dir):
                continue
            for filename in sorted(os.listdir(track_dir)):
                if not re.fullmatch(r"\d{2}\.json", filename):
                    continue
                path = os.path.join(track_dir, filename)
                try:
                    with open(path, "r", encoding="utf-8") as file:
                        snapshot = json.load(file)
                except (OSError, ValueError):
                    continue
                if not isinstance(snapshot, dict) or isinstance(snapshot.get("published_result"), dict):
                    continue

                # Arşiv klasörü, dosya adı ve snapshot kimliği aynı yarışı
                # göstermeli. Kimliği çelişen kayıtlar sonuç sorgusuna alınmaz;
                # aksi halde yanlış yarışın sonucu başka bir tahmine bağlanabilir.
                filename_race = int(os.path.splitext(filename)[0])
                snapshot_race_present = "race_number" in snapshot
                snapshot_race = snapshot.get("race_number")
                if (
                    (
                        snapshot_race_present
                        and (
                            not _is_plain_int(snapshot_race)
                            or snapshot_race < 1
                        )
                    )
                    or ("track" in snapshot and snapshot.get("track") != track_slug)
                    or ("date" in snapshot and snapshot.get("date") != date_name)
                ):
                    continue

                if snapshot.get("result_status") == "expired":
                    continue

                scheduled_raw = snapshot.get("scheduled_start")
                try:
                    scheduled = datetime.fromisoformat(str(scheduled_raw))
                    if scheduled.tzinfo is None:
                        scheduled = scheduled.replace(tzinfo=now.tzinfo)
                    scheduled = scheduled.astimezone(now.tzinfo)
                except (TypeError, ValueError):
                    continue
                if scheduled > now:
                    continue

                if prediction_date < oldest_retained_date:
                    snapshot["result_status"] = "expired"
                    snapshot["result_expired_at"] = now.isoformat()
                    snapshot["result_expiry_reason"] = "Sonuc saklama suresi icinde dogrulanamadi"
                    save_snapshot(path, snapshot)
                    stats["expired"] += 1
                    continue

                if prediction_date < first_scan_date:
                    stats["pending"] += 1
                    continue

                last_checked_raw = snapshot.get("result_last_checked_at")
                if last_checked_raw:
                    try:
                        last_checked = datetime.fromisoformat(str(last_checked_raw))
                        if last_checked.tzinfo is None:
                            last_checked = last_checked.replace(tzinfo=now.tzinfo)
                        if now - last_checked.astimezone(now.tzinfo) < timedelta(minutes=30):
                            stats["pending"] += 1
                            continue
                    except (TypeError, ValueError):
                        pass

                # Legacy snapshots may predate the explicit race_number
                # field. The validated two-digit filename is then the canonical
                # fallback, keeping old records processable without guessing.
                race_number = (
                    snapshot_race
                    if snapshot_race is not None
                    else filename_race
                )
                if not _is_plain_int(race_number) or race_number < 1:
                    continue
                pending.append((scheduled, prediction_date, track_slug, race_number, path))

    pending.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    for scheduled, prediction_date, track_slug, race_number, path in pending[:max_checks]:
        stats["checked"] += 1
        try:
            result_rows = fetch_race_results(
                track_slug,
                make_date_slug(prediction_date),
                race_number,
            )
            was_archived = False
            if result_rows:
                was_archived = archive_race_result(
                    track_slug,
                    make_date_slug(prediction_date),
                    race_number,
                    result_rows,
                    now,
                    root=root,
                    prediction_date=prediction_date,
                )
            if was_archived:
                stats["archived"] += 1
            else:
                with open(path, "r", encoding="utf-8") as file:
                    checked_snapshot = json.load(file)
                if isinstance(checked_snapshot, dict) and not isinstance(checked_snapshot.get("published_result"), dict):
                    attempts = checked_snapshot.get("result_check_attempts", 0)
                    if not _is_plain_int(attempts) or attempts < 0:
                        attempts = 0
                    checked_snapshot["result_last_checked_at"] = now.isoformat()
                    checked_snapshot["result_check_attempts"] = attempts + 1
                    checked_snapshot["result_status"] = "pending"
                    # Istek basarili oldu fakat henuz sonuc tablosu yok:
                    # onceki hata artik guncel degil.
                    checked_snapshot.pop("result_last_error", None)
                    save_snapshot(path, checked_snapshot)
            time.sleep(0.2)
        except Exception as exc:
            try:
                with open(path, "r", encoding="utf-8") as file:
                    checked_snapshot = json.load(file)
                if isinstance(checked_snapshot, dict) and not isinstance(checked_snapshot.get("published_result"), dict):
                    attempts = checked_snapshot.get("result_check_attempts", 0)
                    if not _is_plain_int(attempts) or attempts < 0:
                        attempts = 0
                    checked_snapshot["result_last_checked_at"] = now.isoformat()
                    checked_snapshot["result_check_attempts"] = attempts + 1
                    checked_snapshot["result_status"] = "pending"
                    checked_snapshot["result_last_error"] = str(exc)[:240]
                    save_snapshot(path, checked_snapshot)
            except (OSError, ValueError, TypeError):
                pass
            print(
                f"{track_slug} {race_number}. kosu arsiv sonucu kontrol hatasi: {exc}",
                flush=True,
            )

    # Pending sayisi, kontrol limiti nedeniyle bu calistirmada
    # siraya alinip islenemeyen kayitlari da kapsar.
    stats["pending"] += max(0, len(pending) - stats["archived"])

    print(
        f"Gecmis arsiv sonucu: {stats['checked']} kontrol, "
        f"{stats['archived']} yeni eslesme, {stats['pending']} bekleyen, "
        f"{stats['expired']} suresi dolan.",
        flush=True,
    )
    return stats if return_stats else stats["archived"]


# ============================================================
# ANA ISLEM
# ============================================================

def main():
    now = datetime.now(
        ZoneInfo("Europe/Istanbul")
    )

    date_slug = make_date_slug(now)

    report_parts = [
        f"🏇 TJK ANALİZ BOTU v{VERSION}",
        f"Tarih: {now.strftime('%d.%m.%Y %H:%M')}",
        "",
    ]

    all_races = []
    status = {}
    state_details = {}
    track_coupons_by_name = {}

    for track_name, track_slug in TRACKS.items():
        try:
            if track_is_in_official_season(track_name, now.date()) is False:
                message = (
                    "Resmî 2027 yıllık yarış takvimine göre hipodrom sezonu dışında; "
                    "program sorgusu atlandı."
                )
                status[track_name] = message
                state_details[track_name] = {
                    "race_count": 0,
                    "horse_count": 0,
                    "source_kind": "NOT_SCHEDULED",
                    "source_url": OFFICIAL_CALENDAR_SOURCE_URL,
                    "sixfold_starts": [],
                    "coupon_count": 0,
                    "coupons": [],
                    "strongest_ordered_pair": None,
                }
                print(f"{track_name}: {message}", flush=True)
                continue

            print(
                f"{track_name}: program sayfası okunuyor..."
            )

            races, html, page_url, source_kind = get_track_program(
                track_name,
                track_slug,
                date_slug,
            )
            print(
                f"{track_name}: {source_kind} kaynağı kullanılıyor.",
                flush=True,
            )

            if not races:
                status[track_name] = "Kaynaklara erişildi ancak doğrulanabilir koşu bulunamadı."
                state_details[track_name] = {
                    "race_count": 0,
                    "horse_count": 0,
                    "source_kind": source_kind,
                    "source_url": page_url,
                    "sixfold_starts": [],
                    "coupon_count": 0,
                    "coupons": [],
                    "strongest_ordered_pair": None,
                }
                time.sleep(1)
                continue

            valid_races = []

            for race in races:
                numbers = [
                    horse["number"]
                    for horse in race["horses"]
                ]

                if len(numbers) != len(set(numbers)):
                    race["data_warning"] = (
                        "Tekrarlanan at numarası"
                    )

                if len(race["horses"]) < 2:
                    continue

                valid_races.append(race)

            if not valid_races:
                status[track_name] = "Kaynak okundu ancak geçerli koşu verisi doğrulanamadı."
                state_details[track_name] = {
                    "race_count": 0,
                    "horse_count": 0,
                    "source_kind": source_kind,
                    "source_url": page_url,
                    "sixfold_starts": [],
                    "coupon_count": 0,
                    "coupons": [],
                    "strongest_ordered_pair": None,
                }

                time.sleep(1)
                continue

            sixfold_starts = find_sixfold_starts(
                html,
                valid_races
            )
            upcoming_sixfold_starts = filter_upcoming_sixfold_starts(
                valid_races,
                sixfold_starts,
                now,
            )

            upcoming_races = [
                race for race in valid_races
                if race_is_upcoming(race, now)
            ]
            coupons = [
                coupon for coupon in build_all_coupons(
                    valid_races,
                    upcoming_sixfold_starts
                )
                if all(
                    race_is_upcoming(race, now)
                    for race in coupon.get("races", [])
                )
            ]

            pair = strongest_ordered_pair(
                upcoming_races
            )

            report = format_report(
                track_name,
                valid_races,
                upcoming_sixfold_starts,
                coupons,
                pair,
                source_kind=source_kind,
                now=now,
            )

            report_parts.append(report)
            report_parts.append("")

            all_races.extend(valid_races)

            horse_count = sum(
                len(race["horses"])
                for race in valid_races
            )

            status[track_name] = (
                f"{len(valid_races)} koşu, "
                f"{horse_count} at okundu. "
                f"{len(upcoming_sixfold_starts)} güncel Altılı başlangıcı, "
                f"{len(coupons)} kupon oluşturuldu."
            )

            track_coupons_by_name[track_name] = coupons
            state_details[track_name] = {
                "race_count": len(valid_races),
                "horse_count": horse_count,
                "source_kind": source_kind,
                "source_url": page_url,
                "sixfold_starts": upcoming_sixfold_starts,
                "coupon_count": len(coupons),
                "coupons": [
                    {
                        "coupon_number": coupon["coupon_number"],
                        "start_number": coupon["start_number"],
                        "combinations": coupon["combinations"],
                        "cost": coupon["cost"],
                        "remaining": coupon["remaining"],
                        "budget": coupon["budget"],
                        "legs": [
                            {
                                "race_number": race["number"],
                                "horses": [
                                    {
                                        "number": horse["number"],
                                        "name": horse["name"],
                                        "score": horse["score"],
                                    }
                                    for horse in picks
                                ],
                            }
                            for race, picks in zip(coupon["races"], coupon["picks"])
                        ],
                    }
                    for coupon in coupons
                ],
                "strongest_ordered_pair": (
                    {
                        "race_number": pair["race"]["number"],
                        "time": pair["race"].get("time", ""),
                        "first": {
                            "number": pair["first"]["number"],
                            "name": pair["first"]["name"],
                            "score": pair["first"]["score"],
                        },
                        "second": {
                            "number": pair["second"]["number"],
                            "name": pair["second"]["name"],
                            "score": pair["second"]["score"],
                        },
                        "alternative": {
                            "number": pair["alternative"]["number"],
                            "name": pair["alternative"]["name"],
                            "score": pair["alternative"]["score"],
                        },
                        "gap": round(pair["gap"], 2),
                    }
                    if pair else None
                ),
            }

            print(
                f"{track_name}: "
                f"{len(valid_races)} koşu, "
                f"{horse_count} at, "
                f"{len(sixfold_starts)} Altılı başlangıcı, "
                f"{len(coupons)} kupon."
            )

            time.sleep(1)

        except OfficialProgramNotFoundError as exc:
            message = (
                "Bu tarih/hipodrom icin resmi program PDF'i bulunamadi (404); "
                "sonraki taramada tekrar denenecek."
            )
            status[track_name] = message
            state_details[track_name] = {
                "race_count": 0,
                "horse_count": 0,
                "source_kind": "NOT_PUBLISHED",
                "source_url": "",
                "sixfold_starts": [],
                "coupon_count": 0,
                "coupons": [],
                "strongest_ordered_pair": None,
                "source_error_type": type(exc).__name__,
                "source_error_message": str(exc)[:1000],
            }
            print(f"{track_name}: {message}")
            time.sleep(1)
        except Exception as exc:
            error_message = str(exc).strip()
            status[track_name] = (
                "Okuma hatası: " + error_message[:360]
            )
            # Başarısız hipodromları da durum dosyasına yaz:
            # yardımcı botlar kaynağın doğrulanamadığını ve HTML/PDF
            # hatasının ne olduğunu açıkça bildirebilsin.
            state_details[track_name] = {
                "source_kind": "UNAVAILABLE",
                "source_url": "",
                "source_error_type": type(exc).__name__,
                "source_error_message": error_message[:1000],
            }

            print(
                f"{track_name} HATA: {exc}"
            )
            time.sleep(1)

    prediction_archive_count = 0
    for track_name, track_slug in TRACKS.items():
        detail = state_details.get(track_name)
        if not detail:
            continue
        track_races = [
            race for race in all_races
            if race.get("track") == track_name
        ]
        # Kupon ve sirali ikili secimleri, ayni raporda olusturulan
        # kosu verileriyle birebir eslestirilir.
        # Raporla arşiv aynı sıralı ikiliyi kullanmalı.
        # Tek tek koşularda ilk uygun adayı almak, rapordaki en güçlü
        # ikiliden farklı bir tahmini geçmiş performansa yazabiliyordu.
        track_pair = select_archived_ordered_pair([
            race for race in track_races
            if race_is_upcoming(race, now)
        ])
        track_coupons = track_coupons_by_name.get(track_name, [])
        prediction_archive_count += archive_pre_race_predictions(
            track_slug,
            track_races,
            track_coupons,
            track_pair,
            now,
        )

    result_archive_stats = process_pending_archived_results(
        now,
        lookback_days=7,
        retention_days=7,
        return_stats=True,
    )
    result_archive_count = result_archive_stats["archived"]

    coupon_evaluation_count = 0
    complete_coupon_count = 0
    for day_offset in range(3):
        coupon_date = now.date() - timedelta(days=day_offset)
        for track_slug in TRACKS.values():
            summaries = aggregate_sixfold_coupon_results(
                track_slug,
                now,
                prediction_date=coupon_date,
            )
            coupon_evaluation_count += len(summaries)
            complete_coupon_count += sum(
                1 for item in summaries if item["complete"]
            )

    report_parts.append(
        f"📚 Start öncesi değiştirilemez tahmin kaydı: {prediction_archive_count} yeni koşu."
    )
    report_parts.append(
        f"🎯 Altılı kupon değerlendirmesi: {coupon_evaluation_count} kupon; "
        f"{complete_coupon_count} kuponun 6 ayağı da sonuçlandı."
    )
    report_parts.append(
        f"🏁 Yarış sonuç sayfasıyla eşleştirilen yeni tahmin: {result_archive_count} koşu."
    )
    report_parts.append(
        f"⏳ Sonuç bekleyen: {result_archive_stats['pending']} | "
        f"Süresi dolan, başarı hesabına alınmayan: {result_archive_stats['expired']}."
    )

    historical_performance = aggregate_prediction_performance()
    report_parts.extend(format_prediction_performance(historical_performance))
    report_parts.append("")
    report_parts.append("📋 HİPODROM DURUMU")

    for track, result in status.items():
        report_parts.append(
            f"{track}: {result}"
        )

    report_parts.append("")

    report_parts.append(
        f"Toplam doğrulanan koşu: {len(all_races)}"
    )

    report_parts.append(
        "Toplam okunan at: "
        + str(
            sum(
                len(race["horses"])
                for race in all_races
            )
        )
    )

    report_parts.append("")

    report_parts.append(
        "Bu rapor otomatik veri okumasına dayanır. "
        "Programda değişiklik veya koşmaz at bilgisi olabilir."
    )

    final_report = "\n".join(report_parts)

    print("")
    print(final_report)

    save_report_archive(final_report)

    # Ayni icerigin kisa sure icinde iki kez Telegram'a gitmesini engelle.
    # Rapor basligindaki saat degisken oldugu icin parmak izinden cikarilir.
    fingerprint_source = re.sub(
        r"(?m)^Tarih:.*$",
        "Tarih: [normalize]",
        final_report
    )
    report_fingerprint = hashlib.sha256(
        fingerprint_source.encode("utf-8")
    ).hexdigest()

    previous_state = {}
    try:
        with open("tjk_state.json", "r", encoding="utf-8") as previous_file:
            previous_state = json.load(previous_file)
    except (OSError, json.JSONDecodeError):
        previous_state = {}

    previous_fingerprint = previous_state.get("last_report_fingerprint")
    previous_sent_at = previous_state.get("last_report_sent_at", 0)
    try:
        previous_sent_at = float(previous_sent_at or 0)
    except (TypeError, ValueError):
        previous_sent_at = 0

    current_timestamp = time.time()
    duplicate_window_seconds = 10 * 60
    duplicate_report = (
        previous_fingerprint == report_fingerprint
        and current_timestamp - previous_sent_at < duplicate_window_seconds
    )

    if duplicate_report:
        print(
            "Ayni TJK raporu son 10 dakika icinde gonderilmis; "
            "tekrar Telegram'a gonderilmedi.",
            flush=True
        )
    else:
        telegram_send(final_report)
        previous_sent_at = current_timestamp
        print("TJK ana raporu Telegram'a gonderildi.", flush=True)

    state = {
        "version": VERSION,
        "date": now.isoformat(),
        "status": status,
        "race_count": len(all_races),
        "horse_count": sum(
            len(race["horses"])
            for race in all_races
        ),
        "track_details": state_details,
        "last_report_fingerprint": report_fingerprint,
        "last_report_sent_at": previous_sent_at,
    }

    with open(
        "tjk_state.json",
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    print("")
    print("TJK ANALİZ BOTU TAMAMLANDI.")


if __name__ == "__main__":
    main()
