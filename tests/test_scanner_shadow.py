import unittest
from unittest.mock import patch

import scanner


class ShadowMeasurementTests(unittest.TestCase):
    def test_rejected_candidate_can_later_become_approved_within_four_hours(self):
        now = 2_000_000.0
        state = {"shadow": [{
            "symbol": "BTCUSDT",
            "kind": "rejected_near_miss",
            "created_epoch": now - 900,
            "entry_price": 100.0,
            "measurements": {},
        }]}
        signal = {
            "symbol": "BTCUSDT",
            "price": 101.0,
            "score": 74.0,
            "approved": True,
        }
        with patch("scanner.time.time", return_value=now):
            added = scanner.add_shadow_signal(state, signal)
        self.assertTrue(added)
        self.assertEqual(len(state["shadow"]), 2)
        self.assertEqual(state["shadow"][-1]["kind"], "approved")

    def test_same_signal_class_is_deduplicated_within_four_hours(self):
        now = 2_000_000.0
        state = {"shadow": [{
            "symbol": "BTCUSDT",
            "kind": "approved",
            "created_epoch": now - 900,
            "entry_price": 100.0,
            "measurements": {},
        }]}
        signal = {
            "symbol": "BTCUSDT",
            "price": 101.0,
            "score": 74.0,
            "approved": True,
        }
        with patch("scanner.time.time", return_value=now):
            added = scanner.add_shadow_signal(state, signal)
        self.assertFalse(added)
        self.assertEqual(len(state["shadow"]), 1)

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
        self.assertEqual(stats["pending"], 0)
        self.assertEqual(stats["invalid"], 1)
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

    def test_expired_unmeasured_horizon_uses_historical_candle_backfill(self):
        now = 3_000_000.0
        created = now - 5.1 * 3600
        state = {
            "shadow": [{
                "symbol": "BTCUSDT",
                "entry_price": 100.0,
                "created_epoch": created,
                "measurements": {},
            }]
        }
        historical_price = (105.0, created + 4 * 3600)
        with patch("scanner.time.time", return_value=now), patch(
            "scanner.api_get"
        ) as api_get, patch(
            "scanner.get_shadow_historical_price",
            return_value=historical_price,
        ) as historical_lookup:
            scanner.update_shadow(state)

        api_get.assert_not_called()
        historical_lookup.assert_called_once_with("BTCUSDT", created + 4 * 3600)
        measurement = state["shadow"][0]["measurements"]["4h"]
        self.assertEqual(measurement["status"], "measured")
        self.assertEqual(measurement["measurement_source"], "historical_1m_kline")
        self.assertAlmostEqual(measurement["price"], 105.0)
        self.assertAlmostEqual(measurement["actual_elapsed_hours"], 4.0)



    def test_win_rate_confidence_interval_shows_small_sample_uncertainty(self):
        state = {
            "shadow": [{
                "kind": "approved",
                "measurements": {
                    "4h": {"status": "measured", "net_change_percent": 1.0}
                },
            }]
        }
        stats = scanner.shadow_statistics(state)["4h"]
        self.assertEqual(stats["count"], 1)
        self.assertEqual(stats["sample_strength"], "kesifsel")
        low, high = stats["win_rate_ci_95"]
        self.assertLess(low, 100.0)
        self.assertEqual(high, 100.0)

    def test_sample_strength_labels_change_only_with_observation_count(self):
        records = []
        for index in range(100):
            records.append({
                "kind": "approved",
                "measurements": {
                    "4h": {"status": "measured", "net_change_percent": 0.1}
                },
            })
        for count, expected in ((29, "kesifsel"), (30, "sinirli"), (100, "daha genis, yine de kesin degil")):
            stats = scanner.shadow_statistics({"shadow": records[:count]})["4h"]
            self.assertEqual(stats["sample_strength"], expected)
            self.assertEqual(stats["count"], count)

    def test_malformed_unhashable_signal_kinds_do_not_crash_statistics(self):
        state = {"shadow": [
            {"kind": ["approved"], "measurements": {}},
            {"kind": {"unexpected": "value"}, "measurements": {}},
            {"kind": True, "measurements": {}},
            {"kind": "approved", "measurements": {
                "4h": {"status": "measured", "net_change_percent": 1.0}
            }},
        ]}
        stats = scanner.shadow_statistics(state)["4h"]
        self.assertEqual(stats["count"], 1)
        self.assertEqual(stats["invalid_kind_records"], 3)
        self.assertEqual(stats["cohorts"]["approved"]["count"], 1)

    def test_no_measurements_has_no_confidence_interval(self):
        stats = scanner.shadow_statistics({"shadow": []})["4h"]
        self.assertEqual(stats["count"], 0)
        self.assertIsNone(stats["win_rate_ci_95"])
        self.assertIsNone(stats["win_rate"])

if __name__ == "__main__":
    unittest.main()
