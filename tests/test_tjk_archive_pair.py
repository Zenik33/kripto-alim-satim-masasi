import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from tjk_analiz import (
    archive_pre_race_predictions,
    select_archived_ordered_pair,
)


class ArchivedOrderedPairTests(unittest.TestCase):
    @staticmethod
    def horse(number, name, score):
        return {
            "number": number,
            "name": name,
            "score": score,
            "hp": 80,
            "form": [1, 2, 3],
            "data_confidence": 100.0,
            "reliability": 90.0,
        }

    def build_races(self):
        return [
            {
                "number": 1,
                "time": "14:00",
                "track": "TEST",
                "horses": [
                    self.horse(1, "FIRST_RACE_FIRST", 75.0),
                    self.horse(2, "FIRST_RACE_SECOND", 72.0),
                    self.horse(3, "FIRST_RACE_ALT", 69.0),
                ],
            },
            {
                "number": 5,
                "time": "14:30",
                "track": "TEST",
                "horses": [
                    self.horse(4, "BEST_RACE_FIRST", 90.0),
                    self.horse(5, "BEST_RACE_SECOND", 88.0),
                    self.horse(6, "BEST_RACE_ALT", 82.0),
                ],
            },
        ]

    def test_archive_uses_strongest_pair_across_all_races(self):
        races = self.build_races()
        pair = select_archived_ordered_pair(races)

        self.assertIsNotNone(pair)
        self.assertEqual(pair["race"]["number"], 5)
        self.assertEqual(pair["first"]["name"], "BEST_RACE_FIRST")
        self.assertEqual(pair["second"]["name"], "BEST_RACE_SECOND")
        self.assertEqual(pair["alternative"]["name"], "BEST_RACE_ALT")

    def test_archive_ignores_malformed_ordered_pair(self):
        races = self.build_races()
        now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as root:
            archived = archive_pre_race_predictions(
                "test", races, [], {"race": {"number": 5}}, now, root=root
            )
            self.assertEqual(archived, 2)
            path = os.path.join(root, "2026-12-23", "test", "05.json")
            with open(path, "r", encoding="utf-8") as file:
                snapshot = json.load(file)
        self.assertIsNone(snapshot["ordered_pair"])

    def test_archive_skips_malformed_race_entries_and_invalid_collections(self):
        now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as root:
            archived = archive_pre_race_predictions(
                "test", [None, "broken", {"number": True}], 17, None,
                now, root=root,
            )
            self.assertEqual(archived, 0)
            self.assertFalse(os.path.exists(os.path.join(root, "2026-12-23")))

    def test_archived_snapshot_persists_the_same_global_pair(self):
        races = self.build_races()
        pair = select_archived_ordered_pair(races)
        now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)

        with tempfile.TemporaryDirectory() as root:
            archived = archive_pre_race_predictions(
                "test",
                races,
                [],
                pair,
                now,
                root=root,
            )
            self.assertEqual(archived, 2)

            path = os.path.join(root, "2026-12-23", "test", "05.json")
            with open(path, "r", encoding="utf-8") as file:
                snapshot = json.load(file)

            first_race_path = os.path.join(
                root, "2026-12-23", "test", "01.json"
            )
            with open(first_race_path, "r", encoding="utf-8") as file:
                first_snapshot = json.load(file)

        self.assertEqual(
            snapshot["ordered_pair"],
            {"first": 4, "second": 5, "alternative": 6},
        )
        self.assertIsNone(first_snapshot["ordered_pair"])


if __name__ == "__main__":
    unittest.main()
