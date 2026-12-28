"""Historical, fee-adjusted signal validation for the MASA Spot strategy.

This is a directional signal study, not a portfolio or stop/target simulation.
The universe is selected from today's most liquid pairs, so survivorship bias
must be considered when interpreting results.
"""
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import statistics
import time

import scanner


FOUR_HOUR_MS = 4 * 60 * 60 * 1000
DAY_MS = 24 * 60 * 60 * 1000
WEEK_MS = 7 * DAY_MS
HORIZONS = {"4h": 1, "12h": 3, "24h": 6}
MAX_BACKTEST_SYMBOLS = 20
FOUR_HOUR_LIMIT = 1000
DAILY_LIMIT = 200
WEEKLY_LIMIT = 100
MIN_TIMEFRAME_CANDLES = 50


def score_band(score):
    if score < 55:
        return "<55"
    if score < 60:
        return "55-59"
    if score < 65:
        return "60-64"
    if score < 70:
        return "65-69"
    if score < 75:
        return "70-74"
    if score < 80:
        return "75-79"
    return "80+"


def net_return_percent(entry_price, exit_price):
    """Calculate long Spot return after round-trip fees and slippage."""
    entry = scanner.strict_float(entry_price, "backtest.entry")
    exit_value = scanner.strict_float(exit_price, "backtest.exit")
    if entry <= 0 or exit_value <= 0:
        raise ValueError("Backtest fiyatlari pozitif olmali.")

    entry_cost = entry * (1 + scanner.SLIPPAGE_RATE) * (1 + scanner.FEE_RATE)
    exit_proceeds = (
        exit_value * (1 - scanner.SLIPPAGE_RATE) * (1 - scanner.FEE_RATE)
    )
    return (exit_proceeds / entry_cost - 1) * 100


def summarize_returns(values):
    values = [
        scanner.strict_float(value, "backtest.return")
        for value in values
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(value)
    ]
    if not values:
        return {
            "count": 0,
            "wins": 0,
            "losses": 0,
            "win_rate": None,
            "average_net_pct": None,
            "median_net_pct": None,
            "profit_factor": None,
            "expectancy_pct": None,
            "sample_strength": "yetersiz",
        }

    wins = [value for value in values if value > 0]
    losses = [value for value in values if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    count = len(values)
    average = sum(values) / count

    if count < 30:
        strength = "yetersiz"
    elif count < 100:
        strength = "kesifsel"
    elif count < 300:
        strength = "orta"
    else:
        strength = "guclu"

    return {
        "count": count,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / count * 100, 2),
        "average_net_pct": round(average, 5),
        "median_net_pct": round(statistics.median(values), 5),
        "profit_factor": (
            round(gross_profit / gross_loss, 4)
            if gross_loss > 0 else None
        ),
        "expectancy_pct": round(average, 5),
        "sample_strength": strength,
    }


def _closed_candle_end_times(
    candles, interval_ms, alignment_offset_ms=0
):
    end_times = []
    previous = None
    for candle in candles:
        if not isinstance(candle, dict):
            raise ValueError("Backtest mum kaydi gecersiz.")
        candle_time = candle.get("time")
        if (
            isinstance(candle_time, bool)
            or not isinstance(candle_time, int)
            or candle_time < 0
            or candle_time % interval_ms != alignment_offset_ms
        ):
            raise ValueError("Backtest mum zamani gecersiz.")
        close_time = candle_time + interval_ms
        if previous is not None and candle_time <= previous:
            raise ValueError("Backtest mumlari kronolojik degil.")
        previous = candle_time
        end_times.append(close_time)
    return end_times


def is_contiguous(candles, interval_ms):
    return all(
        right["time"] - left["time"] == interval_ms
        for left, right in zip(candles, candles[1:])
    )


def backtest_symbol(symbol, daily, four_hour, weekly, btc_four_hour):
    """Replay closed 4h signals and measure forward 4h/12h/24h net returns."""
    if not all(isinstance(items, list) for items in (
        daily, four_hour, weekly, btc_four_hour
    )):
        raise ValueError("Backtest mum serileri liste olmali.")

    daily_ends = _closed_candle_end_times(daily, DAY_MS)
    four_ends = _closed_candle_end_times(four_hour, FOUR_HOUR_MS)
    # Binance UTC weekly klines open on Monday 00:00, which is
    # four days after the Unix epoch's Thursday weekday anchor.
    weekly_ends = _closed_candle_end_times(
        weekly, WEEK_MS, alignment_offset_ms=4 * DAY_MS
    )
    btc_ends = _closed_candle_end_times(btc_four_hour, FOUR_HOUR_MS)

    observations = []
    # Future horizon needs up to six complete 4h candles after the signal.
    for index in range(MIN_TIMEFRAME_CANDLES - 1, len(four_hour) - 6):
        signal_candle = four_hour[index]
        signal_time = four_ends[index]

        daily_end = bisect_right(daily_ends, signal_time)
        weekly_end = bisect_right(weekly_ends, signal_time)
        btc_end = bisect_right(btc_ends, signal_time)

        daily_window = daily[max(0, daily_end - 100):daily_end]
        four_window = four_hour[max(0, index - 99):index + 1]
        weekly_window = weekly[max(0, weekly_end - 100):weekly_end]
        btc_window = btc_four_hour[max(0, btc_end - 100):btc_end]

        if min(
            len(daily_window),
            len(four_window),
            len(weekly_window),
        ) < MIN_TIMEFRAME_CANDLES:
            continue
        if not (
            is_contiguous(daily_window, DAY_MS)
            and is_contiguous(four_window, FOUR_HOUR_MS)
            and is_contiguous(weekly_window, WEEK_MS)
        ):
            continue
        # A signal at candle close cannot enter until the immediately
        # following 4h candle opens. Skip any gap instead of relabelling
        # a delayed entry as a 4h/12h/24h observation.
        if four_hour[index + 1]["time"] != signal_time:
            continue

        daily_result = scanner.analyze_timeframe(daily_window)
        four_result = scanner.analyze_timeframe(four_window)
        if not daily_result.get("valid") or not four_result.get("valid"):
            continue

        weekly_result = scanner.analyze_timeframe(weekly_window)
        signal = scanner.analyze_symbol_from_timeframes(
            symbol,
            daily_result,
            four_result,
            weekly_result,
        )
        if not signal.get("shadow_candidate"):
            continue

        kind = "approved" if signal.get("approved") else "rejected_near_miss"
        score = scanner.strict_float(signal.get("score"), "backtest.score")
        regime = (
            scanner.classify_btc_market_regime(btc_window)
            if is_contiguous(btc_window, FOUR_HOUR_MS)
            else "unknown"
        )
        rejection_reason = (
            "Onayli AL adayi"
            if kind == "approved"
            else str(
                signal.get("shadow_reason")
                or signal.get("reason")
                or "Bilinmeyen red nedeni"
            )[:100]
        )

        # The signal is known only after candle[index] closes. Entry is the
        # next 4h candle open, avoiding an optimistic same-close fill.
        entry_price = four_hour[index + 1]["open"]
        for horizon, bars in HORIZONS.items():
            exit_index = index + bars
            expected_exit_open = signal_time + (bars - 1) * FOUR_HOUR_MS
            if four_hour[exit_index]["time"] != expected_exit_open:
                continue
            exit_price = four_hour[exit_index]["close"]
            observations.append({
                "symbol": symbol,
                "signal_time": signal_time,
                "kind": kind,
                "score": score,
                "score_band": score_band(score),
                "market_regime": regime,
                "rejection_reason": rejection_reason,
                "horizon": horizon,
                "net_return_pct": round(
                    net_return_percent(entry_price, exit_price), 6
                ),
            })

    return observations


def _group_summaries(observations, field, limit=None):
    groups = defaultdict(list)
    for item in observations:
        groups[str(item.get(field) or "unknown")].append(
            item["net_return_pct"]
        )
    ordered = sorted(
        groups.items(),
        key=lambda pair: (-len(pair[1]), pair[0]),
    )
    if limit is not None:
        ordered = ordered[:limit]
    return {key: summarize_returns(values) for key, values in ordered}


def _walk_forward_periods(rows):
    signal_times = sorted({
        item["signal_time"]
        for item in rows
        if isinstance(item.get("signal_time"), int)
    })
    if not signal_times:
        empty = summarize_returns([])
        empty_period = {
            "first_signal_time_utc": None,
            "last_signal_time_utc": None,
            "signal_timestamps": 0,
            "count": 0,
            "overall": empty,
            "by_kind": {
                "approved": empty,
                "rejected_near_miss": empty,
            },
            "by_market_regime": {},
            "by_score_band": {},
            "by_symbol": {},
            "by_rejection_reason": {},
        }
        return {
            "development": dict(empty_period),
            "validation": dict(empty_period),
            "holdout": dict(empty_period),
        }

    first_cut = max(1, int(len(signal_times) * 0.60)) - 1
    second_cut = max(first_cut + 1, int(len(signal_times) * 0.80)) - 1
    second_cut = min(second_cut, len(signal_times) - 1)
    development_end = signal_times[first_cut]
    validation_end = signal_times[second_cut]

    result = {}
    for name in ("development", "validation", "holdout"):
        if name == "development":
            selected_times = signal_times[:first_cut + 1]
            selected_rows = [
                item for item in rows
                if item["signal_time"] <= development_end
            ]
        elif name == "validation":
            selected_times = signal_times[first_cut + 1:second_cut + 1]
            selected_rows = [
                item for item in rows
                if development_end < item["signal_time"] <= validation_end
            ]
        else:
            selected_times = signal_times[second_cut + 1:]
            selected_rows = [
                item for item in rows
                if item["signal_time"] > validation_end
            ]
        by_kind = {}
        for kind in ("approved", "rejected_near_miss"):
            by_kind[kind] = summarize_returns([
                item["net_return_pct"]
                for item in selected_rows if item["kind"] == kind
            ])
        result[name] = {
            "first_signal_time_utc": (
                datetime.fromtimestamp(
                    selected_times[0] / 1000, tz=timezone.utc
                ).isoformat() if selected_times else None
            ),
            "last_signal_time_utc": (
                datetime.fromtimestamp(
                    selected_times[-1] / 1000, tz=timezone.utc
                ).isoformat() if selected_times else None
            ),
            "signal_timestamps": len(selected_times),
            "count": len(selected_rows),
            "overall": summarize_returns([
                item["net_return_pct"] for item in selected_rows
            ]),
            "by_kind": by_kind,
            "by_market_regime": _group_summaries(
                selected_rows, "market_regime"
            ),
            "by_score_band": _group_summaries(
                selected_rows, "score_band"
            ),
            "by_symbol": _group_summaries(selected_rows, "symbol"),
            "by_rejection_reason": _group_summaries(
                [
                    item for item in selected_rows
                    if item["kind"] == "rejected_near_miss"
                ],
                "rejection_reason",
                limit=10,
            ),
        }
    return result


def build_report(observations, symbols_requested, symbols_tested, tested_symbols, failures):
    by_horizon = {}
    for horizon in HORIZONS:
        horizon_rows = [
            item for item in observations if item["horizon"] == horizon
        ]
        by_kind = {}
        for kind in ("approved", "rejected_near_miss"):
            by_kind[kind] = summarize_returns([
                item["net_return_pct"]
                for item in horizon_rows
                if item["kind"] == kind
            ])

        by_horizon[horizon] = {
            "overall": summarize_returns([
                item["net_return_pct"] for item in horizon_rows
            ]),
            "by_kind": by_kind,
            "by_score_band": _group_summaries(
                horizon_rows, "score_band"
            ),
            "by_market_regime": _group_summaries(
                horizon_rows, "market_regime"
            ),
            "by_symbol": _group_summaries(horizon_rows, "symbol"),
            "chronological_periods": _walk_forward_periods(horizon_rows),
            "by_rejection_reason": _group_summaries(
                [
                    item for item in horizon_rows
                    if item["kind"] == "rejected_near_miss"
                ],
                "rejection_reason",
                limit=10,
            ),
        }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scanner_version": scanner.VERSION,
        "strategy_version": scanner.STRATEGY_VERSION,
        "symbols_requested": symbols_requested,
        "symbols_tested": symbols_tested,
        "tested_symbols": tested_symbols,
        "failed_symbols": failures,
        "observation_count": len(observations),
        "signal_time_range_utc": (
            {
                "first": datetime.fromtimestamp(
                    min(item["signal_time"] for item in observations) / 1000,
                    tz=timezone.utc,
                ).isoformat(),
                "last": datetime.fromtimestamp(
                    max(item["signal_time"] for item in observations) / 1000,
                    tz=timezone.utc,
                ).isoformat(),
            }
            if observations else None
        ),
        "methodology": {
            "universe": (
                "Runin yapildigi tarihteki en likit USDT Spot pariteleri; "
                "gecmise donuk evren degildir."
            ),
            "signal": (
                "Her kapanmis 4 saatlik mumdan sonra, o ana kadar kapanmis "
                "gunluk/4s/haftalik mumlarla mevcut strateji filtreleri."
            ),
            "entry": "Sinyal mumundan sonraki 4 saatlik mumun acilisi.",
            "exit": "Giris mumunun 4s, 12s ve 24s sonraki kapanisi.",
            "costs": (
                "Her iki tarafta scanner FEE_RATE ve SLIPPAGE_RATE "
                "uygulanir."
            ),
            "limitations": [
                "Guncel sembol evreni gecmis survivorship bias tasir.",
                "Portfoy boyutu, eszamanli pozisyon siniri ve stop/hedef "
                "yurutmesi simule edilmez.",
                "Bu bir sinyal yonu arastirmasidir; gercek portfoy getirisi "
                "veya karlilik garantisi degildir.",
                "4s/12s/24s gözlemleri ve aynı zaman damgasındaki pariteler bağımsız değildir; örneklem sayısı bağımsız işlem sayısı olarak yorumlanmamalıdır.",
                "Kronolojik geliştirme/doğrulama/ayrılmış dönemler yalnızca dönem kararlılığını incelemek içindir; parametreler otomatik ayarlanmaz.",
                "Sonuclara bakarak esikler otomatik degistirilmez.",
            ],
        },
        "by_horizon": by_horizon,
    }


def render_text_report(report):
    lines = [
        f"MASA HISTORICAL SIGNAL BACKTEST | {report['strategy_version']}",
        f"Tarayici surumu: {report['scanner_version']}",
        f"Tarih: {report['generated_at']}",
        (
            f"Sembol: {report['symbols_tested']}/"
            f"{report['symbols_requested']} | "
            f"Gozlem: {report['observation_count']}"
        ),
        (
            f"Veri araligi UTC: "
            f"{report['signal_time_range_utc']['first']} - "
            f"{report['signal_time_range_utc']['last']}"
            if report["signal_time_range_utc"] else "Veri araligi: olcum yok"
        ),
        "",
        "Ufuk | Grup | N | Basari | Ortalama net | PF | Orneklem",
    ]
    for horizon, data in report["by_horizon"].items():
        for kind, label in (
            ("approved", "Onayli"),
            ("rejected_near_miss", "Reddedilen yakin aday"),
        ):
            stats = data["by_kind"][kind]
            win_rate = (
                f"%{stats['win_rate']:.1f}"
                if stats["win_rate"] is not None else "-"
            )
            average = (
                f"%{stats['average_net_pct']:+.3f}"
                if stats["average_net_pct"] is not None else "-"
            )
            profit_factor = (
                f"{stats['profit_factor']:.2f}"
                if stats["profit_factor"] is not None else "-"
            )
            lines.append(
                f"{horizon} | {label} | {stats['count']} | "
                f"{win_rate} | {average} | {profit_factor} | "
                f"{stats['sample_strength']}"
            )

        holdout = data["chronological_periods"]["holdout"]["overall"]
        holdout_average = (
            f"%{holdout['average_net_pct']:+.3f}"
            if holdout["average_net_pct"] is not None else "-"
        )
        holdout_pf = (
            f"{holdout['profit_factor']:.2f}"
            if holdout["profit_factor"] is not None else "-"
        )
        lines.append(
            f"{horizon} | Son dönem holdout | {holdout['count']} | "
            f"- | {holdout_average} | {holdout_pf} | "
            f"{holdout['sample_strength']}"
        )

    lines.extend(["", "YONTEM SINIRLARI"])
    lines.extend(f"- {item}" for item in report["methodology"]["limitations"])
    if report["failed_symbols"]:
        lines.extend(["", "VERI ALINAMAYAN SEMBOLLER"])
        lines.extend(f"- {item}" for item in report["failed_symbols"])
    return "\n".join(lines) + "\n"


def write_report(report, output_dir="reports/crypto/backtest"):
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "latest.json"
    text_path = directory / "latest.txt"

    json_tmp = json_path.with_suffix(".json.tmp")
    text_tmp = text_path.with_suffix(".txt.tmp")
    json_tmp.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    text_tmp.write_text(render_text_report(report), encoding="utf-8")
    os.replace(json_tmp, json_path)
    os.replace(text_tmp, text_path)
    return json_path, text_path


def run_backtest():
    symbols = scanner.get_exchange_symbols()[:MAX_BACKTEST_SYMBOLS]
    if not symbols:
        raise RuntimeError("Backtest icin uygun Spot sembolu bulunamadi.")

    btc_four_hour = scanner.get_klines("BTCUSDT", "4h", FOUR_HOUR_LIMIT)
    if len(btc_four_hour) < 60:
        raise RuntimeError("BTC 4s backtest verisi yetersiz.")

    observations = []
    failures = []
    tested_symbols = []
    tested = 0
    for index, symbol in enumerate(symbols, start=1):
        try:
            daily = scanner.get_klines(symbol, "1d", DAILY_LIMIT)
            four_hour = scanner.get_klines(
                symbol, "4h", FOUR_HOUR_LIMIT
            )
            weekly = scanner.get_klines(symbol, "1w", WEEKLY_LIMIT)
            symbol_observations = backtest_symbol(
                symbol,
                daily,
                four_hour,
                weekly,
                btc_four_hour,
            )
            observations.extend(symbol_observations)
            tested_symbols.append(symbol)
            tested += 1
            print(
                f"[{index}/{len(symbols)}] {symbol}: "
                f"{len(symbol_observations)} ufuk gozlemi"
            )
        except Exception as error:
            failures.append(f"{symbol}: {type(error).__name__}: {error}")
            print(f"[{index}/{len(symbols)}] {symbol} ATLANDI: {error}")
        time.sleep(0.15)

    if tested == 0:
        raise RuntimeError(
            "Backtest icin hicbir sembol verisi dogrulanamadi; "
            "onceki rapor korunuyor."
        )

    report = build_report(
        observations,
        symbols_requested=len(symbols),
        symbols_tested=tested,
        tested_symbols=tested_symbols,
        failures=failures,
    )
    paths = write_report(report)
    print(render_text_report(report))
    print(f"Raporlar kaydedildi: {paths[0]} | {paths[1]}")
    return report


if __name__ == "__main__":
    run_backtest()
