import unittest
from unittest.mock import patch

import scanner


class CryptoScannerTests(unittest.TestCase):
    def test_real_orders_remain_disabled(self):
        self.assertFalse(scanner.REAL_ORDERS_ENABLED)

    def test_daily_loss_lock_explains_blocked_new_entries(self):
        state = {"daily": {"locked": True}, "accounting_frozen": False}
        reconciliation = {"ok": True}
        snapshot = {"anomalies": []}
        self.assertEqual(
            scanner.new_entry_block_reason(
                state, reconciliation, snapshot, True
            ),
            "Gunluk zarar limiti kilidi aktif",
        )

    def test_entry_allowed_when_all_safety_checks_pass(self):
        state = {"daily": {"locked": False}, "accounting_frozen": False}
        reconciliation = {"ok": True}
        snapshot = {"anomalies": []}
        self.assertIsNone(
            scanner.new_entry_block_reason(
                state, reconciliation, snapshot, True
            )
        )

    def test_open_position_uses_live_price_and_rechecks_reward_risk(self):
        state = {"cash": 100.0, "positions": {}, "ledger": []}
        signal = {
            "symbol": "BTCUSDT",
            "price": 100.0,
            "stop": 97.0,
            "target": 107.0,
            "score": 80.0,
        }

        with patch("scanner.get_current_price", return_value=101.0), patch(
            "scanner.timestamp", return_value="2026-12-24T00:00:00+00:00"
        ):
            opened = scanner.open_position(state, signal, 50.0, 100.0)

        self.assertTrue(opened)
        position = state["positions"]["BTCUSDT"]
        self.assertGreater(position["entry_price"], 101.0)
        self.assertAlmostEqual(position["stop"], 97.0)
        self.assertAlmostEqual(position["target"], 107.0)
        self.assertAlmostEqual(state["cash"], 80.0)

    def test_open_position_rejects_stale_signal_after_target_was_passed(self):
        state = {"cash": 100.0, "positions": {}, "ledger": []}
        signal = {
            "symbol": "BTCUSDT",
            "price": 100.0,
            "stop": 97.0,
            "target": 107.0,
            "score": 80.0,
        }

        with patch("scanner.get_current_price", return_value=108.0):
            opened = scanner.open_position(state, signal, 50.0, 100.0)

        self.assertFalse(opened)
        self.assertEqual(state["cash"], 100.0)
        self.assertEqual(state["positions"], {})
        self.assertEqual(state["ledger"], [])

    def test_open_position_rejects_live_price_when_net_reward_risk_falls_below_minimum(self):
        state = {"cash": 100.0, "positions": {}, "ledger": []}
        signal = {
            "symbol": "BTCUSDT",
            "price": 100.0,
            "stop": 97.0,
            "target": 104.0,
            "score": 80.0,
        }

        with patch("scanner.get_current_price", return_value=102.8):
            opened = scanner.open_position(state, signal, 50.0, 100.0)

        self.assertFalse(opened)
        self.assertEqual(state["cash"], 100.0)
        self.assertEqual(state["positions"], {})

    def test_shadow_signal_deduplicates_symbol_within_four_hours(self):
        state = {"shadow": []}
        signal = {"symbol": "BTCUSDT", "price": 100.0, "score": 75.0}

        with patch("scanner.time.time", return_value=1_000_000), patch(
            "scanner.timestamp", return_value="2026-12-23T00:00:00+00:00"
        ):
            self.assertTrue(scanner.add_shadow_signal(state, signal))
            self.assertFalse(scanner.add_shadow_signal(state, signal))

        self.assertEqual(len(state["shadow"]), 1)

    def test_shadow_measurement_uses_one_bulk_price_request(self):
        now = 1_000_000
        state = {
            "shadow": [{
                "symbol": "BTCUSDT",
                "entry_price": 100.0,
                "created_epoch": now - 4 * 3600,
                "measurements": {},
            }]
        }

        with patch("scanner.time.time", return_value=now), patch(
            "scanner.api_get",
            return_value=[{"symbol": "BTCUSDT", "price": "102.0"}],
        ) as api, patch(
            "scanner.timestamp", return_value="2026-12-23T00:00:00+00:00"
        ):
            scanner.update_shadow(state)

        api.assert_called_once_with("/api/v3/ticker/price")
        measurement = state["shadow"][0]["measurements"]["4h"]
        self.assertAlmostEqual(measurement["change_percent"], 2.0)
        self.assertLess(measurement["net_change_percent"], 2.0)
        self.assertGreater(measurement["net_change_percent"], 1.0)

    def test_symbol_universe_prioritizes_liquid_spot_pairs(self):
        exchange = {
            "symbols": [
                {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT",
                 "status": "TRADING", "isSpotTradingAllowed": True},
                {"symbol": "LOWUSDT", "baseAsset": "LOW", "quoteAsset": "USDT",
                 "status": "TRADING", "isSpotTradingAllowed": True},
                {"symbol": "USDCUSDT", "baseAsset": "USDC", "quoteAsset": "USDT",
                 "status": "TRADING", "isSpotTradingAllowed": True},
                {"symbol": "ETHBTC", "baseAsset": "ETH", "quoteAsset": "BTC",
                 "status": "TRADING", "isSpotTradingAllowed": True},
            ]
        }
        tickers = [
            {"symbol": "BTCUSDT", "quoteVolume": "100000000"},
            {"symbol": "LOWUSDT", "quoteVolume": "1000"},
            {"symbol": "USDCUSDT", "quoteVolume": "500000000"},
        ]
        with patch("scanner.api_get", side_effect=[exchange, tickers]):
            self.assertEqual(scanner.get_exchange_symbols(), ["BTCUSDT", "LOWUSDT"])

    def test_symbol_universe_respects_maximum_size(self):
        old_limit = scanner.MAX_SYMBOLS_TO_ANALYZE
        scanner.MAX_SYMBOLS_TO_ANALYZE = 1
        exchange = {
            "symbols": [
                {"symbol": "AAAUSDT", "baseAsset": "AAA", "quoteAsset": "USDT",
                 "status": "TRADING", "isSpotTradingAllowed": True},
                {"symbol": "BBBUSDT", "baseAsset": "BBB", "quoteAsset": "USDT",
                 "status": "TRADING", "isSpotTradingAllowed": True},
            ]
        }
        tickers = [
            {"symbol": "AAAUSDT", "quoteVolume": "10"},
            {"symbol": "BBBUSDT", "quoteVolume": "20"},
        ]
        try:
            with patch("scanner.api_get", side_effect=[exchange, tickers]):
                self.assertEqual(scanner.get_exchange_symbols(), ["BBBUSDT"])
        finally:
            scanner.MAX_SYMBOLS_TO_ANALYZE = old_limit

    def test_shadow_statistics_prefers_net_return(self):
        state = {
            "shadow": [{
                "measurements": {
                    "4h": {
                        "change_percent": 0.5,
                        "net_change_percent": -0.2,
                    }
                }
            }]
        }
        stats = scanner.shadow_statistics(state)
        self.assertEqual(stats["4h"]["count"], 1)
        self.assertEqual(stats["4h"]["win_rate"], 0)
        self.assertAlmostEqual(stats["4h"]["average"], -0.2)


if __name__ == "__main__":
    unittest.main()
