import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from tjk_analiz import aggregate_sixfold_coupon_results


class SixfoldArchiveIntegrityTests(unittest.TestCase):
    def write_snapshot(self, directory, filename, race_number, start_number=3,
                       selected=None, winner=1):
        selected = selected if selected is not None else [winner]
        snapshot = {
            "race_number": race_number,
            "published_result": {
                "evaluation": {"winner_number": winner}
            },
            "sixfold_legs": [{
                "coupon_number": 1,
                "start_number": start_number,
                "race_number": race_number,
                "selected_numbers": selected,
            }],
        }
        with open(os.path.join(directory, filename), "w", encoding="utf-8") as f:
            json.dump(snapshot, f)

    def test_six_consecutive_legs_are_complete(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            for race in range(3, 9):
                self.write_snapshot(directory, f"{race:02d}.json", race)
            result = aggregate_sixfold_coupon_results(
                "bursa", datetime(2026, 12, 23, tzinfo=timezone.utc),
                root=root, prediction_date="2026-12-23"
            )
            self.assertEqual(len(result), 1)
            self.assertTrue(result[0]["complete"])
            self.assertTrue(result[0]["all_legs_hit"])

    def test_six_nonconsecutive_legs_are_not_complete(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            for race in (3, 4, 5, 7, 8, 9):
                self.write_snapshot(directory, f"{race:02d}.json", race)
            result = aggregate_sixfold_coupon_results(
                "bursa", datetime(2026, 12, 23, tzinfo=timezone.utc),
                root=root, prediction_date="2026-12-23"
            )
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["evaluated_legs"], 6)
            self.assertFalse(result[0]["complete"])
            self.assertIsNone(result[0]["all_legs_hit"])

    def test_leg_cannot_borrow_winner_from_a_different_race_snapshot(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            snapshot = {
                "race_number": 3,
                "published_result": {"evaluation": {"winner_number": 1}},
                "sixfold_legs": [{
                    "coupon_number": 1,
                    "start_number": 3,
                    "race_number": 4,
                    "selected_numbers": [1],
                }],
            }
            with open(os.path.join(directory, "03.json"), "w", encoding="utf-8") as f:
                json.dump(snapshot, f)
            result = aggregate_sixfold_coupon_results(
                "bursa", datetime(2026, 12, 23, tzinfo=timezone.utc),
                root=root, prediction_date="2026-12-23"
            )
            self.assertEqual(result, [])

    def test_conflicting_duplicate_leg_invalidates_coupon(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            for race in range(3, 9):
                self.write_snapshot(directory, f"{race:02d}.json", race)
            # Duplicate race 3 with contradictory selected horses.
            self.write_snapshot(directory, "99.json", 3, selected=[2], winner=1)
            result = aggregate_sixfold_coupon_results(
                "bursa", datetime(2026, 12, 23, tzinfo=timezone.utc),
                root=root, prediction_date="2026-12-23"
            )
            self.assertEqual(result, [])


if __name__ == "__main__":
    unittest.main()
