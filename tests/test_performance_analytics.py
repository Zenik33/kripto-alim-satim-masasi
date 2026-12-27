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

    def test_invalid_initial_balance_disables_drawdown_metric(self):
        stats = scanner.performance_statistics(
            self.make_state([1.0, -2.0], initial=float("nan"))
        )
        self.assertIsNone(stats["max_closed_trade_drawdown_percent"])


if __name__ == "__main__":
    unittest.main()
