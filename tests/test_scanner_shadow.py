import unittest
from unittest.mock import patch

import scanner


class ShadowMeasurementTests(unittest.TestCase):
    def test_invalid_measurement_status_is_not_counted_as_return(self):
        state = {
            "shadow": [{
                "kind": "approved",
                "score_band": "70-74",
                "rejection_reason": "Onayli AL adayi",
                "measurements": {
                    "4h": {"status": "error", "net_change_percent": 50.0}
                },
            }]
        }
        stats = scanner.shadow_statistics(state)["4h"]
        self.assertEqual(stats["count"], 0)
        self.assertEqual(stats["pending"], 1)
        self.assertIsNone(stats["average"])

    def test_legacy_measurement_without_status_remains_compatible(self):
        state = {
            "shadow": [{
                "kind": "approved",
                "measurements": {"4h": {"change_percent": 2.5}},
            }]
        }
        stats = scanner.shadow_statistics(state)["4h"]
        self.assertEqual(stats["count"], 1)
        self.assertAlmostEqual(stats["average"], 2.5)

    def test_malformed_due_measurement_is_retried(self):
        now = 2_000_000.0
        state = {
            "shadow": [{
                "symbol": "BTCUSDT",
                "entry_price": 100.0,
                "created_epoch": now - 4.5 * 3600,
                "measurements": {
                    "4h": {"status": "error", "net_change_percent": 99.0}
                },
            }]
        }
        ticker = [{"symbol": "BTCUSDT", "price": "110.0"}]
        with patch("scanner.time.time", return_value=now), patch(
            "scanner.api_get", return_value=ticker
        ):
            scanner.update_shadow(state)

        measured = state["shadow"][0]["measurements"]["4h"]
        self.assertEqual(measured["status"], "measured")
        self.assertAlmostEqual(measured["price"], 110.0)
        self.assertNotEqual(measured["net_change_percent"], 99.0)

    def test_expired_unmeasured_horizon_is_marked_missed(self):
        now = 3_000_000.0
        state = {
            "shadow": [{
                "symbol": "BTCUSDT",
                "entry_price": 100.0,
                "created_epoch": now - 5.1 * 3600,
                "measurements": {},
            }]
        }
        with patch("scanner.time.time", return_value=now), patch(
            "scanner.api_get"
        ) as api_get:
            scanner.update_shadow(state)

        api_get.assert_not_called()
        measurement = state["shadow"][0]["measurements"]["4h"]
        self.assertEqual(measurement["status"], "missed")
        self.assertEqual(measurement["reason"], "measurement_window_expired")


if __name__ == "__main__":
    unittest.main()
