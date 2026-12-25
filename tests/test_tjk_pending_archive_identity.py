import json
import os
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timezone

from tjk_analiz import TRACKS, process_pending_archived_results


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



if __name__ == "__main__":
    unittest.main()
