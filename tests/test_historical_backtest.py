import unittest
from unittest.mock import patch

import historical_backtest
import scanner


class HistoricalBacktestTests(unittest.TestCase):
    def test_net_return_includes_round_trip_fee_and_slippage(self):
        result = historical_backtest.net_return_percent(100.0, 100.0)
        expected = (
            (1 - scanner.SLIPPAGE_RATE)
            * (1 - scanner.FEE_RATE)
            / (
                (1 + scanner.SLIPPAGE_RATE)
                * (1 + scanner.FEE_RATE)
            )
            - 1
        ) * 100
        self.assertAlmostEqual(result, expected, places=10)
        self.assertLess(result, 0)

    def test_report_includes_symbol_and_chronological_holdout_breakdowns(self):
        observations = []
        base = 1_800_000_000_000
        for index in range(10):
            for symbol, offset in (("AAAUSDT", 0.1), ("BBBUSDT", -0.1)):
                for horizon in historical_backtest.HORIZONS:
                    observations.append({
                        "symbol": symbol,
                        "signal_time": base + index * historical_backtest.FOUR_HOUR_MS,
                        "kind": "rejected_near_miss",
                        "score": 65.0,
                        "score_band": "65-69",
                        "market_regime": "bull_normal_vol",
                        "rejection_reason": "Test",
                        "horizon": horizon,
                        "net_return_pct": index * 0.01 + offset,
                    })

        report = historical_backtest.build_report(
            observations,
            symbols_requested=2,
            symbols_tested=2,
            tested_symbols=["AAAUSDT", "BBBUSDT"],
            failures=[],
        )

        for horizon in historical_backtest.HORIZONS:
            section = report["by_horizon"][horizon]
            self.assertEqual(set(section["by_symbol"]), {"AAAUSDT", "BBBUSDT"})
            self.assertEqual(section["by_symbol"]["AAAUSDT"]["count"], 10)
            periods = section["chronological_periods"]
            self.assertEqual(periods["development"]["signal_timestamps"], 6)
            self.assertEqual(periods["validation"]["signal_timestamps"], 2)
            self.assertEqual(periods["holdout"]["signal_timestamps"], 2)
            self.assertEqual(periods["development"]["count"], 12)
            self.assertEqual(periods["validation"]["count"], 4)
            self.assertEqual(periods["holdout"]["count"], 4)
            self.assertEqual(
                periods["holdout"]["clustered_confidence"]["by_kind"][
                    "rejected_near_miss"
                ]["status"],
                "insufficient_clusters",
            )
            regime_confidence = periods["holdout"]["clustered_confidence"][
                "by_market_regime"
            ]
            self.assertEqual(set(regime_confidence), {"bull_normal_vol"})
            self.assertEqual(
                regime_confidence["bull_normal_vol"]["status"],
                "insufficient_clusters",
            )
            self.assertIn("medyan GA95", historical_backtest.render_text_report(report))
            for period_name in ("development", "validation", "holdout"):
                self.assertEqual(
                    set(periods[period_name]["by_symbol"]),
                    {"AAAUSDT", "BBBUSDT"},
                )
                self.assertEqual(
                    set(periods[period_name]["by_score_band"]),
                    {"65-69"},
                )
                self.assertEqual(
                    set(periods[period_name]["by_market_regime"]),
                    {"bull_normal_vol"},
                )
                self.assertEqual(
                    set(periods[period_name]["by_rejection_reason"]),
                    {"Test"},
                )
            self.assertLess(
                periods["development"]["last_signal_time_utc"],
                periods["validation"]["first_signal_time_utc"],
            )
            self.assertLess(
                periods["validation"]["last_signal_time_utc"],
                periods["holdout"]["first_signal_time_utc"],
            )

    def test_walk_forward_handles_empty_observations(self):
        periods = historical_backtest._walk_forward_periods([])
        self.assertEqual(periods["development"]["count"], 0)
        self.assertEqual(periods["validation"]["count"], 0)
        self.assertEqual(periods["holdout"]["count"], 0)
        self.assertEqual(
            periods["holdout"]["clustered_confidence"]["by_market_regime"],
            {},
        )
        self.assertIn("BLOK BOOTSTRAP", historical_backtest.render_text_report(
            historical_backtest.build_report([], 0, 0, [], [])
        ))

    def test_sample_strength_uses_unique_signal_timestamps_not_raw_rows(self):
        base = 1_800_000_000_000
        correlated_rows = [
            {
                "signal_time": base + index * historical_backtest.FOUR_HOUR_MS,
                "net_return_pct": 0.2 if index % 2 else -0.1,
            }
            for index in range(10)
            for _ in range(40)
        ]
        summary = historical_backtest.summarize_observations(correlated_rows)
        self.assertEqual(summary["count"], 400)
        self.assertEqual(summary["unique_signal_timestamps"], 10)
        self.assertEqual(summary["sample_strength"], "yetersiz")

        diversified_rows = [
            {
                "signal_time": base + index * historical_backtest.FOUR_HOUR_MS,
                "net_return_pct": 0.2 if index % 2 else -0.1,
            }
            for index in range(120)
            for _ in range(3)
        ]
        diversified = historical_backtest.summarize_observations(diversified_rows)
        self.assertEqual(diversified["count"], 360)
        self.assertEqual(diversified["unique_signal_timestamps"], 120)
        self.assertEqual(diversified["sample_strength"], "orta")

    def test_summary_reports_sample_size_and_profit_factor(self):
        stats = historical_backtest.summarize_returns([1.0, -0.5, 0.0])
        self.assertEqual(stats["count"], 3)
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["losses"], 1)
        self.assertAlmostEqual(stats["win_rate"], 33.33, places=2)
        self.assertEqual(stats["profit_factor"], 2.0)
        self.assertEqual(stats["sample_strength"], "yetersiz")

    def test_binance_weekly_candles_use_monday_utc_alignment(self):
        week_ms = historical_backtest.WEEK_MS
        day_ms = historical_backtest.DAY_MS
        monday = 1_800_000_000_000
        monday -= (monday // day_ms + 3) % 7 * day_ms
        # Unix epoch day zero was Thursday; Monday is offset by four days.
        monday = (monday // week_ms) * week_ms + 4 * day_ms

        candles = [
            {"time": monday + index * week_ms}
            for index in range(3)
        ]
        ends = historical_backtest._closed_candle_end_times(
            candles, week_ms, alignment_offset_ms=4 * day_ms
        )
        self.assertEqual(ends, [item["time"] + week_ms for item in candles])

        with self.assertRaises(ValueError):
            historical_backtest._closed_candle_end_times(
                [{"time": (monday - 4 * day_ms)}], week_ms,
                alignment_offset_ms=4 * day_ms
            )

    def test_historical_fetch_paginates_without_duplicate_candles(self):
        interval = historical_backtest.FOUR_HOUR_MS
        start = (1_800_000_000_000 // interval) * interval

        def candle(index):
            return {
                "time": start + index * interval,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.5,
                "volume": 1000.0,
            }

        first_page = [candle(index) for index in range(1000)]
        second_page = [candle(index) for index in range(1000, 1002)]

        with patch.object(
            historical_backtest.time, "time", return_value=2_000_000.0
        ), patch.object(
            historical_backtest.time, "sleep"
        ), patch.object(
            scanner,
            "get_klines",
            side_effect=[first_page, second_page],
        ) as get_klines:
            candles = historical_backtest.fetch_historical_candles(
                "TESTUSDT", "4h", history_days=365, warmup_days=14
            )

        self.assertEqual(len(candles), 1002)
        self.assertEqual(
            [item["time"] for item in candles],
            [start + index * interval for index in range(1002)],
        )
        self.assertEqual(get_klines.call_count, 2)
        self.assertEqual(
            get_klines.call_args_list[1].kwargs["start_time"],
            first_page[-1]["time"] + interval,
        )

    def test_backtest_skips_horizons_crossing_missing_candles(self):
        four_ms = historical_backtest.FOUR_HOUR_MS
        day_ms = historical_backtest.DAY_MS
        week_ms = historical_backtest.WEEK_MS
        base = (1_800_000_000_000 // week_ms) * week_ms

        def candles(start, interval, count):
            return [
                {
                    "time": start + index * interval,
                    "open": 100.0,
                    "high": 102.0,
                    "low": 99.0,
                    "close": 100.0 + index * 0.1,
                    "volume": 1000.0,
                }
                for index in range(count)
            ]

        daily = candles(base - 100 * day_ms, day_ms, 150)
        four_hour = candles(base, four_ms, 70)
        del four_hour[51]
        weekly = candles(base - 60 * week_ms + 4 * day_ms, week_ms, 80)
        btc = candles(base - 100 * four_ms, four_ms, 120)

        with patch.object(
            scanner,
            "analyze_timeframe",
            return_value={
                "valid": True,
                "score": 80.0,
                "price": 100.0,
                "atr": 1.0,
                "volume_ratio": 1.2,
                "atr_percent": 1.0,
                "extension": 0.5,
                "rsi": 55.0,
            },
        ), patch.object(
            scanner,
            "analyze_symbol_from_timeframes",
            return_value={
                "shadow_candidate": True,
                "approved": True,
                "score": 80.0,
                "shadow_reason": "Onayli AL adayi",
            },
        ), patch.object(
            scanner, "classify_btc_market_regime", return_value="bull_normal_vol"
        ):
            observations = historical_backtest.backtest_symbol(
                "TESTUSDT", daily, four_hour, weekly, btc
            )

        first_signal_time = four_hour[49]["time"] + four_ms
        first_horizons = {
            item["horizon"]
            for item in observations
            if item["signal_time"] == first_signal_time
        }
        self.assertEqual(first_horizons, {"4h"})

    def test_pure_timeframe_analysis_matches_live_symbol_wrapper(self):
        candles = [
            {
                "time": index,
                "open": 100.0 + index * 0.1,
                "high": 101.0 + index * 0.1,
                "low": 99.0 + index * 0.1,
                "close": 100.5 + index * 0.1,
                "volume": 1000.0 + index,
            }
            for index in range(60)
        ]
        daily_result = scanner.analyze_timeframe(candles)
        four_result = scanner.analyze_timeframe(candles)
        weekly_result = scanner.analyze_timeframe(candles)
        expected = scanner.analyze_symbol_from_timeframes(
            "TESTUSDT",
            daily_result,
            four_result,
            weekly_result,
        )

        with patch.object(
            scanner,
            "get_klines",
            side_effect=[candles, candles, candles],
        ):
            actual = scanner.analyze_symbol("TESTUSDT")

        self.assertEqual(actual, expected)

    def test_backtest_excludes_indicator_warmup_before_evaluation_start(self):
        four_ms = historical_backtest.FOUR_HOUR_MS
        day_ms = historical_backtest.DAY_MS
        week_ms = historical_backtest.WEEK_MS
        base = (1_800_000_000_000 // week_ms) * week_ms

        def candles(start, interval, count):
            return [
                {
                    "time": start + index * interval,
                    "open": 100.0,
                    "high": 102.0,
                    "low": 99.0,
                    "close": 100.0 + index * 0.1,
                    "volume": 1000.0,
                }
                for index in range(count)
            ]

        daily = candles(base - 100 * day_ms, day_ms, 150)
        four_hour = candles(base, four_ms, 70)
        weekly = candles(base - 60 * week_ms + 4 * day_ms, week_ms, 80)
        btc = candles(base - 100 * four_ms, four_ms, 120)
        last_signal_time = four_hour[-7]["time"] + four_ms

        observations = historical_backtest.backtest_symbol(
            "TESTUSDT",
            daily,
            four_hour,
            weekly,
            btc,
            evaluation_start_ms=last_signal_time + 1,
        )

        self.assertEqual(observations, [])

    def test_clustered_bootstrap_groups_symbols_by_signal_timestamp(self):
        rows = []
        base = 1_800_000_000_000
        for index in range(300):
            value = -0.8 if index < 150 else 0.6
            for symbol in ("AAAUSDT", "BBBUSDT", "CCCUSDT"):
                rows.append({
                    "signal_time": base + index * historical_backtest.FOUR_HOUR_MS,
                    "symbol": symbol,
                    "net_return_pct": value,
                })

        first = historical_backtest.clustered_bootstrap_summary(rows)
        second = historical_backtest.clustered_bootstrap_summary(rows)

        self.assertEqual(first, second)
        self.assertEqual(first["status"], "estimated")
        self.assertEqual(first["observations"], 900)
        self.assertEqual(first["unique_signal_timestamps"], 300)
        self.assertEqual(first["block_days"], 7)
        self.assertEqual(first["bootstrap_samples"], 500)
        self.assertEqual(first["average_net_pct_ci_95"], second["average_net_pct_ci_95"])
        self.assertEqual(first["median_net_pct_ci_95"], second["median_net_pct_ci_95"])
        self.assertEqual(first["win_rate_ci_95"], second["win_rate_ci_95"])
        self.assertLessEqual(
            first["median_net_pct_ci_95"][0],
            first["median_net_pct_ci_95"][1],
        )
        self.assertLessEqual(first["average_net_pct_ci_95"][0], first["average_net_pct_ci_95"][1])

    def test_clustered_bootstrap_refuses_too_few_independent_timestamps(self):
        base = 1_800_000_000_000
        rows = [
            {
                "signal_time": base + index * historical_backtest.FOUR_HOUR_MS,
                "net_return_pct": 0.5,
            }
            for index in range(19)
        ]

        result = historical_backtest.clustered_bootstrap_summary(rows)

        self.assertEqual(result["status"], "insufficient_clusters")
        self.assertIsNone(result["average_net_pct_ci_95"])
        self.assertIsNone(result["median_net_pct_ci_95"])
        self.assertEqual(result["bootstrap_samples"], 0)

    def test_clustered_bootstrap_accepts_sparse_signals_across_multiple_weeks(self):
        base = 1_800_000_000_000
        rows = [
            {
                "signal_time": base + index * 8 * 60 * 60 * 1000,
                "net_return_pct": 0.5 if index % 2 else -0.2,
            }
            for index in range(120)
        ]

        result = historical_backtest.clustered_bootstrap_summary(rows)

        self.assertEqual(result["status"], "estimated")
        self.assertGreaterEqual(result["calendar_blocks"], 3)
        self.assertEqual(result["max_signal_gap_hours"], 8.0)
        self.assertIsNotNone(result["win_rate_ci_95"])

    def test_clustered_bootstrap_does_not_join_across_long_gaps(self):
        base = 1_800_000_000_000
        rows = []
        for index in range(30):
            rows.append({
                "signal_time": base + index * historical_backtest.FOUR_HOUR_MS,
                "net_return_pct": -0.5,
            })
        second_segment = base + 19 * historical_backtest.DAY_MS
        for index in range(30):
            rows.append({
                "signal_time": second_segment + index * historical_backtest.FOUR_HOUR_MS,
                "net_return_pct": 0.5,
            })

        result = historical_backtest.clustered_bootstrap_summary(rows)

        self.assertEqual(result["status"], "estimated")
        self.assertGreaterEqual(result["calendar_blocks"], 3)
        self.assertGreater(result["max_signal_gap_hours"], 24 * 7)

    def test_backtest_uses_only_closed_timeframes_and_enters_next_candle(self):
        four_ms = historical_backtest.FOUR_HOUR_MS
        day_ms = historical_backtest.DAY_MS
        week_ms = historical_backtest.WEEK_MS
        base = (1_800_000_000_000 // week_ms) * week_ms

        def candles(start, interval, count, price_step=0.1):
            return [
                {
                    "time": start + index * interval,
                    "open": 100.0,
                    "high": 102.0,
                    "low": 99.0,
                    "close": 100.0 + index * price_step,
                    "volume": 1000.0,
                }
                for index in range(count)
            ]

        daily = candles(base - 100 * day_ms, day_ms, 150)
        four_hour = candles(base, four_ms, 70)
        weekly = candles(base - 60 * week_ms + 4 * day_ms, week_ms, 80)
        btc = candles(base - 100 * four_ms, four_ms, 120)

        analyzed_windows = []

        def fake_analyze_timeframe(window):
            analyzed_windows.append(window)
            return {
                "valid": True,
                "score": 80.0,
                "price": window[-1]["close"],
                "atr": 1.0,
                "volume_ratio": 1.2,
                "atr_percent": 1.0,
                "extension": 0.5,
                "rsi": 55.0,
            }

        signal = {
            "shadow_candidate": True,
            "approved": True,
            "score": 80.0,
            "shadow_reason": "Onayli AL adayi",
        }

        with patch.object(
            scanner, "analyze_timeframe", side_effect=fake_analyze_timeframe
        ), patch.object(
            scanner, "analyze_symbol_from_timeframes", return_value=signal
        ), patch.object(
            scanner, "classify_btc_market_regime", return_value="bull_normal_vol"
        ):
            observations = historical_backtest.backtest_symbol(
                "TESTUSDT",
                daily,
                four_hour,
                weekly,
                btc,
            )

        self.assertEqual(len(observations), 15 * 3)
        self.assertEqual(
            {item["market_regime"] for item in observations},
            {"bull_normal_vol"},
        )
        self.assertTrue(all(item["kind"] == "approved" for item in observations))
        self.assertTrue(all(item["score_band"] == "80+" for item in observations))

        # First signal is index 49. The first three indicator calls are
        # daily, 4h and weekly; none may contain a candle closing in the future.
        signal_time = four_hour[49]["time"] + four_ms
        daily_window, four_window, weekly_window = analyzed_windows[:3]
        self.assertLessEqual(daily_window[-1]["time"] + day_ms, signal_time)
        self.assertEqual(four_window[-1]["time"] + four_ms, signal_time)
        self.assertLessEqual(weekly_window[-1]["time"] + week_ms, signal_time)

        # Entry is the next 4h open, not the signal candle close.
        first_4h_observation = next(
            item for item in observations if item["horizon"] == "4h"
        )
        expected_return = historical_backtest.net_return_percent(
            four_hour[50]["open"],
            four_hour[50]["close"],
        )
        self.assertAlmostEqual(
            first_4h_observation["net_return_pct"],
            round(expected_return, 6),
        )


if __name__ == "__main__":
    unittest.main()
