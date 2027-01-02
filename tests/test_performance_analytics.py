import unittest

import scanner


class PerformanceAnalyticsTests(unittest.TestCase):
    def make_state(self, pnls, initial=100.0):
        return {
            "initial_balance": initial,
            "realized_pnl_total": sum(pnls),
            "closed_trades": [{"net_pnl": value} for value in pnls],
        }

    def test_performance_includes_expectancy_payoff_and_closed_drawdown(self):
        stats = scanner.performance_statistics(
            self.make_state([10.0, -5.0, -5.0, 10.0])
        )
        self.assertEqual(stats["total"], 4)
        self.assertEqual(stats["wins"], 2)
        self.assertEqual(stats["losses"], 2)
        self.assertAlmostEqual(stats["average_win"], 10.0)
        self.assertAlmostEqual(stats["average_loss"], -5.0)
        self.assertAlmostEqual(stats["payoff_ratio"], 2.0)
        self.assertAlmostEqual(stats["expectancy"], 2.5)
        self.assertAlmostEqual(stats["profit_factor"], 2.0)
        self.assertAlmostEqual(
            stats["max_closed_trade_drawdown_percent"],
            10.0 / 110.0 * 100,
        )

    def test_profit_factor_is_not_reported_as_zero_when_there_are_no_losses(self):
        stats = scanner.performance_statistics(self.make_state([3.0, 2.0]))
        self.assertIsNone(stats["profit_factor"])
        self.assertEqual(stats["wins"], 2)
        self.assertIsNone(stats["average_loss"])

    def test_empty_history_has_no_invented_profit_factor(self):
        stats = scanner.performance_statistics(self.make_state([]))
        self.assertEqual(stats["total"], 0)
        self.assertEqual(stats["expectancy"], 0.0)
        self.assertIsNone(stats["profit_factor"])
        self.assertEqual(stats["max_closed_trade_drawdown_percent"], 0.0)

    def test_btc_market_regime_classifier_labels_trend_and_volatility(self):
        def candles(start, step, spread=0.2):
            rows = []
            price = start
            for index in range(70):
                price += step
                rows.append({
                    "open": price - 0.1,
                    "high": price * (1 + spread / 100),
                    "low": price * (1 - spread / 100),
                    "close": price,
                    "volume": 100.0,
                })
            return rows

        bullish = scanner.classify_btc_market_regime(candles(100, 1))
        bearish = scanner.classify_btc_market_regime(candles(200, -1))
        volatile = scanner.classify_btc_market_regime(
            candles(100, 0.0, spread=2.0)
        )
        self.assertEqual(bullish, "bull_normal_vol")
        self.assertEqual(bearish, "bear_normal_vol")
        self.assertEqual(volatile, "sideways_high_vol")
        self.assertEqual(scanner.classify_btc_market_regime([]), "unknown")

    def test_shadow_statistics_segment_by_btc_market_regime(self):
        state = {
            "shadow": [
                {
                    "market_regime": "bull_normal_vol",
                    "measurements": {"4h": {"status": "measured", "net_change_percent": 1.5}},
                },
                {
                    "market_regime": "bull_normal_vol",
                    "measurements": {"4h": {"status": "measured", "net_change_percent": -0.5}},
                },
                {
                    "market_regime": "bear_high_vol",
                    "measurements": {"4h": {"status": "measured", "net_change_percent": -2.0}},
                },
                {
                    "market_regime": "untrusted",
                    "measurements": {"4h": {"status": "measured", "net_change_percent": 0.5}},
                },
            ]
        }
        stats = scanner.shadow_statistics(state)["4h"]["market_regimes"]
        self.assertEqual(stats["bull_normal_vol"]["count"], 2)
        self.assertAlmostEqual(stats["bull_normal_vol"]["average"], 0.5)
        self.assertEqual(stats["bear_high_vol"]["losses"], 1)
        self.assertEqual(stats["unknown"]["count"], 1)

    def test_shadow_statistics_separates_pending_from_corrupt_measurements(self):
        state = {
            "shadow": [
                {"kind": "approved"},
                {"kind": "approved", "measurements": {}},
                {"kind": "approved", "measurements": {"4h": {}}},
                {"kind": "approved", "measurements": {"4h": {"status": "measured"}}},
                {"kind": "rejected_near_miss", "measurements": {"4h": "corrupt"}},
                {"kind": "rejected_near_miss", "measurements": {"4h": None}},
                {"kind": "rejected_near_miss", "measurements": {"4h": {"status": "missed"}}},
            ]
        }
        stats = scanner.shadow_statistics(state)["4h"]
        self.assertEqual(stats["pending"], 2)
        self.assertEqual(stats["invalid"], 4)
        self.assertEqual(stats["missed"], 1)
        self.assertEqual(stats["cohorts"]["approved"]["pending"], 2)
        self.assertEqual(stats["cohorts"]["approved"]["invalid"], 2)
        self.assertEqual(stats["cohorts"]["rejected_near_miss"]["invalid"], 2)

    def test_shadow_sample_label_prevents_overreading_small_cohorts(self):
        self.assertEqual(scanner.shadow_sample_label(0), "kesifsel")
        self.assertEqual(scanner.shadow_sample_label(29), "kesifsel")
        self.assertEqual(scanner.shadow_sample_label(30), "sinirli")
        self.assertEqual(scanner.shadow_sample_label(99), "sinirli")
        self.assertEqual(
            scanner.shadow_sample_label(100),
            "daha genis, yine de kesin degil",
        )
        self.assertEqual(scanner.shadow_sample_label(True), "gecersiz")
        self.assertEqual(scanner.shadow_sample_label(-1), "gecersiz")

    def test_shadow_confidence_interval_formatter_validates_bounds(self):
        self.assertEqual(
            scanner.shadow_confidence_interval_text({"win_rate_ci_95": [12.345, 67.891]}),
            "%12.3-%67.9",
        )
        for interval in (None, [10], [True, 80], [80, 20], [-1, 50], [0, 101], [0, float("nan")], ["10", 50]):
            with self.subTest(interval=interval):
                self.assertEqual(
                    scanner.shadow_confidence_interval_text({"win_rate_ci_95": interval}),
                    "hesaplanamadi",
                )
    def test_malformed_closed_trade_records_are_excluded_without_crashing(self):
        state = self.make_state([2.0, -1.0])
        state["closed_trades"].insert(1, None)
        state["closed_trades"].append(["corrupt"])

        stats = scanner.performance_statistics(state)

        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["losses"], 1)
        self.assertEqual(stats["invalid_trade_records"], 2)
        self.assertAlmostEqual(stats["expectancy"], 0.5)

    def test_invalid_initial_balance_disables_drawdown_metric(self):
        stats = scanner.performance_statistics(
            self.make_state([1.0, -2.0], initial=float("nan"))
        )
        self.assertIsNone(stats["max_closed_trade_drawdown_percent"])


if __name__ == "__main__":
    unittest.main()
