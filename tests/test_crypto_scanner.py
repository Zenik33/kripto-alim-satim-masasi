import math
import unittest
from unittest.mock import MagicMock, patch

import scanner


class CryptoScannerTests(unittest.TestCase):
    def test_load_state_preserves_and_backs_up_corrupt_original(self):
        import os
        import tempfile
        from datetime import datetime, timezone

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "paper_state.json")
            original = '{"cash": 100, broken'
            with open(path, "w", encoding="utf-8") as file:
                file.write(original)

            fixed_now = datetime(2026, 12, 24, 20, 0, tzinfo=timezone.utc)
            with patch.object(scanner, "STATE_FILE", path), patch.object(
                scanner, "now_utc", return_value=fixed_now
            ):
                with self.assertRaisesRegex(RuntimeError, "Yeni portfoy olusturulmadi"):
                    scanner.load_state()

            with open(path, encoding="utf-8") as file:
                self.assertEqual(file.read(), original)
            backup = path + ".corrupt.20261224T200000Z"
            self.assertTrue(os.path.exists(backup))
            with open(backup, encoding="utf-8") as file:
                self.assertEqual(file.read(), original)

    def test_save_state_replace_failure_keeps_original_state_file(self):
        import json
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "paper_state.json")
            original = '{"preserve": "existing"}'
            with open(path, "w", encoding="utf-8") as file:
                file.write(original)

            state = scanner.default_state()
            with patch.object(scanner, "STATE_FILE", path), patch(
                "scanner.os.replace", side_effect=OSError("simulated replace failure")
            ):
                with self.assertRaisesRegex(OSError, "simulated replace failure"):
                    scanner.save_state(state)

            with open(path, encoding="utf-8") as file:
                self.assertEqual(file.read(), original)
            temporary = path + ".tmp"
            self.assertTrue(os.path.exists(temporary))
            with open(temporary, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual(saved["cash"], scanner.STARTING_BALANCE)

    def _paper_position_state(self, stop=95.0, target=120.0, highest=100.0, last_managed=None):
        state = scanner.default_state()
        position = {
            "symbol": "TESTUSDT",
            "entry_price": 100.0,
            "quantity": 0.004,
            "cost": 20.0,
            "stop": stop,
            "target": target,
            "highest_price": highest,
            "opened": "2026-12-23T12:00:00+00:00",
        }
        if last_managed is not None:
            position["last_managed_candle_time"] = last_managed
        state["positions"]["TESTUSDT"] = position
        return state

    def _paper_candle(self, candle_time, open_price, high, low, close):
        return {
            "time": candle_time,
            "open": float(open_price),
            "high": float(high),
            "low": float(low),
            "close": float(close),
            "volume": 1000.0,
        }

    def _run_paper_manage(self, state, candle, close_result=True):
        now_ms = candle["time"] + scanner.PAPER_EXIT_INTERVAL_MS + 1000
        with patch.object(
            scanner, "get_klines_since", return_value=[candle]
        ), patch.object(
            scanner, "close_position", return_value=close_result
        ) as close, patch.object(
            scanner, "save_state"
        ), patch.object(
            scanner.time, "time", return_value=now_ms / 1000
        ):
            changed = scanner.manage_positions(state, 50.0)
        return changed, close

    def test_manage_positions_does_not_mutate_position_when_close_is_rejected(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=99.0,
            highest=105.0,
            last_managed=candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candle = self._paper_candle(candle_time, 100, 101, 98, 100)
        before = repr(state)

        changed, close = self._run_paper_manage(state, candle, close_result=False)

        self.assertFalse(changed)
        self.assertEqual(repr(state), before)
        close.assert_called_once_with(state, "TESTUSDT", 99.0, "STOP", 50.0)

    def test_manage_positions_closes_intrabar_stop_even_when_close_recovers(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=95.0,
            last_managed=candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candle = self._paper_candle(candle_time, 100, 108, 94, 104)

        changed, close = self._run_paper_manage(state, candle)

        self.assertTrue(changed)
        close.assert_called_once_with(state, "TESTUSDT", 95.0, "STOP", 50.0)

    def test_manage_positions_fills_intrabar_target_at_target_price(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=95.0,
            target=110.0,
            last_managed=candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candle = self._paper_candle(candle_time, 100, 112, 98, 104)

        changed, close = self._run_paper_manage(state, candle)

        self.assertTrue(changed)
        close.assert_called_once_with(state, "TESTUSDT", 110.0, "HEDEF", 50.0)

    def test_manage_positions_resolves_same_candle_stop_and_target_pessimistically(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=95.0,
            target=110.0,
            last_managed=candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candle = self._paper_candle(candle_time, 100, 112, 94, 105)

        changed, close = self._run_paper_manage(state, candle)

        self.assertTrue(changed)
        close.assert_called_once_with(state, "TESTUSDT", 95.0, "STOP", 50.0)

    def test_manage_positions_uses_gap_open_below_stop_as_fill_price(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=95.0,
            last_managed=candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candle = self._paper_candle(candle_time, 93, 96, 92, 94)

        changed, close = self._run_paper_manage(state, candle)

        self.assertTrue(changed)
        close.assert_called_once_with(state, "TESTUSDT", 93.0, "STOP", 50.0)

    def test_manage_positions_updates_trailing_stop_from_closed_candle_high(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=95.0,
            highest=100.0,
            last_managed=candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candle = self._paper_candle(candle_time, 103, 104, 102.5, 103.5)

        changed, close = self._run_paper_manage(state, candle)

        self.assertTrue(changed)
        close.assert_not_called()
        position = state["positions"]["TESTUSDT"]
        self.assertEqual(position["highest_price"], 104.0)
        self.assertAlmostEqual(position["stop"], 101.92)
        self.assertEqual(position["stop_type"], "TRAILING_STOP")
        self.assertEqual(position["last_managed_candle_time"], candle_time)

    def test_manage_positions_does_not_mutate_trailing_state_when_close_is_rejected(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=95.0,
            highest=100.0,
            last_managed=candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candle = self._paper_candle(candle_time, 103, 104, 101.5, 102)
        before = repr(state)

        changed, close = self._run_paper_manage(
            state,
            candle,
            close_result=False,
        )

        self.assertFalse(changed)
        self.assertEqual(repr(state), before)
        close.assert_called_once_with(
            state, "TESTUSDT", 101.92, "TRAILING_STOP", 50.0
        )

    def test_manage_positions_closes_new_trailing_stop_hit_inside_same_candle(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=95.0,
            highest=100.0,
            last_managed=candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candle = self._paper_candle(candle_time, 103, 104, 101.5, 102)

        changed, close = self._run_paper_manage(state, candle)

        self.assertTrue(changed)
        close.assert_called_once_with(
            state, "TESTUSDT", 101.92, "TRAILING_STOP", 50.0
        )

    def test_manage_positions_backfills_multiple_closed_candles_in_order(self):
        first_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=95.0,
            highest=100.0,
            last_managed=first_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candles = [
            self._paper_candle(first_time, 103, 104, 102.5, 103.5),
            self._paper_candle(
                first_time + scanner.PAPER_EXIT_INTERVAL_MS,
                103, 105, 101.0, 102,
            ),
        ]
        now_ms = candles[-1]["time"] + scanner.PAPER_EXIT_INTERVAL_MS + 1000
        with patch.object(
            scanner, "get_klines_since", return_value=candles
        ), patch.object(
            scanner, "close_position", return_value=True
        ) as close, patch.object(
            scanner, "save_state"
        ), patch.object(
            scanner.time, "time", return_value=now_ms / 1000
        ):
            changed = scanner.manage_positions(state, 50.0)

        self.assertTrue(changed)
        close.assert_called_once_with(
            state, "TESTUSDT", 101.92, "TRAILING_STOP", 50.0
        )

    def test_manage_positions_persists_warning_for_price_anomaly(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            last_managed=candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candle = self._paper_candle(candle_time, 100, 2500, 99, 100)

        changed, close = self._run_paper_manage(state, candle)

        self.assertTrue(changed)
        close.assert_not_called()
        self.assertIn(
            "fiyat anomalisi",
            state["positions"]["TESTUSDT"]["management_warning"],
        )
        self.assertEqual(
            state["positions"]["TESTUSDT"]["last_managed_candle_time"],
            candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )

    def test_manage_positions_persists_warning_when_candle_fetch_fails(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            last_managed=candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        now_ms = candle_time + scanner.PAPER_EXIT_INTERVAL_MS + 1000
        with patch.object(
            scanner,
            "get_klines_since",
            side_effect=RuntimeError("HTTP 400"),
        ), patch.object(
            scanner, "close_position"
        ) as close, patch.object(
            scanner, "save_state"
        ), patch.object(
            scanner.time, "time", return_value=now_ms / 1000
        ):
            changed = scanner.manage_positions(state, 50.0)

        self.assertTrue(changed)
        close.assert_not_called()
        self.assertIn(
            "mum verisi dogrulanamadi",
            state["positions"]["TESTUSDT"]["management_warning"],
        )

    def test_manage_positions_persists_warning_for_sparse_candle_history(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=95.0,
            last_managed=candle_time - 2 * scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candle = self._paper_candle(candle_time, 100, 101, 99, 100)

        changed, close = self._run_paper_manage(state, candle)

        self.assertTrue(changed)
        close.assert_not_called()
        position = state["positions"]["TESTUSDT"]
        self.assertIn("zaman boslugu", position["management_warning"])
        self.assertEqual(position["last_managed_candle_time"], candle_time)

    def test_manage_positions_skips_stale_candle_history(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=95.0,
            last_managed=candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        candle = self._paper_candle(candle_time, 100, 108, 94, 104)
        before = repr(state)
        now_ms = candle_time + 3 * scanner.PAPER_EXIT_INTERVAL_MS + 1000

        with patch.object(
            scanner, "get_klines_since", return_value=[candle]
        ), patch.object(
            scanner, "close_position"
        ) as close, patch.object(
            scanner, "save_state"
        ), patch.object(
            scanner.time, "time", return_value=now_ms / 1000
        ):
            changed = scanner.manage_positions(state, 50.0)

        self.assertTrue(changed)
        close.assert_not_called()
        position = state["positions"]["TESTUSDT"]
        self.assertIn("guncel degil", position["management_warning"])
        self.assertEqual(
            position["last_managed_candle_time"],
            candle_time - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        self.assertNotEqual(repr(state), before)

    def test_manage_positions_does_not_reprocess_a_managed_candle(self):
        candle_time = (
            1_800_000_000_000 // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        state = self._paper_position_state(
            stop=95.0,
            last_managed=candle_time,
        )
        candle = self._paper_candle(candle_time, 100, 108, 94, 104)
        before = repr(state)

        changed, close = self._run_paper_manage(state, candle)

        self.assertFalse(changed)
        close.assert_not_called()
        self.assertEqual(repr(state), before)

    def test_initial_last_managed_candle_time_skips_only_partial_open_candle(self):
        exact = "2026-12-25T12:00:00+00:00"
        partial = "2026-12-25T12:07:30+00:00"
        exact_ms = int(
            scanner.datetime.fromisoformat(exact).timestamp() * 1000
        )
        partial_ms = int(
            scanner.datetime.fromisoformat(partial).timestamp() * 1000
        )
        exact_bucket = (
            exact_ms // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS
        partial_bucket = (
            partial_ms // scanner.PAPER_EXIT_INTERVAL_MS
        ) * scanner.PAPER_EXIT_INTERVAL_MS

        self.assertEqual(
            scanner.initial_last_managed_candle_time(exact),
            exact_bucket - scanner.PAPER_EXIT_INTERVAL_MS,
        )
        self.assertEqual(
            scanner.initial_last_managed_candle_time(partial),
            partial_bucket,
        )
        self.assertIsNone(scanner.initial_last_managed_candle_time("invalid"))

    def test_get_klines_passes_start_time_to_binance(self):
        with patch("scanner.api_get", return_value=[]) as api, patch(
            "scanner.time.time", return_value=10.0
        ):
            candles = scanner.get_klines(
                "TESTUSDT",
                "15m",
                limit=10,
                start_time=123456,
            )

        self.assertEqual(candles, [])
        api.assert_called_once_with(
            "/api/v3/klines",
            {
                "symbol": "TESTUSDT",
                "interval": "15m",
                "limit": 10,
                "startTime": 123456,
            },
        )

    def test_get_klines_since_paginates_without_overlapping_candles(self):
        start = 1_800_000_000_000
        first_page = [
            {
                "time": start + index * scanner.PAPER_EXIT_INTERVAL_MS,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 10.0,
            }
            for index in range(scanner.PAPER_EXIT_CANDLE_LIMIT)
        ]
        second_candle = {
            "time": first_page[-1]["time"] + scanner.PAPER_EXIT_INTERVAL_MS,
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "volume": 10.0,
        }
        with patch.object(
            scanner,
            "get_klines",
            side_effect=[first_page, [second_candle]],
        ) as get:
            candles = scanner.get_klines_since(
                "TESTUSDT",
                "15m",
                start,
                max_pages=2,
            )

        self.assertEqual(len(candles), scanner.PAPER_EXIT_CANDLE_LIMIT + 1)
        self.assertEqual(
            get.call_args_list[1].kwargs["start_time"],
            second_candle["time"],
        )

    def test_get_klines_since_rejects_page_before_requested_cursor(self):
        with patch.object(
            scanner,
            "get_klines",
            return_value=[{
                "time": 1000,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 10.0,
            }],
        ):
            with self.assertRaisesRegex(ValueError, "baslangictan once"):
                scanner.get_klines_since("TESTUSDT", "15m", 2000)

    def test_get_klines_since_returns_sparse_candles_for_gap_warning(self):
        start = 1_800_000_000_000
        page = [
            {
                "time": start,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 10.0,
            },
            {
                "time": start + 2 * scanner.PAPER_EXIT_INTERVAL_MS,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 10.0,
            },
        ]
        with patch.object(scanner, "get_klines", return_value=page):
            candles = scanner.get_klines_since("TESTUSDT", "15m", start)

        self.assertEqual([item["time"] for item in candles], [
            start,
            start + 2 * scanner.PAPER_EXIT_INTERVAL_MS,
        ])

    def test_get_klines_since_rejects_invalid_start_time(self):
        for value in (True, False, -1, "123"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    scanner.get_klines_since("TESTUSDT", "15m", value)

    def test_get_klines_uses_only_closed_and_valid_candles(self):
        rows = [
            [1000, "10", "12", "9", "11", "100", 1999],
            [2000, "11", "13", "10", "12", "120", 2999],
            [9000, "12", "14", "11", "13", "80", 11000],
        ]
        with patch("scanner.api_get", return_value=rows), patch(
            "scanner.time.time", return_value=10.0
        ):
            candles = scanner.get_klines("TESTUSDT", "1h")

        self.assertEqual(len(candles), 2)
        self.assertEqual([item["time"] for item in candles], [1000, 2000])
        self.assertEqual(candles[-1]["close"], 12.0)

    def test_get_klines_rejects_inconsistent_ohlc(self):
        rows = [[1000, "10", "9", "8", "11", "100", 1999]]
        with patch("scanner.api_get", return_value=rows), patch(
            "scanner.time.time", return_value=10.0
        ):
            with self.assertRaisesRegex(ValueError, "OHLC tutarsiz"):
                scanner.get_klines("TESTUSDT", "1h")

    def test_get_klines_rejects_negative_volume_and_non_finite_prices(self):
        invalid_rows = [
            [1000, "10", "12", "9", "11", "-1", 1999],
            [1000, "10", "Infinity", "9", "11", "100", 1999],
            [1000, "10", "12", "9", "NaN", "100", 1999],
        ]
        for row in invalid_rows:
            with self.subTest(row=row):
                with patch("scanner.api_get", return_value=[row]), patch(
                    "scanner.time.time", return_value=10.0
                ):
                    with self.assertRaises(ValueError):
                        scanner.get_klines("TESTUSDT", "1h")

    def test_get_klines_rejects_boolean_and_fractional_timestamps(self):
        invalid_rows = [
            [True, "10", "12", "9", "11", "100", 1999],
            [1000, "10", "12", "9", "11", "100", False],
            [1000.5, "10", "12", "9", "11", "100", 1999],
            [1000, "10", "12", "9", "11", "100", "1999.5"],
        ]
        for row in invalid_rows:
            with self.subTest(row=row):
                with patch("scanner.api_get", return_value=[row]), patch(
                    "scanner.time.time", return_value=10.0
                ):
                    with self.assertRaises(ValueError):
                        scanner.get_klines("TESTUSDT", "1h")

    def test_get_klines_rejects_duplicate_or_out_of_order_timestamps(self):
        rows = [
            [2000, "10", "12", "9", "11", "100", 2999],
            [1000, "11", "13", "10", "12", "120", 1999],
        ]
        with patch("scanner.api_get", return_value=rows), patch(
            "scanner.time.time", return_value=10.0
        ):
            with self.assertRaisesRegex(ValueError, "sirali ve benzersiz"):
                scanner.get_klines("TESTUSDT", "1h")

    def test_normalize_state_rejects_invalid_position_symbol_keys(self):
        for symbol in ("BTCUSDC", "USDCUSDT", "BTCUPUSDT", "BTC/USDT", "USDT"):
            with self.subTest(symbol=symbol):
                state = scanner.default_state()
                state["positions"][symbol] = {
                    "quantity": 0.1, "cost": 10.0, "entry_price": 100.0,
                }
                with self.assertRaises(ValueError):
                    scanner.normalize_state(state)

    def test_normalize_state_rejects_position_symbol_identity_mismatch(self):
        state = scanner.default_state()
        state["positions"]["BTCUSDT"] = {
            "symbol": "ETHUSDT",
            "quantity": 0.1, "cost": 10.0, "entry_price": 100.0,
        }
        with self.assertRaisesRegex(ValueError, "kimligi uyusmuyor"):
            scanner.normalize_state(state)

    def test_normalize_state_rejects_invalid_strategy_version(self):
        state = scanner.default_state()
        state["positions"]["TESTUSDT"] = {
            "symbol": "TESTUSDT",
            "quantity": 0.1,
            "cost": 10.0,
            "entry_price": 100.0,
            "stop": 90.0,
            "target": 120.0,
            "highest_price": 100.0,
            "strategy_version": ["9", "12"],
        }
        with self.assertRaises(ValueError):
            scanner.normalize_state(state)

    def test_normalize_state_rejects_invalid_stop_type(self):
        state = scanner.default_state()
        state["positions"]["TESTUSDT"] = {
            "symbol": "TESTUSDT",
            "quantity": 0.1,
            "cost": 10.0,
            "entry_price": 100.0,
            "stop": 90.0,
            "target": 120.0,
            "highest_price": 100.0,
            "stop_type": "UNKNOWN",
        }
        with self.assertRaises(ValueError):
            scanner.normalize_state(state)

    def test_normalize_state_rejects_invalid_position_management_warning(self):
        state = scanner.default_state()
        state["positions"]["TESTUSDT"] = {
            "symbol": "TESTUSDT",
            "quantity": 0.1,
            "cost": 10.0,
            "entry_price": 100.0,
            "stop": 90.0,
            "target": 120.0,
            "highest_price": 100.0,
            "management_warning": ["not", "text"],
        }
        with self.assertRaises(ValueError):
            scanner.normalize_state(state)

    def test_normalize_state_rejects_invalid_candle_checkpoint(self):
        for value in (True, False, -1, 1.5, "123"):
            with self.subTest(value=value):
                state = scanner.default_state()
                state["positions"]["TESTUSDT"] = {
                    "symbol": "TESTUSDT",
                    "quantity": 0.1,
                    "cost": 10.0,
                    "entry_price": 100.0,
                    "stop": 90.0,
                    "target": 120.0,
                    "highest_price": 100.0,
                    "last_managed_candle_time": value,
                }
                with self.assertRaises(ValueError):
                    scanner.normalize_state(state)

    def test_normalize_state_rejects_non_positive_position_management_prices(self):
        for field in ("stop", "target", "highest_price"):
            with self.subTest(field=field):
                state = scanner.default_state()
                state["positions"]["TESTUSDT"] = {
                    "quantity": 0.1,
                    "cost": 10.0,
                    "entry_price": 100.0,
                    "stop": 90.0,
                    "target": 120.0,
                    "highest_price": 100.0,
                }
                state["positions"]["TESTUSDT"][field] = 0.0
                with self.assertRaises(ValueError):
                    scanner.normalize_state(state)

    def test_position_price_guard_rejects_boolean_and_non_finite_values(self):
        position = {"entry_price": 100.0}
        for bad_price in (True, False, "NaN", "Infinity", "0", "-1"):
            with self.subTest(price=bad_price):
                safe, _ = scanner.check_position_price(position, bad_price)
                self.assertFalse(safe)

        for bad_entry in (True, False, "NaN", "Infinity", "0", "-1"):
            with self.subTest(entry=bad_entry):
                safe, _ = scanner.check_position_price({"entry_price": bad_entry}, 100.0)
                self.assertFalse(safe)

    def test_position_price_guard_accepts_normal_market_price(self):
        safe, warning = scanner.check_position_price({"entry_price": 100.0}, 104.0)
        self.assertTrue(safe)
        self.assertEqual(warning, "")

    def test_current_price_rejects_boolean_non_finite_and_non_positive_values(self):
        for raw_price in (True, False, "NaN", "Infinity", "0", "-1"):
            with self.subTest(price=raw_price):
                with patch("scanner.api_get", return_value={"price": raw_price}):
                    with self.assertRaises(ValueError):
                        scanner.get_current_price("BTCUSDT")

    def test_current_price_accepts_valid_numeric_string(self):
        with patch("scanner.api_get", return_value={"price": "123.45"}):
            self.assertEqual(scanner.get_current_price("BTCUSDT"), 123.45)

    def test_usdttry_rate_rejects_boolean_non_finite_and_non_positive_values(self):
        for raw_rate in (True, False, "NaN", "Infinity", "0", "-1"):
            with self.subTest(rate=raw_rate):
                with patch("scanner.api_get", return_value={"price": raw_rate}):
                    with self.assertRaises((ValueError, RuntimeError)):
                        scanner.get_usdttry_rate()

    def test_market_price_endpoints_reject_non_object_api_responses(self):
        for response in (None, [], "bad", 123):
            with self.subTest(response=response):
                with patch("scanner.api_get", return_value=response):
                    with self.assertRaises(ValueError):
                        scanner.get_current_price("BTCUSDT")
                    with self.assertRaises(ValueError):
                        scanner.get_usdttry_rate()

    def test_exchange_info_rejects_malformed_response_shapes(self):
        for response in (None, [], {"symbols": None}, {"symbols": "bad"}):
            with self.subTest(response=response):
                with patch("scanner.api_get", return_value=response):
                    with self.assertRaises(ValueError):
                        scanner.get_exchange_symbols()

    def test_usdttry_rate_accepts_valid_numeric_string(self):
        with patch("scanner.api_get", return_value={"price": "51.38"}):
            self.assertEqual(scanner.get_usdttry_rate(), 51.38)

    def test_open_position_enforces_daily_and_accounting_locks(self):
        lock_mutations = [
            lambda state: state["daily"].update({"locked": True}),
            lambda state: state.update({"accounting_frozen": True}),
            lambda state: state["daily"].update({"locked": "false"}),
            lambda state: state.update({"daily": None}),
            lambda state: state.update({"accounting_frozen": None}),
        ]
        for mutate in lock_mutations:
            with self.subTest(mutate=mutate):
                state = scanner.default_state()
                mutate(state)
                before = repr(state)
                with patch.object(scanner, "get_current_price") as price_lookup:
                    self.assertFalse(scanner.open_position(
                        state,
                        {
                            "symbol": "TESTUSDT",
                            "price": 100.0,
                            "stop": 90.0,
                            "target": 120.0,
                            "score": 80.0,
                        },
                        50.0,
                        100.0,
                    ))
                self.assertEqual(repr(state), before)
                price_lookup.assert_not_called()

    def test_open_position_rejects_non_spot_quote_and_excluded_bases(self):
        for symbol in (
            "BTCUSDC",
            "USDCUSDT",
            "BTCUPUSDT",
            "ETHDOWNUSDT",
            "BTCBULLUSDT",
            "BTCBEARUSDT",
            "GOOGLBUSDT",  # Binance bStock: Spot'ta listeli olsa da kripto degil.
            "USDT",
            "BTC/USDT",
        ):
            with self.subTest(symbol=symbol):
                state = scanner.default_state()
                before = repr(state)
                with patch.object(scanner, "get_current_price") as price_lookup:
                    self.assertFalse(scanner.open_position(
                        state,
                        {
                            "symbol": symbol,
                            "price": 100.0,
                            "stop": 90.0,
                            "target": 120.0,
                            "score": 80.0,
                        },
                        50.0,
                        100.0,
                    ))
                self.assertEqual(repr(state), before)
                price_lookup.assert_not_called()

    def test_open_position_normalizes_symbol_case_before_storage(self):
        state = scanner.default_state()
        with patch.object(scanner, "get_current_price", return_value=101.0), patch(
            "scanner.timestamp", return_value="2026-12-25T00:00:00+00:00"
        ):
            opened = scanner.open_position(
                state,
                {
                    "symbol": "testusdt",
                    "price": 100.0,
                    "stop": 90.0,
                    "target": 120.0,
                    "score": 80.0,
                },
                50.0,
                100.0,
            )
        self.assertTrue(opened)
        self.assertIn("TESTUSDT", state["positions"])
        self.assertEqual(state["positions"]["TESTUSDT"]["stop_type"], "STOP")
        self.assertEqual(
            state["positions"]["TESTUSDT"]["strategy_version"],
            scanner.STRATEGY_VERSION,
        )
        self.assertEqual(
            state["positions"]["TESTUSDT"]["last_managed_candle_time"],
            scanner.initial_last_managed_candle_time(
                "2026-12-25T00:00:00+00:00"
            ),
        )

    def test_open_position_rejects_score_outside_valid_range_without_mutation(self):
        for score in (-0.01, 100.01):
            with self.subTest(score=score):
                state = scanner.default_state()
                before = repr(state)
                with patch.object(scanner, "get_current_price") as price_lookup:
                    self.assertFalse(scanner.open_position(
                        state,
                        {
                            "symbol": "TESTUSDT",
                            "price": 100.0,
                            "stop": 90.0,
                            "target": 120.0,
                            "score": score,
                        },
                        50.0,
                        100.0,
                    ))
                self.assertEqual(repr(state), before)
                price_lookup.assert_not_called()

    def test_open_position_rejects_invalid_numeric_inputs_without_mutation(self):
        invalid_cases = [
            {"price": float("nan"), "stop": 90.0, "target": 120.0, "score": 80},
            {"price": 100.0, "stop": float("inf"), "target": 120.0, "score": 80},
            {"price": 100.0, "stop": 90.0, "target": float("inf"), "score": 80},
            {"price": 100.0, "stop": 90.0, "target": 120.0, "score": True},
        ]
        for signal in invalid_cases:
            with self.subTest(signal=signal):
                state = scanner.default_state()
                before = repr(state)
                self.assertFalse(scanner.open_position(
                    state,
                    {"symbol": "TESTUSDT", **signal},
                    50.0,
                    100.0,
                ))
                self.assertEqual(repr(state), before)

        for rate, equity in [(float("nan"), 100.0), (50.0, float("inf"))]:
            state = scanner.default_state()
            before = repr(state)
            self.assertFalse(scanner.open_position(
                state,
                {"symbol": "TESTUSDT", "price": 100.0, "stop": 90.0,
                 "target": 120.0, "score": 80},
                rate,
                equity,
            ))
            self.assertEqual(repr(state), before)

    def test_close_position_rejects_non_finite_or_boolean_inputs_without_mutation(self):
        invalid_cases = [
            (float("nan"), 50.0, 0.004, 20.0),
            (100.0, float("inf"), 0.004, 20.0),
            (100.0, 50.0, float("nan"), 20.0),
            (100.0, 50.0, 0.004, float("inf")),
            (True, 50.0, 0.004, 20.0),
        ]

        for price, usdttry, quantity, cost in invalid_cases:
            with self.subTest(price=price, usdttry=usdttry, quantity=quantity, cost=cost):
                state = scanner.default_state()
                state["cash"] = 80.0
                state["positions"]["TESTUSDT"] = {
                    "symbol": "TESTUSDT",
                    "entry_price": 100.0,
                    "quantity": quantity,
                    "cost": cost,
                    "opened": "2026-12-23T12:00:00+00:00",
                }
                before = repr(state)
                self.assertFalse(
                    scanner.close_position(state, "TESTUSDT", price, "test", usdttry)
                )
                self.assertEqual(repr(state), before)

    def test_close_position_rejects_corrupt_accounting_state_without_mutation(self):
        cases = [
            ("entry_price", float("nan"), None),
            ("closed_trades", None, None),
            ("ledger", None, None),
            ("realized_pnl_total", float("inf"), None),
            ("realized_pnl_total", 1.7e308, 1e308),
        ]

        for field, value, exit_price in cases:
            with self.subTest(field=field, value=value, exit_price=exit_price):
                state = scanner.default_state()
                state["cash"] = 80.0
                state["positions"]["TESTUSDT"] = {
                    "symbol": "TESTUSDT",
                    "entry_price": 100.0,
                    "quantity": 0.004,
                    "cost": 20.0,
                    "opened": "2026-12-23T12:00:00+00:00",
                }
                if field == "entry_price":
                    state["positions"]["TESTUSDT"][field] = value
                else:
                    state[field] = value

                before = repr(state)
                price = exit_price if exit_price is not None else 100.0
                self.assertFalse(
                    scanner.close_position(state, "TESTUSDT", price, "test", 50.0)
                )
                self.assertEqual(repr(state), before)

    def test_legacy_accounting_audit_reconstructs_historical_adjustment(self):
        state = {
            "initial_balance": 100.0,
            "legacy_accounting_adjustment": -5.0201132052666715,
            "accounting_baseline": {
                "created": "2026-12-22T08:56:08+00:00",
                "cash": 91.26977045219581,
                "closed_trade_count": 29,
                "closed_trade_result": -3.7101163425375145,
            },
        }

        audit = scanner.legacy_accounting_audit(state)
        self.assertTrue(audit["available"])
        self.assertEqual(audit["closed_trade_count"], 29)
        self.assertAlmostEqual(audit["derived_adjustment"], -5.0201132052667)
        self.assertAlmostEqual(audit["difference"], 0.0, places=8)

    def test_legacy_accounting_audit_handles_missing_baseline(self):
        audit = scanner.legacy_accounting_audit({
            "legacy_accounting_adjustment": -5.02
        })
        self.assertFalse(audit["available"])
        self.assertAlmostEqual(audit["stored_adjustment"], -5.02)

    def test_strict_float_rejects_boolean_values(self):
        with self.assertRaises(ValueError):
            scanner.strict_float(True, "cash")
        with self.assertRaises(ValueError):
            scanner.strict_float(False, "quantity")

    def test_portfolio_snapshot_rejects_invalid_rates_and_prices(self):
        for rate in (float("nan"), float("inf"), True, 0):
            with self.subTest(rate=rate):
                state = scanner.default_state()
                state["positions"]["TESTUSDT"] = {
                    "symbol": "TESTUSDT",
                    "entry_price": 100.0,
                    "quantity": 0.004,
                    "cost": 20.0,
                }
                with patch("scanner.get_current_price", return_value=100.0):
                    with self.assertRaises(ValueError):
                        scanner.portfolio_snapshot(state, rate)

        for price in (float("nan"), float("inf"), True, 0, -1):
            with self.subTest(price=price):
                state = scanner.default_state()
                state["positions"]["TESTUSDT"] = {
                    "symbol": "TESTUSDT",
                    "entry_price": 100.0,
                    "quantity": 0.004,
                    "cost": 20.0,
                }
                with patch("scanner.get_current_price", return_value=price):
                    with self.assertRaises(ValueError):
                        scanner.portfolio_snapshot(state, 50.0)

    def test_portfolio_snapshot_rejects_overflow_without_returning_bad_equity(self):
        state = scanner.default_state()
        state["positions"]["TESTUSDT"] = {
            "symbol": "TESTUSDT",
            "entry_price": 100.0,
            "quantity": 1e308,
            "cost": 20.0,
        }

        with patch("scanner.get_current_price", return_value=100.0):
            with self.assertRaises(ValueError):
                scanner.portfolio_snapshot(state, 50.0)

    def test_reconcile_portfolio_rejects_non_finite_and_overflow_inputs(self):
        state = scanner.default_state()
        snapshot = {
            "cash": 100.0,
            "cost_basis": 0.0,
            "unrealized": 0.0,
            "equity": 100.0,
        }
        invalid_states = [
            {**state, "realized_pnl_total": float("nan")},
            {**state, "legacy_accounting_adjustment": float("inf")},
            {**state, "initial_balance": 1.7e308,
             "realized_pnl_total": 1.7e308},
        ]
        for invalid_state in invalid_states:
            with self.subTest(invalid_state=invalid_state):
                with self.assertRaises(ValueError):
                    scanner.reconcile_portfolio(invalid_state, snapshot)

        invalid_snapshots = [
            {**snapshot, "unrealized": float("nan")},
            {**snapshot, "equity": float("inf")},
            {**snapshot, "cash": True},
            {**snapshot, "cash": 1.7e308, "cost_basis": 1.7e308},
        ]
        for invalid_snapshot in invalid_snapshots:
            with self.subTest(invalid_snapshot=invalid_snapshot):
                with self.assertRaises(ValueError):
                    scanner.reconcile_portfolio(state, invalid_snapshot)

    def test_open_close_cycle_reconciles_fees_slippage_and_equity(self):
        state = scanner.default_state()
        signal = {
            "symbol": "TESTUSDT",
            "price": 100.0,
            "stop": 95.0,
            "target": 110.0,
            "score": 80.0,
        }

        with patch("scanner.timestamp", return_value="2026-12-23T12:00:00+00:00"), patch(
            "scanner.get_current_price", return_value=100.0
        ):
            self.assertTrue(scanner.open_position(state, signal, 50.0, 100.0))

        self.assertAlmostEqual(state["cash"], 80.0)
        self.assertEqual(state["positions"]["TESTUSDT"]["cost"], 20.0)
        self.assertLess(state["positions"]["TESTUSDT"]["quantity"], 0.004)
        self.assertEqual(state["ledger"][0]["strategy_version"], scanner.STRATEGY_VERSION)

        with patch("scanner.get_current_price", return_value=100.0):
            open_snapshot = scanner.portfolio_snapshot(state, 50.0)
        open_reconciliation = scanner.reconcile_portfolio(state, open_snapshot)
        self.assertTrue(open_reconciliation["ok"])
        self.assertAlmostEqual(open_reconciliation["difference"], 0.0, places=8)
        self.assertAlmostEqual(
            open_reconciliation["accounting_difference"], 0.0, places=8
        )

        with patch("scanner.timestamp", return_value="2026-12-23T13:00:00+00:00"):
            self.assertTrue(
                scanner.close_position(state, "TESTUSDT", 101.0, "test", 50.0)
            )

        self.assertNotIn("TESTUSDT", state["positions"])
        self.assertEqual(len(state["closed_trades"]), 1)
        trade = state["closed_trades"][0]
        self.assertEqual(trade["strategy_version"], scanner.STRATEGY_VERSION)
        self.assertEqual(state["ledger"][-1]["strategy_version"], scanner.STRATEGY_VERSION)
        self.assertAlmostEqual(
            trade["net_pnl"], trade["proceeds"] - trade["cost"], places=10
        )
        self.assertAlmostEqual(state["realized_pnl_total"], trade["net_pnl"])
        self.assertAlmostEqual(state["cash"], 80.0 + trade["proceeds"])

        closed_snapshot = scanner.portfolio_snapshot(state, 50.0)
        closed_reconciliation = scanner.reconcile_portfolio(state, closed_snapshot)
        self.assertTrue(closed_reconciliation["ok"])
        self.assertAlmostEqual(
            closed_snapshot["equity"],
            100.0 + state["realized_pnl_total"],
            places=8,
        )

    def test_performance_statistics_separates_strategy_versions(self):
        state = scanner.default_state()
        state["closed_trades"] = [
            {"net_pnl": 1.0, "strategy_version": scanner.STRATEGY_VERSION},
            {"net_pnl": -0.5, "strategy_version": scanner.STRATEGY_VERSION},
            {"net_pnl": 0.2},
        ]
        state["realized_pnl_total"] = 0.7

        stats = scanner.performance_statistics(state)

        current = stats["by_version"][scanner.STRATEGY_VERSION]
        legacy = stats["by_version"]["legacy_unversioned"]
        self.assertEqual(current["total"], 2)
        self.assertEqual(current["wins"], 1)
        self.assertEqual(current["losses"], 1)
        self.assertEqual(current["net"], 0.5)
        self.assertEqual(current["profit_factor"], 2.0)
        self.assertEqual(legacy["total"], 1)
        self.assertEqual(legacy["net"], 0.2)

    def test_performance_statistics_counts_candle_data_warning_trades(self):
        state = scanner.default_state()
        state["closed_trades"] = [
            {"net_pnl": 1.0, "execution_warning": "mum boslugu"},
            {"net_pnl": -0.5, "execution_warning": ""},
            {"net_pnl": 0.2},
        ]
        state["realized_pnl_total"] = 0.7

        stats = scanner.performance_statistics(state)

        self.assertEqual(stats["execution_warning_trades"], 1)

    def test_close_position_preserves_execution_data_warning(self):
        state = scanner.default_state()
        state["cash"] = 80.0
        state["positions"]["TESTUSDT"] = {
            "symbol": "TESTUSDT",
            "entry_price": 100.0,
            "quantity": 0.004,
            "cost": 20.0,
            "opened": "2026-12-23T12:00:00+00:00",
            "management_warning": "15m mum verisinde 1 mumluk zaman boslugu.",
            "strategy_version": scanner.STRATEGY_VERSION,
        }
        with patch("scanner.timestamp", return_value="2026-12-23T13:00:00+00:00"):
            self.assertTrue(
                scanner.close_position(state, "TESTUSDT", 101.0, "STOP", 50.0)
            )
        self.assertEqual(
            state["closed_trades"][0]["execution_warning"],
            "15m mum verisinde 1 mumluk zaman boslugu.",
        )
        self.assertEqual(state["closed_trades"][0]["strategy_version"], scanner.STRATEGY_VERSION)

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

    def test_daily_state_rejects_invalid_equity_without_mutation(self):
        invalid_equities = [float("nan"), float("inf"), True, 0, -1]
        for equity in invalid_equities:
            with self.subTest(equity=equity):
                state = {
                    "daily": {
                        "date": "2026-12-23",
                        "start_equity": 100.0,
                        "locked": True,
                        "istanbul_date_migrated": True,
                    }
                }
                before = repr(state)
                with self.assertRaises(ValueError):
                    scanner.update_daily_state(state, equity)
                self.assertEqual(repr(state), before)

        state = {
            "daily": {
                "date": "2026-12-23",
                "start_equity": 1e-308,
                "locked": True,
                "istanbul_date_migrated": True,
            }
        }
        before = repr(state)
        # Keep this overflow case on the same logical day; otherwise a
        # real midnight rollover correctly resets the daily baseline.
        with patch.object(scanner, "local_date", return_value="2026-12-23"):
            with self.assertRaises(ValueError):
                scanner.update_daily_state(state, 1.7e308)
        self.assertEqual(repr(state), before)

    def test_istanbul_date_migration_preserves_existing_daily_lock(self):
        state = {
            "daily": {
                "date": "2026-12-22",
                "start_equity": 100.0,
                "locked": True,
            }
        }

        with patch("scanner.local_date", return_value="2026-12-23"):
            change = scanner.update_daily_state(state, 90.0)

        self.assertEqual(state["daily"]["date"], "2026-12-23")
        self.assertTrue(state["daily"]["istanbul_date_migrated"])
        self.assertTrue(state["daily"]["locked"])
        self.assertEqual(state["daily"]["start_equity"], 100.0)
        self.assertAlmostEqual(change, -10.0)

    def test_daily_lock_resets_only_on_next_istanbul_calendar_day(self):
        state = {
            "daily": {
                "date": "2026-12-23",
                "start_equity": 100.0,
                "locked": True,
                "istanbul_date_migrated": True,
            }
        }

        with patch("scanner.local_date", return_value="2026-12-24"):
            change = scanner.update_daily_state(state, 95.0)

        self.assertEqual(state["daily"]["date"], "2026-12-24")
        self.assertFalse(state["daily"]["locked"])
        self.assertEqual(state["daily"]["start_equity"], 95.0)
        self.assertAlmostEqual(change, 0.0)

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

    def test_shadow_late_run_backfills_old_horizons_without_current_price(self):
        now = 2_000_000
        state = {
            "shadow": [{
                "symbol": "BTCUSDT",
                "entry_price": 100.0,
                "created_epoch": now - 25 * 3600,
                "measurements": {},
            }]
        }

        with patch("scanner.time.time", return_value=now), patch(
            "scanner.api_get",
            return_value=[{"symbol": "BTCUSDT", "price": "102.0"}],
        ), patch("scanner.get_klines", return_value=[]), patch(
            "scanner.timestamp", return_value="2026-12-23T00:00:00+00:00"
        ):
            scanner.update_shadow(state)

        measurements = state["shadow"][0]["measurements"]
        self.assertEqual(measurements["4h"]["status"], "missed")
        self.assertEqual(measurements["12h"]["status"], "missed")
        self.assertEqual(measurements["24h"]["status"], "measured")
        self.assertEqual(measurements["24h"]["measurement_source"], "current_ticker")
        self.assertAlmostEqual(measurements["24h"]["actual_elapsed_hours"], 25.0)
        self.assertAlmostEqual(measurements["24h"]["change_percent"], 2.0)
        expected_net = (
            102.0 * (1 - scanner.FEE_RATE - scanner.SLIPPAGE_RATE)
            / (100.0 * (1 + scanner.FEE_RATE + scanner.SLIPPAGE_RATE)) - 1
        ) * 100
        self.assertAlmostEqual(
            measurements["24h"]["net_change_percent"], expected_net
        )

    def test_shadow_historical_backfill_uses_nearest_closed_one_minute_candle(self):
        now = 4_000_000
        created = now - 6 * 3600
        target = created + 4 * 3600
        candle_open = int(target // 60) * 60_000 - 60_000
        state = {
            "shadow": [{
                "symbol": "ETHUSDT",
                "entry_price": 100.0,
                "created_epoch": created,
                "measurements": {},
            }]
        }
        candle = {"time": candle_open, "close": 103.0}

        with patch("scanner.time.time", return_value=now), patch(
            "scanner.get_klines", return_value=[candle]
        ) as klines, patch(
            "scanner.timestamp", return_value="2026-12-23T00:00:00+00:00"
        ):
            scanner.update_shadow(state)

        klines.assert_called_once_with(
            "ETHUSDT", "1m", limit=3,
            start_time=max(0, (int(target * 1000) // 60_000) * 60_000 - 60_000),
        )
        measurement = state["shadow"][0]["measurements"]["4h"]
        self.assertEqual(measurement["status"], "measured")
        self.assertEqual(measurement["measurement_source"], "historical_1m_kline")
        self.assertEqual(measurement["price"], 103.0)
        self.assertAlmostEqual(measurement["change_percent"], 3.0)
        self.assertLessEqual(measurement["delay_minutes"], 1.0)
        self.assertAlmostEqual(
            measurement["actual_elapsed_hours"], 4.0, delta=1 / 60
        )
        self.assertNotIn("12h", state["shadow"][0]["measurements"])

    def test_shadow_historical_backfill_is_bounded_per_scan(self):
        now = 5_000_000
        state = {
            "shadow": [{
                "symbol": f"COIN{index}USDT",
                "entry_price": 100.0,
                "created_epoch": now - 6 * 3600,
                "measurements": {},
            } for index in range(
                scanner.MAX_SHADOW_HISTORICAL_BACKFILLS_PER_RUN + 1
            )]
        }

        with patch("scanner.time.time", return_value=now), patch(
            "scanner.get_klines", return_value=[]
        ) as klines, patch(
            "scanner.timestamp", return_value="2026-12-23T00:00:00+00:00"
        ):
            scanner.update_shadow(state)

        self.assertEqual(
            klines.call_count, scanner.MAX_SHADOW_HISTORICAL_BACKFILLS_PER_RUN
        )
        measured_or_missed = sum(
            "4h" in item["measurements"] for item in state["shadow"]
        )
        self.assertEqual(
            measured_or_missed, scanner.MAX_SHADOW_HISTORICAL_BACKFILLS_PER_RUN
        )

    def test_shadow_expired_horizon_is_missed_when_historical_candle_is_unavailable(self):
        now = 3_000_000
        state = {
            "shadow": [{
                "symbol": "ETHUSDT",
                "entry_price": 100.0,
                "created_epoch": now - 6 * 3600,
                "measurements": {},
            }]
        }
        with patch("scanner.time.time", return_value=now), patch(
            "scanner.get_klines", return_value=[]
        ) as klines, patch(
            "scanner.api_get"
        ) as api, patch(
            "scanner.timestamp", return_value="2026-12-23T00:00:00+00:00"
        ):
            scanner.update_shadow(state)

        api.assert_not_called()
        klines.assert_called_once()
        measurement = state["shadow"][0]["measurements"]["4h"]
        self.assertEqual(measurement["status"], "missed")
        self.assertEqual(measurement["reason"], "historical_candle_unavailable")
        self.assertNotIn("12h", state["shadow"][0]["measurements"])

    def test_shadow_statistics_reports_no_sample_and_missed_separately(self):
        stats = scanner.shadow_statistics({"shadow": [{
            "kind": "rejected_near_miss",
            "measurements": {
                "4h": {"status": "missed"},
                "12h": {},
            },
        }]})
        self.assertEqual(stats["4h"]["count"], 0)
        self.assertEqual(stats["4h"]["missed"], 1)
        self.assertIsNone(stats["4h"]["win_rate"])
        self.assertIsNone(stats["4h"]["average"])
        self.assertEqual(stats["12h"]["pending"], 0)
        self.assertEqual(stats["12h"]["invalid"], 1)
        self.assertEqual(stats["12h"]["missed"], 0)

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

    def test_symbol_universe_excludes_noncrypto_assets_but_keeps_crypto_assets(self):
        bases = (
            "NVDAB", "SOXLB", "MUB", "GOOGLB", "TENCENTB",
            "KUAISHOUB", "MEITUANB", "NVDLB", "NUB",
            "BBB", "MDBB", "PENGB", "UVXYB", "U", "RWUSD",
            "BNB", "ARB", "SHIB",
            "DGB", "TRB", "CKB", "BB", "YB",
        )
        exchange = {
            "symbols": [
                {
                    "symbol": base + "USDT",
                    "baseAsset": base,
                    "quoteAsset": "USDT",
                    "status": "TRADING",
                    "isSpotTradingAllowed": True,
                }
                for base in bases
            ]
        }
        tickers = [
            {"symbol": base + "USDT", "quoteVolume": str(1000 + index)}
            for index, base in enumerate(bases)
        ]

        with patch("scanner.api_get", side_effect=[exchange, tickers]):
            self.assertEqual(
                scanner.get_exchange_symbols(),
                [
                    "YBUSDT", "BBUSDT", "CKBUSDT", "TRBUSDT",
                    "DGBUSDT", "SHIBUSDT", "ARBUSDT", "BNBUSDT",
                ],
            )

    def test_symbol_universe_skips_malformed_metadata_and_tickers(self):
        exchange = {
            "symbols": [
                {"symbol": ["BAD"], "baseAsset": "BAD", "quoteAsset": "USDT",
                 "status": "TRADING", "isSpotTradingAllowed": True},
                {"symbol": "BADUSDT", "baseAsset": ["BAD"], "quoteAsset": "USDT",
                 "status": "TRADING", "isSpotTradingAllowed": True},
                {"symbol": "GOODUSDT", "baseAsset": "GOOD", "quoteAsset": "USDT",
                 "status": "TRADING", "isSpotTradingAllowed": True},
                {"symbol": "BOOLUSDT", "baseAsset": "BOOL", "quoteAsset": "USDT",
                 "status": "TRADING", "isSpotTradingAllowed": True},
            ]
        }
        tickers = [
            {"symbol": ["GOODUSDT"], "quoteVolume": "999999"},
            {"symbol": "GOODUSDT", "quoteVolume": True},
            {"symbol": "GOODUSDT", "quoteVolume": "100"},
            {"symbol": "BOOLUSDT", "quoteVolume": "NaN"},
        ]
        with patch("scanner.api_get", side_effect=[exchange, tickers]):
            self.assertEqual(scanner.get_exchange_symbols(), ["GOODUSDT"])

    def test_symbol_universe_respects_maximum_size(self):
        old_limit = scanner.MAX_SYMBOLS_TO_ANALYZE
        scanner.MAX_SYMBOLS_TO_ANALYZE = 1
        exchange = {
            "symbols": [
                {"symbol": "AAAUSDT", "baseAsset": "AAA", "quoteAsset": "USDT",
                 "status": "TRADING", "isSpotTradingAllowed": True},
                {"symbol": "ZZZUSDT", "baseAsset": "ZZZ", "quoteAsset": "USDT",
                 "status": "TRADING", "isSpotTradingAllowed": True},
            ]
        }
        tickers = [
            {"symbol": "AAAUSDT", "quoteVolume": "10"},
            {"symbol": "ZZZUSDT", "quoteVolume": "20"},
        ]
        try:
            with patch("scanner.api_get", side_effect=[exchange, tickers]):
                self.assertEqual(scanner.get_exchange_symbols(), ["ZZZUSDT"])
        finally:
            scanner.MAX_SYMBOLS_TO_ANALYZE = old_limit


    def test_near_miss_rejected_candidate_is_marked_for_shadow_tracking(self):
        daily = {
            "valid": True, "score": 49.0, "price": 100.0,
            "volume_ratio": 1.2, "atr_percent": 2.0,
            "extension": 1.0, "rsi": 55.0, "atr": 2.0,
        }
        four = {
            "valid": True, "score": 70.0, "price": 100.0,
            "volume_ratio": 1.2, "atr_percent": 2.0,
            "extension": 1.0, "rsi": 55.0, "atr": 2.0,
        }
        weekly = {"valid": True, "score": 80.0}

        with patch("scanner.get_klines", side_effect=[[], [], []]), patch(
            "scanner.analyze_timeframe", side_effect=[daily, four, weekly]
        ):
            result = scanner.analyze_symbol("TESTUSDT")

        self.assertFalse(result["approved"])
        self.assertEqual(result["reason"], "Gunluk puan yetersiz")
        self.assertTrue(result["shadow_candidate"])
        self.assertGreaterEqual(
            result["score"], scanner.SHADOW_MIN_COMBINED_SCORE
        )
        self.assertEqual(result["shadow_reason"], result["reason"])
        self.assertEqual(result["price"], 100.0)

    def test_analyze_symbol_marks_unexpected_exceptions_as_errors(self):
        with patch("scanner.get_klines", side_effect=TypeError("unexpected payload")):
            result = scanner.analyze_symbol("TESTUSDT")

        self.assertFalse(result["approved"])
        self.assertTrue(result["error"])
        self.assertTrue(result["reason"].startswith("TypeError:"))

    def test_rejected_shadow_record_is_tagged_and_does_not_open_position(self):
        state = {"shadow": []}
        signal = {
            "symbol": "ETHUSDT", "price": 100.0, "score": 64.7,
            "approved": False, "reason": "Gunluk puan yetersiz",
            "shadow_reason": "Gunluk puan yetersiz",
        }

        with patch("scanner.time.time", return_value=2_000_000), patch(
            "scanner.timestamp", return_value="2026-12-23T00:00:00+00:00"
        ):
            self.assertTrue(scanner.add_shadow_signal(state, signal))

        record = state["shadow"][0]
        self.assertEqual(record["kind"], "rejected_near_miss")
        self.assertEqual(record["rejection_reason"], "Gunluk puan yetersiz")
        self.assertEqual(record["entry_price"], 100.0)

    def test_shadow_statistics_breaks_down_score_bands_and_rejection_reasons(self):
        state = {"shadow": [
            {
                "score_band": "70-74",
                "kind": "rejected_near_miss",
                "rejection_reason": "Gunluk puan yetersiz",
                "measurements": {"4h": {"net_change_percent": 1.5}},
            },
            {
                "score_band": "70-74",
                "kind": "rejected_near_miss",
                "rejection_reason": "Gunluk puan yetersiz",
                "measurements": {"4h": {"net_change_percent": -0.5}},
            },
            {
                "score_band": "75-79",
                "kind": "approved",
                "rejection_reason": "Onayli AL adayi",
                "measurements": {"4h": {"net_change_percent": 2.0}},
            },
        ]}
        stats = scanner.shadow_statistics(state)["4h"]
        self.assertEqual(stats["score_bands"]["70-74"]["count"], 2)
        self.assertAlmostEqual(stats["score_bands"]["70-74"]["average"], 0.5)
        self.assertEqual(stats["rejection_reasons"]["Gunluk puan yetersiz"]["count"], 2)
        self.assertAlmostEqual(stats["rejection_reasons"]["Gunluk puan yetersiz"]["win_rate"], 50.0)
        self.assertEqual(stats["score_bands"]["75-79"]["count"], 1)

    def test_shadow_signal_stores_score_band_and_normalized_reason(self):
        state = {"shadow": []}
        with patch("scanner.time.time", return_value=3_000_000), patch(
            "scanner.timestamp", return_value="2026-12-23T00:00:00+00:00"
        ):
            self.assertTrue(scanner.add_shadow_signal(state, {
                "symbol": "ADAUSDT", "price": 1.0, "score": 73.2,
                "approved": False, "reason": "Gunluk puan yetersiz",
            }))
        record = state["shadow"][0]
        self.assertEqual(record["score_band"], "70-74")
        self.assertEqual(record["rejection_reason"], "Gunluk puan yetersiz")

    def test_shadow_statistics_breakdowns_include_pending_and_missed_cohorts(self):
        state = {"shadow": [
            {
                "kind": "rejected_near_miss",
                "score_band": "70-74",
                "rejection_reason": "Gunluk puan yetersiz",
                "market_regime": "bull_normal_vol",
                "measurements": {},
            },
            {
                "kind": "rejected_near_miss",
                "score_band": "70-74",
                "rejection_reason": "Gunluk puan yetersiz",
                "market_regime": "bull_normal_vol",
                "measurements": {"4h": {"status": "missed"}},
            },
            {
                "kind": "approved",
                "score_band": "75-79",
                "rejection_reason": "Onayli AL adayi",
                "market_regime": "bear_high_vol",
                "measurements": {
                    "4h": {"status": "measured", "net_change_percent": 1.5}
                },
            },
        ]}

        stats = scanner.shadow_statistics(state)["4h"]
        band = stats["score_bands"]["70-74"]
        reason = stats["rejection_reasons"]["Gunluk puan yetersiz"]
        regime = stats["market_regimes"]["bull_normal_vol"]

        self.assertEqual(band["count"], 0)
        self.assertEqual(band["pending"], 1)
        self.assertEqual(band["missed"], 1)
        self.assertEqual(reason["pending"], 1)
        self.assertEqual(reason["missed"], 1)
        self.assertEqual(regime["pending"], 1)
        self.assertEqual(regime["missed"], 1)
        self.assertEqual(stats["cohorts"]["rejected_near_miss"]["pending"], 1)
        self.assertEqual(stats["cohorts"]["rejected_near_miss"]["missed"], 1)
        self.assertEqual(stats["score_bands"]["75-79"]["count"], 1)
        self.assertEqual(stats["market_regimes"]["bear_high_vol"]["count"], 1)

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

    def test_shadow_statistics_rejects_boolean_impossible_and_incomplete_returns(self):
        state = {
            "shadow": [
                {"measurements": {"4h": {"net_change_percent": True}}},
                {"measurements": {"4h": {"net_change_percent": -100.0}}},
                {"measurements": {"4h": {
                    "status": "measured",
                    "change_percent": 8.0,
                }}},
                {"measurements": {"4h": {
                    "status": "failed",
                    "net_change_percent": 9.0,
                }}},
                {"measurements": {"4h": {
                    "net_change_percent": 2.0,
                }}},
            ]
        }
        stats = scanner.shadow_statistics(state)["4h"]
        self.assertEqual(stats["count"], 1)
        self.assertEqual(stats["pending"], 0)
        self.assertEqual(stats["invalid"], 4)
        self.assertAlmostEqual(stats["average"], 2.0)

    def test_shadow_statistics_does_not_assign_unknown_kind_to_approved(self):
        state = {
            "shadow": [{
                "kind": "unexpected",
                "measurements": {
                    "4h": {"status": "measured", "net_change_percent": 1.5}
                },
            }]
        }
        stats = scanner.shadow_statistics(state)["4h"]
        self.assertEqual(stats["count"], 1)
        self.assertEqual(stats["invalid_kind_records"], 1)
        self.assertEqual(stats["cohorts"]["approved"]["count"], 0)
        self.assertEqual(stats["cohorts"]["rejected_near_miss"]["count"], 0)

    def test_shadow_statistics_average_remains_finite_for_large_returns(self):
        state = {
            "shadow": [
                {"measurements": {"4h": {"net_change_percent": 1.7e308}}},
                {"measurements": {"4h": {"net_change_percent": 1.7e308}}},
            ]
        }
        stats = scanner.shadow_statistics(state)["4h"]
        self.assertEqual(stats["count"], 2)
        self.assertTrue(math.isfinite(stats["average"]))
        self.assertAlmostEqual(stats["average"], 1.7e308)

    def test_shadow_statistics_ignores_malformed_measurement_records(self):
        state = {
            "shadow": [
                {"kind": "approved", "measurements": None},
                {"kind": "rejected_near_miss", "measurements": {"4h": None}},
                {"kind": "approved", "measurements": {
                    "4h": {"net_change_percent": "not-a-number"}
                }},
                {"kind": "approved", "measurements": {
                    "4h": {"net_change_percent": 1.25}
                }},
            ]
        }

        stats = scanner.shadow_statistics(state)["4h"]
        self.assertEqual(stats["count"], 1)
        self.assertEqual(stats["pending"], 0)
        self.assertEqual(stats["invalid"], 3)
        self.assertAlmostEqual(stats["average"], 1.25)

    def test_update_shadow_repairs_malformed_measurements_and_skips_bad_items(self):
        now = 1_000_000
        state = {
            "shadow": [
                None,
                {
                    "symbol": "BTCUSDT",
                    "entry_price": 100.0,
                    "created_epoch": now - 4 * 3600,
                    "measurements": None,
                },
            ]
        }

        with patch("scanner.time.time", return_value=now), patch(
            "scanner.api_get",
            return_value=[{"symbol": "BTCUSDT", "price": "101.0"}],
        ):
            scanner.update_shadow(state)

        measurement = state["shadow"][1]["measurements"]["4h"]
        self.assertAlmostEqual(measurement["change_percent"], 1.0)

    def test_shadow_signal_rejects_boolean_and_out_of_range_inputs(self):
        state = {"shadow": []}
        invalid_signals = [
            {"symbol": "BTCUSDT", "price": True, "score": 70},
            {"symbol": "BTCUSDT", "price": 100, "score": True},
            {"symbol": "BTCUSDT", "price": 100, "score": 101},
            {"symbol": "BTCUSDT", "price": float("nan"), "score": 70},
        ]
        with patch("scanner.time.time", return_value=3_000_000), patch(
            "scanner.timestamp", return_value="2026-12-23T00:00:00+00:00"
        ):
            for signal in invalid_signals:
                self.assertFalse(scanner.add_shadow_signal(state, signal))
        self.assertEqual(state["shadow"], [])

    def test_update_shadow_repairs_measured_record_missing_net_return(self):
        now = 1_000_000
        state = {
            "shadow": [{
                "symbol": "BTCUSDT",
                "entry_price": 100.0,
                "created_epoch": now - 4 * 3600,
                "measurements": {
                    "4h": {
                        "status": "measured",
                        "change_percent": 8.0,
                    }
                },
            }]
        }
        with patch("scanner.time.time", return_value=now), patch(
            "scanner.api_get",
            return_value=[{"symbol": "BTCUSDT", "price": "101.0"}],
        ):
            scanner.update_shadow(state)

        measurement = state["shadow"][0]["measurements"]["4h"]
        self.assertEqual(measurement["status"], "measured")
        self.assertIn("net_change_percent", measurement)
        self.assertAlmostEqual(measurement["change_percent"], 1.0)

    def test_update_shadow_ignores_boolean_market_prices(self):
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
            return_value=[{"symbol": "BTCUSDT", "price": True}],
        ):
            scanner.update_shadow(state)
        self.assertNotIn("4h", state["shadow"][0]["measurements"])

    def test_add_shadow_signal_skips_non_dictionary_legacy_records(self):
        state = {"shadow": [None, "legacy-corrupt-record"]}
        with patch("scanner.time.time", return_value=3_000_000), patch(
            "scanner.timestamp", return_value="2026-12-23T00:00:00+00:00"
        ):
            self.assertTrue(scanner.add_shadow_signal(
                state,
                {"symbol": "btcusdt", "price": 100, "score": 70}
            ))

        self.assertEqual(state["shadow"][-1]["symbol"], "BTCUSDT")

    def test_shadow_statistics_separates_approved_and_rejected_cohorts(self):
        state = {
            "shadow": [
                {
                    "kind": "approved",
                    "measurements": {
                        "4h": {"net_change_percent": 1.0}
                    },
                },
                {
                    "kind": "rejected_near_miss",
                    "measurements": {
                        "4h": {"net_change_percent": -0.5}
                    },
                },
                {
                    "kind": "rejected_near_miss",
                    "measurements": {},
                },
            ]
        }

        stats = scanner.shadow_statistics(state)["4h"]
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["pending"], 1)
        self.assertAlmostEqual(stats["average"], 0.25)
        self.assertEqual(stats["cohorts"]["approved"]["count"], 1)
        self.assertEqual(
            stats["cohorts"]["rejected_near_miss"]["count"], 1
        )
        self.assertEqual(
            stats["cohorts"]["rejected_near_miss"]["pending"], 1
        )
        self.assertAlmostEqual(
            stats["cohorts"]["rejected_near_miss"]["average"], -0.5
        )

    def test_shadow_signal_rejects_missing_symbol_or_nonpositive_price(self):
        state = {"shadow": []}
        self.assertFalse(
            scanner.add_shadow_signal(
                state, {"symbol": "BTCUSDT", "price": 0, "score": 70}
            )
        )
        self.assertFalse(
            scanner.add_shadow_signal(
                state, {"symbol": "", "price": 100, "score": 70}
            )
        )
        self.assertEqual(state["shadow"], [])


    def _telegram_response(self, body):
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = body
        return response

    def test_telegram_send_requires_api_acknowledgement(self):
        response = self._telegram_response(
            b'{"ok": true, "result": {"message_id": 123}}'
        )
        with patch.dict(
            scanner.os.environ,
            {"TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_ID": "123"},
        ), patch("scanner.urllib.request.urlopen", return_value=response):
            self.assertTrue(scanner.telegram_send("test message"))

    def test_telegram_send_rejects_api_level_failure_with_http_success(self):
        response = self._telegram_response(
            b'{"ok": false, "error_code": 400, "description": "chat not found"}'
        )
        with patch.dict(
            scanner.os.environ,
            {"TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_ID": "123"},
        ), patch("scanner.urllib.request.urlopen", return_value=response):
            self.assertFalse(scanner.telegram_send("test message"))

    def test_telegram_send_rejects_malformed_api_response(self):
        response = self._telegram_response(b"not-json")
        with patch.dict(
            scanner.os.environ,
            {"TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_ID": "123"},
        ), patch("scanner.urllib.request.urlopen", return_value=response):
            self.assertFalse(scanner.telegram_send("test message"))


    def test_analyze_timeframe_rejects_nonfinite_derived_indicators(self):
        candles = [
            {
                "open": 1e308,
                "high": 1e308,
                "low": 1e308,
                "close": 1e308,
                "volume": 1.0,
            }
            for _ in range(60)
        ]
        result = scanner.analyze_timeframe(candles)
        self.assertFalse(result["valid"])
        self.assertIn("sayisal tasma", result["reason"])

    def test_rsi_is_neutral_for_flat_prices(self):
        self.assertEqual(scanner.calculate_rsi([100.0] * 15), 50.0)

    def test_rsi_is_zero_for_only_losses_and_100_for_only_gains(self):
        self.assertEqual(scanner.calculate_rsi(list(range(115, 100, -1))), 0.0)
        self.assertEqual(scanner.calculate_rsi(list(range(100, 115))), 100.0)


    def test_close_position_rejects_invalid_identity_or_reason_without_mutation(self):
        state = scanner.default_state()
        state["positions"]["BTCUSDT"] = {
            "symbol": "BTCUSDT", "entry_price": 100.0,
            "quantity": 0.01, "cost": 1.0, "opened": "test",
        }
        invalid_calls = [
            ("BTC/USDT", 110.0, "hedef"),
            ("BTCUSDT", 110.0, ""),
            ("BTCUSDT", 110.0, None),
        ]
        for symbol, price, reason in invalid_calls:
            before = repr(state)
            self.assertFalse(
                scanner.close_position(state, symbol, price, reason, 35.0)
            )
            self.assertEqual(repr(state), before)

    def test_close_position_rejects_position_symbol_key_mismatch(self):
        state = scanner.default_state()
        state["positions"]["BTCUSDT"] = {
            "symbol": "ETHUSDT", "entry_price": 100.0,
            "quantity": 0.01, "cost": 1.0, "opened": "test",
        }
        before = repr(state)
        self.assertFalse(
            scanner.close_position(state, "BTCUSDT", 110.0, "hedef", 35.0)
        )
        self.assertEqual(repr(state), before)

    def test_open_position_uses_live_price_and_rechecks_net_reward_risk(self):
        state = scanner.default_state()
        signal = {"symbol": "BTCUSDT", "price": 100.0, "stop": 90.0, "target": 120.0, "score": 80.0}
        with patch.object(scanner, "get_current_price", return_value=101.0), patch.object(
            scanner, "timestamp", return_value="2026-12-24T00:00:00+00:00"
        ):
            opened = scanner.open_position(state, signal, 50.0, 100.0)
        self.assertTrue(opened)
        position = state["positions"]["BTCUSDT"]
        self.assertGreater(position["entry_price"], 101.0)
        self.assertEqual(position["stop"], 90.0)
        self.assertEqual(position["target"], 120.0)
        self.assertLess(state["cash"], 100.0)

    def test_open_position_skips_safely_when_live_price_api_fails(self):
        state = scanner.default_state()
        signal = {"symbol": "BTCUSDT", "price": 100.0, "stop": 90.0, "target": 120.0, "score": 80.0}
        before = repr(state)
        with patch.object(scanner, "get_current_price", side_effect=RuntimeError("HTTP 451")):
            opened = scanner.open_position(state, signal, 50.0, 100.0)
        self.assertFalse(opened)
        self.assertEqual(repr(state), before)

    def test_open_position_rejects_stale_signal_after_target_was_passed(self):
        state = scanner.default_state()
        signal = {"symbol": "BTCUSDT", "price": 100.0, "stop": 90.0, "target": 120.0, "score": 80.0}
        before = repr(state)
        with patch.object(scanner, "get_current_price", return_value=121.0):
            opened = scanner.open_position(state, signal, 50.0, 100.0)
        self.assertFalse(opened)
        self.assertEqual(repr(state), before)

    def test_open_position_rejects_live_price_when_net_reward_risk_is_too_low(self):
        state = scanner.default_state()
        signal = {"symbol": "BTCUSDT", "price": 100.0, "stop": 90.0, "target": 120.0, "score": 80.0}
        before = repr(state)
        with patch.object(scanner, "get_current_price", return_value=118.0):
            opened = scanner.open_position(state, signal, 50.0, 100.0)
        self.assertFalse(opened)
        self.assertEqual(repr(state), before)


class ExcludedLegacyHoldingTests(unittest.TestCase):
    def test_flags_tokenized_stock_holding_without_mutating_it(self):
        state = scanner.default_state()
        state["positions"]["GOOGLBUSDT"] = {
            "symbol": "GOOGLBUSDT",
            "quantity": 0.001,
            "cost": 20.0,
        }
        before = repr(state)
        self.assertEqual(scanner.excluded_open_position_symbols(state), ["GOOGLBUSDT"])
        self.assertEqual(repr(state), before)

    def test_keeps_legitimate_crypto_bases_and_flags_leveraged_or_stable_bases(self):
        state = scanner.default_state()
        state["positions"] = {
            "BNBUSDT": {"symbol": "BNBUSDT"},
            "SHIBUSDT": {"symbol": "SHIBUSDT"},
            "USDCUSDT": {"symbol": "USDCUSDT"},
            "BTCUPUSDT": {"symbol": "BTCUPUSDT"},
        }
        self.assertEqual(
            scanner.excluded_open_position_symbols(state),
            ["BTCUPUSDT", "USDCUSDT"],
        )

    def test_malformed_positions_are_ignored_safely(self):
        self.assertEqual(scanner.excluded_open_position_symbols({"positions": None}), [])
        self.assertEqual(scanner.excluded_open_position_symbols(None), [])


if __name__ == "__main__":
    unittest.main()
