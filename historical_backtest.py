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
import random
from pathlib import Path
import statistics
import time

import scanner


FOUR_HOUR_MS = 4 * 60 * 60 * 1000
DAY_MS = 24 * 60 * 60 * 1000
WEEK_MS = 7 * DAY_MS
HORIZONS = {"4h": 1, "12h": 3, "24h": 6}
MAX_BACKTEST_SYMBOLS = 20
PAGE_LIMIT = 1000
MAX_HISTORY_PAGES = 5
BACKTEST_LOOKBACK_DAYS = 365
FOUR_HOUR_WARMUP_DAYS = 14
DAILY_WARMUP_DAYS = 70
WEEKLY_WARMUP_DAYS = 370
MIN_TIMEFRAME_CANDLES = 50
INTERVAL_MS = {
    "4h": FOUR_HOUR_MS,
    "1d": DAY_MS,
    "1w": WEEK_MS,
}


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


def clustered_bootstrap_summary(
    rows,
    block_days=7,
    bootstrap_samples=500,
    seed=20261228,
):
    """Moving calendar-block bootstrap, clustering all symbols at each timestamp."""
    if (
        isinstance(block_days, bool)
        or not isinstance(block_days, int)
        or block_days < 1
        or isinstance(bootstrap_samples, bool)
        or not isinstance(bootstrap_samples, int)
        or bootstrap_samples < 100
    ):
        raise ValueError("Bootstrap ayarlari gecersiz.")

    grouped = defaultdict(list)
    for item in rows:
        if not isinstance(item, dict):
            continue
        signal_time = item.get("signal_time")
        value = item.get("net_return_pct")
        if (
            isinstance(signal_time, bool)
            or not isinstance(signal_time, int)
            or isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            continue
        grouped[signal_time].append(float(value))

    signal_times = sorted(grouped)
    timestamp_count = len(signal_times)
    observation_count = sum(len(grouped[value]) for value in signal_times)
    block_ms = block_days * DAY_MS
    calendar_block_count = len({
        signal_time // block_ms for signal_time in signal_times
    })
    max_gap_hours = (
        max(
            (
                right - left
                for left, right in zip(signal_times, signal_times[1:])
            ),
            default=0,
        ) / (60 * 60 * 1000)
    )
    empty = {
        "method": (
            f"{block_days}-day moving calendar-block bootstrap; "
            "same signal timestamp is one cross-symbol cluster"
        ),
        "status": "insufficient_clusters",
        "observations": observation_count,
        "unique_signal_timestamps": timestamp_count,
        "calendar_blocks": calendar_block_count,
        "max_signal_gap_hours": round(max_gap_hours, 2),
        "block_days": block_days,
        "bootstrap_samples": 0,
        "average_net_pct_ci_95": None,
        "median_net_pct_ci_95": None,
        "win_rate_ci_95": None,
    }
    if (
        timestamp_count < 20
        or calendar_block_count < 3
        or signal_times[-1] - signal_times[0] < 3 * block_ms
    ):
        return empty

    # Blocks are calendar windows, not fixed counts of signals. This keeps
    # sparse candidate timestamps while never joining periods over long gaps.
    block_ends = []
    for index, signal_time in enumerate(signal_times):
        block_end = bisect_right(signal_times, signal_time + block_ms - 1)
        block_ends.append(max(index + 1, block_end))

    rng = random.Random(seed)
    average_samples = []
    median_samples = []
    win_samples = []
    target_timestamps = timestamp_count

    for _ in range(bootstrap_samples):
        total_return = 0.0
        total_wins = 0
        total_count = 0
        sampled_values = []
        sampled_timestamps = 0

        while sampled_timestamps < target_timestamps:
            start_index = rng.randrange(timestamp_count)
            end_index = block_ends[start_index]
            take = min(
                end_index - start_index,
                target_timestamps - sampled_timestamps,
            )
            for index in range(start_index, start_index + take):
                values = grouped[signal_times[index]]
                total_return += sum(values)
                total_wins += sum(value > 0 for value in values)
                total_count += len(values)
                sampled_values.extend(values)
            sampled_timestamps += take

        if total_count:
            average_samples.append(total_return / total_count)
            median_samples.append(statistics.median(sampled_values))
            win_samples.append(total_wins / total_count * 100)

    if len(average_samples) < 100:
        return empty

    def percentile(values, probability):
        ordered = sorted(values)
        index = int((len(ordered) - 1) * probability)
        return round(ordered[index], 5)

    return {
        "method": (
            f"{block_days}-day moving calendar-block bootstrap; "
            "same signal timestamp is one cross-symbol cluster"
        ),
        "status": "estimated",
        "observations": observation_count,
        "unique_signal_timestamps": timestamp_count,
        "calendar_blocks": calendar_block_count,
        "max_signal_gap_hours": round(max_gap_hours, 2),
        "block_days": block_days,
        "bootstrap_samples": len(average_samples),
        "average_net_pct_ci_95": [
            percentile(average_samples, 0.025),
            percentile(average_samples, 0.975),
        ],
        "median_net_pct_ci_95": [
            percentile(median_samples, 0.025),
            percentile(median_samples, 0.975),
        ],
        "win_rate_ci_95": [
            percentile(win_samples, 0.025),
            percentile(win_samples, 0.975),
        ],
    }


def is_contiguous(candles, interval_ms):
    return all(
        right["time"] - left["time"] == interval_ms
        for left, right in zip(candles, candles[1:])
    )


def fetch_historical_candles(symbol, interval, history_days, warmup_days):
    """Fetch a bounded multi-page closed-candle history from Binance Spot."""
    if interval not in INTERVAL_MS:
        raise ValueError("Backtest zaman dilimi desteklenmiyor.")
    if (
        isinstance(history_days, bool)
        or not isinstance(history_days, int)
        or history_days <= 0
        or isinstance(warmup_days, bool)
        or not isinstance(warmup_days, int)
        or warmup_days < 0
    ):
        raise ValueError("Backtest tarih araligi gecersiz.")

    interval_ms = INTERVAL_MS[interval]
    start_time = max(
        0,
        int(
            time.time() * 1000
            - (history_days + warmup_days) * DAY_MS
        ),
    )
    candles = []

    for page_index in range(MAX_HISTORY_PAGES):
        page = scanner.get_klines(
            symbol,
            interval,
            PAGE_LIMIT,
            start_time=start_time,
        )
        if not page:
            break
        if not isinstance(page, list):
            raise ValueError("Backtest mum sayfasi liste degil.")

        if candles:
            last_time = candles[-1]["time"]
            page = [
                candle for candle in page
                if isinstance(candle, dict)
                and isinstance(candle.get("time"), int)
                and candle["time"] > last_time
            ]
        if not page:
            break

        candles.extend(page)
        if len(page) < PAGE_LIMIT:
            break

        next_start = page[-1]["time"] + interval_ms
        if next_start <= start_time:
            raise ValueError("Backtest sayfalama zamani ilerlemiyor.")
        start_time = next_start

        if page_index + 1 < MAX_HISTORY_PAGES:
            time.sleep(0.1)

    return candles


def backtest_symbol(
    symbol,
    daily,
    four_hour,
    weekly,
    btc_four_hour,
    evaluation_start_ms=None,
):
    """Replay closed 4h signals and measure forward 4h/12h/24h net returns."""
    if not all(isinstance(items, list) for items in (
        daily, four_hour, weekly, btc_four_hour
    )):
        raise ValueError("Backtest mum serileri liste olmali.")

    if evaluation_start_ms is not None and (
        isinstance(evaluation_start_ms, bool)
        or not isinstance(evaluation_start_ms, int)
        or evaluation_start_ms < 0
    ):
        raise ValueError("Backtest degerlendirme baslangici gecersiz.")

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
        if (
            evaluation_start_ms is not None
            and signal_time < evaluation_start_ms
        ):
            continue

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


def summarize_observations(observations):
    """Summarize returns while grading sample strength by independent timestamps."""
    rows = list(observations)
    summary = summarize_returns([
        item["net_return_pct"] for item in rows
    ])
    timestamps = {
        item.get("signal_time")
        for item in rows
        if isinstance(item.get("signal_time"), int)
        and not isinstance(item.get("signal_time"), bool)
    }
    independent_count = len(timestamps)
    summary["unique_signal_timestamps"] = independent_count
    if independent_count < 30:
        summary["sample_strength"] = "yetersiz"
    elif independent_count < 100:
        summary["sample_strength"] = "kesifsel"
    elif independent_count < 300:
        summary["sample_strength"] = "orta"
    else:
        summary["sample_strength"] = "guclu"
    return summary


def _group_summaries(observations, field, limit=None):
    groups = defaultdict(list)
    for item in observations:
        groups[str(item.get(field) or "unknown")].append(item)
    ordered = sorted(
        groups.items(),
        key=lambda pair: (-len(pair[1]), pair[0]),
    )
    if limit is not None:
        ordered = ordered[:limit]
    return {
        key: summarize_observations(rows)
        for key, rows in ordered
    }


def _walk_forward_periods(rows):
    signal_times = sorted({
        item["signal_time"]
        for item in rows
        if isinstance(item.get("signal_time"), int)
    })
    if not signal_times:
        empty = summarize_observations([])
        empty_period = {
            "first_signal_time_utc": None,
            "last_signal_time_utc": None,
            "signal_timestamps": 0,
            "count": 0,
            "overall": empty,
            "clustered_confidence": {
                "overall": clustered_bootstrap_summary([]),
                "by_kind": {
                    "approved": clustered_bootstrap_summary([]),
                    "rejected_near_miss": clustered_bootstrap_summary([]),
                },
                "by_market_regime": {},
            },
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
            by_kind[kind] = summarize_observations([
                item for item in selected_rows if item["kind"] == kind
            ])
        result[name] = {
            "clustered_confidence": {
                "overall": clustered_bootstrap_summary(
                    selected_rows,
                    seed=20261228 + sum(ord(char) for char in name),
                ),
                "by_kind": {
                    kind: clustered_bootstrap_summary(
                        [
                            item for item in selected_rows
                            if item["kind"] == kind
                        ],
                        seed=20261228 + sum(ord(char) for char in name + kind),
                    )
                    for kind in ("approved", "rejected_near_miss")
                },
                "by_market_regime": {
                    regime: clustered_bootstrap_summary(
                        [
                            item for item in selected_rows
                            if (item.get("market_regime") or "unknown") == regime
                        ],
                        bootstrap_samples=300,
                        seed=20261228 + sum(
                            ord(char) for char in name + regime
                        ),
                    )
                    for regime in sorted({
                        item.get("market_regime") or "unknown"
                        for item in selected_rows
                    })
                },
            },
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
            "overall": summarize_observations(selected_rows),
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


def build_report(
    observations,
    symbols_requested,
    symbols_tested,
    tested_symbols,
    failures,
    history_days=BACKTEST_LOOKBACK_DAYS,
):
    by_horizon = {}
    for horizon in HORIZONS:
        horizon_rows = [
            item for item in observations if item["horizon"] == horizon
        ]
        by_kind = {}
        for kind in ("approved", "rejected_near_miss"):
            by_kind[kind] = summarize_observations([
                item for item in horizon_rows if item["kind"] == kind
            ])

        by_horizon[horizon] = {
            "overall": summarize_observations(horizon_rows),
            "clustered_confidence": {
                "overall": clustered_bootstrap_summary(
                    horizon_rows,
                    seed=20261228 + sum(ord(char) for char in horizon),
                ),
                "by_kind": {
                    kind: clustered_bootstrap_summary(
                        [
                            item for item in horizon_rows
                            if item["kind"] == kind
                        ],
                        seed=20261228 + sum(ord(char) for char in horizon + kind),
                    )
                    for kind in ("approved", "rejected_near_miss")
                },
            },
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
        "history_days": history_days,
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
                "Guncel sembol evreniyle 365 gunluk tarihsel mumlar "
                "kullanilir; indikatorler icin ek warm-up gecmisi cekilir.",
            ],
        },
        "by_horizon": by_horizon,
    }


def render_text_report(report):
    lines = [
        f"MASA HISTORICAL SIGNAL BACKTEST | {report['strategy_version']}",
        f"Tarayici surumu: {report['scanner_version']}",
        f"Tarih: {report['generated_at']}",
        f"Gecmis: {report.get('history_days', BACKTEST_LOOKBACK_DAYS)} gun",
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
        "Ufuk | Grup | Gozlem | Zaman kumesi | Basari | Ortalama net | PF | Orneklem",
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
                f"{stats.get('unique_signal_timestamps', 0)} | "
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
            f"{holdout.get('unique_signal_timestamps', 0)} | "
            f"- | {holdout_average} | {holdout_pf} | "
            f"{holdout['sample_strength']}"
        )

    lines.extend([
        "",
        "BLOK BOOTSTRAP | 7 gunluk hareketli blok | %95 guven araligi",
    ])
    for horizon, data in report["by_horizon"].items():
        for period_name in ("development", "validation", "holdout"):
            period = data["chronological_periods"][period_name]
            confidence = period["clustered_confidence"]["by_kind"][
                "rejected_near_miss"
            ]
            interval = confidence["average_net_pct_ci_95"]
            if interval is None:
                interval_text = "yetersiz zaman-kumesi"
            else:
                interval_text = f"%{interval[0]:+.3f} .. %{interval[1]:+.3f}"
            lines.append(
                f"{horizon} {period_name} yakin-red ortalama net GA95: "
                f"{interval_text} | zaman damgasi: "
                f"{confidence['unique_signal_timestamps']}"
            )

        holdout_regimes = data["chronological_periods"]["holdout"][
            "clustered_confidence"
        ]["by_market_regime"]
        for regime, confidence in sorted(holdout_regimes.items()):
            interval = confidence["average_net_pct_ci_95"]
            median_interval = confidence["median_net_pct_ci_95"]
            if interval is None:
                interval_text = "yetersiz zaman-kumesi"
            else:
                interval_text = f"%{interval[0]:+.3f} .. %{interval[1]:+.3f}"
            if median_interval is None:
                median_interval_text = "yetersiz zaman-kumesi"
            else:
                median_interval_text = (
                    f"%{median_interval[0]:+.3f} .. "
                    f"%{median_interval[1]:+.3f}"
                )
            lines.append(
                f"{horizon} holdout rejim {regime} ortalama net GA95: "
                f"{interval_text} | medyan GA95: {median_interval_text} | "
                f"N={confidence['observations']} | "
                f"zaman damgasi={confidence['unique_signal_timestamps']}"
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

    evaluation_start_ms = int(
        time.time() * 1000 - BACKTEST_LOOKBACK_DAYS * DAY_MS
    )
    btc_four_hour = fetch_historical_candles(
        "BTCUSDT",
        "4h",
        BACKTEST_LOOKBACK_DAYS,
        FOUR_HOUR_WARMUP_DAYS,
    )
    if len(btc_four_hour) < 60:
        raise RuntimeError("BTC 4s backtest verisi yetersiz.")

    observations = []
    failures = []
    tested_symbols = []
    tested = 0
    for index, symbol in enumerate(symbols, start=1):
        try:
            daily = fetch_historical_candles(
                symbol, "1d", BACKTEST_LOOKBACK_DAYS, DAILY_WARMUP_DAYS
            )
            four_hour = fetch_historical_candles(
                symbol, "4h", BACKTEST_LOOKBACK_DAYS, FOUR_HOUR_WARMUP_DAYS
            )
            weekly = fetch_historical_candles(
                symbol, "1w", BACKTEST_LOOKBACK_DAYS, WEEKLY_WARMUP_DAYS
            )
            symbol_observations = backtest_symbol(
                symbol,
                daily,
                four_hour,
                weekly,
                btc_four_hour,
                evaluation_start_ms=evaluation_start_ms,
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
