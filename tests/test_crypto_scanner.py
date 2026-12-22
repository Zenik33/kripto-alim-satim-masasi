import unittest
from unittest.mock import patch

import scanner


class CryptoScannerTests(unittest.TestCase):
    def test_real_orders_remain_disabled(self):
        self.assertFalse(scanner.REAL_ORDERS_ENABLED)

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
