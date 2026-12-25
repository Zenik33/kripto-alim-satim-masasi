import json
import os
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timezone

from tjk_analiz import (
    TRACKS,
    archive_race_result,
    aggregate_sixfold_coupon_results,
    process_pending_archived_results,
)


class PendingArchiveIdentityTests(unittest.TestCase):
    def test_pending_scan_skips_snapshot_identity_mismatches(self):
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        track_slug = next(iter(TRACKS.values()))

        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-24", track_slug)
            os.makedirs(directory)

            mismatches = {
                "01.json": {
                    "race_number": True,
                    "track": track_slug,
                    "date": "2026-12-24",
                },
                "02.json": {
                    "race_number": 2,
                    "track": "different-track",
                    "date": "2026-12-24",
                },
                "03.json": {
                    "race_number": 3,
                    "track": track_slug,
                    "date": "2026-12-23",
                },
                "05.json": {
                    "race_number": None,
                    "track": track_slug,
                    "date": "2026-12-24",
                },
            }

            for filename, identity in mismatches.items():
                snapshot = {
                    **identity,
                    "scheduled_start": "2026-12-24T08:00:00+00:00",
                    "horses": [{"number": 1, "score": 90}],
                    "result_status": "pending",
                }
                with open(os.path.join(directory, filename), "w", encoding="utf-8") as file:
                    json.dump(snapshot, file)

            stats = process_pending_archived_results(
                now,
                root=root,
                lookback_days=7,
                max_checks=25,
                retention_days=7,
                return_stats=True,
            )

            self.assertEqual(stats["checked"], 0)
            self.assertEqual(stats["archived"], 0)
            self.assertEqual(stats["pending"], 0)

            for filename in mismatches:
                with open(os.path.join(directory, filename), encoding="utf-8") as file:
                    saved = json.load(file)
                self.assertNotIn("result_last_checked_at", saved)
                self.assertNotIn("published_result", saved)


    def test_legacy_snapshot_uses_validated_filename_race_number(self):
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        track_slug = next(iter(TRACKS.values()))

        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-24", track_slug)
            os.makedirs(directory)
            path = os.path.join(directory, "04.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump({
                    "scheduled_start": "2026-12-24T08:00:00+00:00",
                    "horses": [{"number": 1, "score": 90}],
                    "result_status": "pending",
                }, file)

            with patch("tjk_analiz.fetch_race_results", return_value=None) as fetch:
                stats = process_pending_archived_results(
                    now,
                    root=root,
                    lookback_days=7,
                    max_checks=25,
                    retention_days=7,
                    return_stats=True,
                )

            self.assertEqual(stats["checked"], 1)
            self.assertEqual(stats["archived"], 0)
            self.assertEqual(stats["pending"], 1)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(fetch.call_args.args[0], track_slug)
            self.assertEqual(fetch.call_args.args[2], 4)

            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual(saved["result_check_attempts"], 1)
            self.assertEqual(saved["result_status"], "pending")
            self.assertIn("result_last_checked_at", saved)



    def test_alternate_filename_uses_explicit_snapshot_race_number(self):
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        track_slug = next(iter(TRACKS.values()))

        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-24", track_slug)
            os.makedirs(directory)
            path = os.path.join(directory, "09.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump({
                    "race_number": 2,
                    "track": track_slug,
                    "date": "2026-12-24",
                    "scheduled_start": "2026-12-24T08:00:00+00:00",
                    "horses": [{"number": 1, "score": 90}],
                    "result_status": "pending",
                }, file)

            with patch("tjk_analiz.fetch_race_results", return_value=None) as fetch:
                stats = process_pending_archived_results(
                    now,
                    root=root,
                    lookback_days=7,
                    max_checks=25,
                    retention_days=7,
                    return_stats=True,
                )

            self.assertEqual(stats["checked"], 1)
            self.assertEqual(stats["pending"], 1)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(fetch.call_args.args[2], 2)

            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual(saved["result_check_attempts"], 1)

    def test_pending_archive_result_rejects_unknown_track_slug(self):
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as root:
            self.assertFalse(archive_race_result(
                "../outside",
                "24-aralik-2026",
                1,
                [{"number": 1, "position": 1}, {"number": 2, "position": 2}],
                now,
                root=root,
                prediction_date="2026-12-24",
            ))
            self.assertEqual(os.listdir(root), [])

    def test_sixfold_aggregator_rejects_unknown_track_slug(self):
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as root:
            outside = os.path.join(root, "2026-12-24", "unexpected")
            os.makedirs(outside)
            with open(os.path.join(outside, "01.json"), "w", encoding="utf-8") as file:
                json.dump({}, file)
            self.assertEqual(
                aggregate_sixfold_coupon_results(
                    "../unexpected",
                    now,
                    root=root,
                    prediction_date="2026-12-24",
                ),
                [],
            )
            self.assertEqual(os.listdir(outside), ["01.json"])


class SixfoldArchiveIdentityTests(unittest.TestCase):
    def _snapshot(self, race_number_marker=True):
        snapshot = {
            "date": "2026-12-24",
            "track": next(iter(TRACKS.values())),
            "published_result": {
                "evaluation": {"winner_number": 3},
            },
            "sixfold_legs": [{
                "coupon_number": 1,
                "start_number": 1,
                "race_number": 1,
                "selected_numbers": [3, 4],
            }],
        }
        if race_number_marker != "missing":
            snapshot["race_number"] = race_number_marker
        return snapshot

    def test_aggregator_rejects_invalid_explicit_snapshot_race_numbers(self):
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        track_slug = next(iter(TRACKS.values()))
        invalid_values = [True, False, 0, -1, 1.5, "1", None]

        for invalid_value in invalid_values:
            with self.subTest(race_number=repr(invalid_value)):
                with tempfile.TemporaryDirectory() as root:
                    directory = os.path.join(root, "2026-12-24", track_slug)
                    os.makedirs(directory)
                    snapshot = self._snapshot(invalid_value)
                    with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as file:
                        json.dump(snapshot, file)

                    summaries = aggregate_sixfold_coupon_results(
                        track_slug,
                        now,
                        root=root,
                        prediction_date=now.date(),
                    )
                    self.assertEqual(summaries, [])

    def test_aggregator_uses_filename_only_when_race_number_is_absent(self):
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        track_slug = next(iter(TRACKS.values()))

        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-24", track_slug)
            os.makedirs(directory)
            legacy = self._snapshot(race_number_marker="missing")
            legacy["sixfold_legs"][0]["race_number"] = 1
            with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as file:
                json.dump(legacy, file)

            alternate = self._snapshot(2)
            alternate["sixfold_legs"][0]["race_number"] = 2
            with open(os.path.join(directory, "09.json"), "w", encoding="utf-8") as file:
                json.dump(alternate, file)

            summaries = aggregate_sixfold_coupon_results(
                track_slug,
                now,
                root=root,
                prediction_date=now.date(),
            )

            # Aynı kupon/başlangıç için iki farklı koşu kaydı bir araya gelir.
            self.assertEqual(len(summaries), 1)
            self.assertEqual(summaries[0]["evaluated_legs"], 2)
            self.assertEqual(
                [leg["race_number"] for leg in summaries[0]["legs"]],
                [1, 2],
            )



if __name__ == "__main__":
    unittest.main()
