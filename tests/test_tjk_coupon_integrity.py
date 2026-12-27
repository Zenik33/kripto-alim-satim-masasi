import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from tjk_analiz import (
    aggregate_sixfold_coupon_results,
    aggregate_prediction_performance,
    evaluate_prediction_snapshot,
)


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

    def test_historical_performance_rejects_six_nonconsecutive_races_as_complete(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            for race in (3, 4, 5, 7, 8, 9):
                snapshot = {
                    "race_number": race,
                    "published_result": {
                        "evaluation": {"winner_number": 1}
                    },
                    "sixfold_legs": [{
                        "coupon_number": 1,
                        "start_number": 3,
                        "race_number": race,
                        "selected_numbers": [1],
                    }],
                }
                with open(os.path.join(directory, f"{race:02d}.json"), "w", encoding="utf-8") as f:
                    json.dump(snapshot, f)
            overall = aggregate_prediction_performance(root)["overall"]
            self.assertEqual(overall["sixfold_leg_sample"], 6)
            self.assertEqual(overall["complete_coupons"], 0)
            self.assertEqual(overall["successful_complete_coupons"], 0)

    def test_historical_performance_ignores_leg_from_another_race(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            for race in range(3, 9):
                leg_race = race + 1 if race == 5 else race
                snapshot = {
                    "race_number": race,
                    "published_result": {
                        "evaluation": {"winner_number": 1}
                    },
                    "sixfold_legs": [{
                        "coupon_number": 1,
                        "start_number": 3,
                        "race_number": leg_race,
                        "selected_numbers": [1],
                    }],
                }
                with open(os.path.join(directory, f"{race:02d}.json"), "w", encoding="utf-8") as f:
                    json.dump(snapshot, f)
            overall = aggregate_prediction_performance(root)["overall"]
            self.assertEqual(overall["sixfold_leg_sample"], 5)
            self.assertEqual(overall["complete_coupons"], 0)

    def test_conflicting_duplicate_leg_invalidates_coupon_and_clears_stale_summary(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            for race in range(3, 9):
                self.write_snapshot(directory, f"{race:02d}.json", race)
            # Duplicate race 3 with contradictory selected horses.
            self.write_snapshot(directory, "99.json", 3, selected=[1, 2], winner=1)
            stale_path = os.path.join(directory, "coupons.json")
            with open(stale_path, "w", encoding="utf-8") as f:
                json.dump({"coupons": [{"complete": True}]}, f)
            result = aggregate_sixfold_coupon_results(
                "bursa", datetime(2026, 12, 23, tzinfo=timezone.utc),
                root=root, prediction_date="2026-12-23"
            )
            self.assertEqual(result, [])
            with open(stale_path, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["coupons"], [])


    def test_historical_performance_deduplicates_identical_duplicate_leg(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            for race in range(3, 9):
                self.write_snapshot(directory, f"{race:02d}.json", race)
            # Same archived leg appears in a second file: it must count once.
            self.write_snapshot(directory, "99.json", 3)
            overall = aggregate_prediction_performance(root)["overall"]
            self.assertEqual(overall["sixfold_leg_sample"], 6)
            self.assertEqual(overall["sixfold_leg_hits"], 6)
            self.assertEqual(overall["complete_coupons"], 1)
            self.assertEqual(overall["successful_complete_coupons"], 1)

    def test_historical_performance_rejects_conflicting_duplicate_leg_even_if_hit_matches(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            for race in range(3, 9):
                self.write_snapshot(directory, f"{race:02d}.json", race)
            # The winner is selected in both records, but the ticket selections differ.
            self.write_snapshot(directory, "99.json", 3, selected=[1, 2], winner=1)
            overall = aggregate_prediction_performance(root)["overall"]
            self.assertEqual(overall["sixfold_leg_sample"], 5)
            self.assertEqual(overall["sixfold_leg_hits"], 5)
            self.assertEqual(overall["complete_coupons"], 0)
            self.assertEqual(overall["successful_complete_coupons"], 0)



    def test_historical_performance_counts_duplicate_race_snapshot_once(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            snapshot = {
                "race_number": 3,
                "published_result": {
                    "evaluation": {"winner_number": 1, "winner_prediction_rank": 1}
                },
            }
            for filename in ("03.json", "99.json"):
                with open(os.path.join(directory, filename), "w", encoding="utf-8") as f:
                    json.dump(snapshot, f)

            overall = aggregate_prediction_performance(root)["overall"]
            self.assertEqual(overall["evaluated_races"], 1)
            self.assertEqual(overall["top1_hits"], 1)
            self.assertEqual(overall["top3_hits"], 1)
            self.assertEqual(overall["top5_hits"], 1)

    def test_historical_performance_excludes_conflicting_duplicate_race_snapshots(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            snapshots = [
                {
                    "race_number": 3,
                    "published_result": {
                        "evaluation": {"winner_number": 1, "winner_prediction_rank": 1}
                    },
                },
                {
                    "race_number": 3,
                    "published_result": {
                        "evaluation": {"winner_number": 1, "winner_prediction_rank": 2}
                    },
                },
            ]
            for filename, snapshot in zip(("03.json", "99.json"), snapshots):
                with open(os.path.join(directory, filename), "w", encoding="utf-8") as f:
                    json.dump(snapshot, f)

            overall = aggregate_prediction_performance(root)["overall"]
            self.assertEqual(overall["evaluated_races"], 0)
            self.assertEqual(overall["top1_hits"], 0)
            self.assertEqual(overall["top3_hits"], 0)
            self.assertEqual(overall["top5_hits"], 0)


    def test_historical_performance_counts_unpredicted_winner_as_top_n_miss(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            snapshot = {
                "race_number": 2,
                "published_result": {
                    "evaluation": {
                        "winner_number": 9,
                        "winner_prediction_rank": None,
                    }
                },
            }
            with open(os.path.join(directory, "02.json"), "w", encoding="utf-8") as f:
                json.dump(snapshot, f)

            overall = aggregate_prediction_performance(root)["overall"]
            self.assertEqual(overall["evaluated_races"], 1)
            self.assertEqual(overall["top1_hits"], 0)
            self.assertEqual(overall["top3_hits"], 0)
            self.assertEqual(overall["top5_hits"], 0)


    def test_historical_performance_ignores_impossible_date_directory(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-02-30", "bursa")
            os.makedirs(directory)
            snapshot = {
                "race_number": 1,
                "published_result": {
                    "evaluation": {
                        "winner_number": 1,
                        "winner_prediction_rank": 1,
                    }
                },
            }
            with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as f:
                json.dump(snapshot, f)

            metrics = aggregate_prediction_performance(root)
            self.assertEqual(metrics["overall"]["evaluated_races"], 0)
            self.assertEqual(metrics["tracks"], {})


    def test_legacy_coupon_leg_uses_archive_filename_race_number(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            snapshot = {
                "published_result": {
                    "evaluation": {"winner_number": 1}
                },
                "sixfold_legs": [{
                    "coupon_number": 1,
                    "start_number": 3,
                    "selected_numbers": [1],
                }],
            }
            with open(os.path.join(directory, "03.json"), "w", encoding="utf-8") as f:
                json.dump(snapshot, f)

            result = aggregate_sixfold_coupon_results(
                "bursa",
                datetime(2026, 12, 23, tzinfo=timezone.utc),
                root=root,
                prediction_date="2026-12-23",
            )
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["evaluated_legs"], 1)
            self.assertEqual(result[0]["legs"][0]["race_number"], 3)


    def test_legacy_archive_filename_identity_is_used_for_raw_result_validation(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            snapshot = {
                # Deliberately omit race_number: 03.json is the legacy identity.
                "horses": [
                    {"number": 1, "name": "Winner", "score": 90},
                    {"number": 2, "name": "Runner", "score": 80},
                ],
                "sixfold_legs": [{
                    "coupon_number": 1,
                    "start_number": 3,
                    "selected_numbers": [1],
                }],
            }
            finish_order = [
                {"position": 1, "number": 1, "name": "Winner"},
                {"position": 2, "number": 2, "name": "Runner"},
            ]
            evaluation = evaluate_prediction_snapshot(
                snapshot, finish_order, archive_race_number=3
            )
            snapshot["published_result"] = {
                "finish_order": finish_order,
                "evaluation": evaluation,
            }
            with open(os.path.join(directory, "03.json"), "w", encoding="utf-8") as f:
                json.dump(snapshot, f)

            performance = aggregate_prediction_performance(root)["overall"]
            self.assertEqual(performance["evaluated_races"], 1)
            self.assertEqual(performance["sixfold_leg_sample"], 1)
            self.assertEqual(performance["sixfold_leg_hits"], 1)

            coupons = aggregate_sixfold_coupon_results(
                "bursa",
                datetime(2026, 12, 23, tzinfo=timezone.utc),
                root=root,
                prediction_date="2026-12-23",
            )
            self.assertEqual(len(coupons), 1)
            self.assertEqual(coupons[0]["evaluated_legs"], 1)
            self.assertEqual(coupons[0]["hit_legs"], 1)

    def test_sixfold_aggregation_ignores_impossible_date(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-02-30", "bursa")
            os.makedirs(directory)
            snapshot = {
                "race_number": 1,
                "published_result": {
                    "evaluation": {"winner_number": 1}
                },
                "sixfold_legs": [{
                    "coupon_number": 1,
                    "start_number": 1,
                    "race_number": 1,
                    "selected_numbers": [1],
                }],
            }
            with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as f:
                json.dump(snapshot, f)

            result = aggregate_sixfold_coupon_results(
                "bursa",
                datetime(2026, 2, 28, tzinfo=timezone.utc),
                root=root,
                prediction_date="2026-02-30",
            )
            self.assertEqual(result, [])

    def test_historical_performance_ignores_unknown_track_directories(self):
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "unexpected-track")
            os.makedirs(directory)
            snapshot = {
                "race_number": 1,
                "published_result": {
                    "evaluation": {
                        "winner_number": 1,
                        "winner_prediction_rank": 1,
                    }
                },
                "horses": [{"number": 1, "score": 90}],
            }
            with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as file:
                json.dump(snapshot, file)
            result = aggregate_prediction_performance(root)
            self.assertEqual(result["overall"]["evaluated_races"], 0)
            self.assertEqual(result["tracks"], {})


if __name__ == "__main__":
    unittest.main()
