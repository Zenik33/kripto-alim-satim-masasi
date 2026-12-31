import io
import unittest
import urllib.error
from unittest.mock import patch

import scanner


def http_error(code, headers=None):
    return urllib.error.HTTPError(
        "https://data-api.binance.vision/api/v3/exchangeInfo",
        code,
        "Binance response",
        headers or {},
        io.BytesIO(b"rate limited"),
    )


class BinanceHTTPHandlingTests(unittest.TestCase):
    def test_http_451_stops_without_retry_or_alternate_host(self):
        error = http_error(451)
        with patch("scanner.request_url", side_effect=error) as request, patch(
            "scanner.time.sleep"
        ) as sleep:
            with self.assertRaisesRegex(RuntimeError, "HTTP 451"):
                scanner.api_get("/api/v3/exchangeInfo")

        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()

    def test_http_418_stops_without_retry_or_alternate_host(self):
        error = http_error(418)
        with patch("scanner.request_url", side_effect=error) as request, patch(
            "scanner.time.sleep"
        ) as sleep:
            with self.assertRaisesRegex(RuntimeError, "HTTP 418"):
                scanner.api_get("/api/v3/exchangeInfo")

        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()

    def test_http_429_honors_retry_after_before_retrying(self):
        error = http_error(429, {"Retry-After": "7"})
        with patch(
            "scanner.request_url",
            side_effect=[error, b'{"ok": true}'],
        ) as request, patch("scanner.time.sleep") as sleep:
            result = scanner.api_get("/api/v3/exchangeInfo")

        self.assertEqual(result, {"ok": True})
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(7.0)

    def test_http_429_exhaustion_does_not_switch_hosts(self):
        error = http_error(429)
        with patch("scanner.request_url", side_effect=error) as request, patch(
            "scanner.time.sleep"
        ) as sleep:
            with self.assertRaisesRegex(RuntimeError, "HTTP 429"):
                scanner.api_get("/api/v3/exchangeInfo")

        self.assertEqual(request.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4])

    def test_http_429_long_retry_after_stops_without_early_retry(self):
        error = http_error(429, {"Retry-After": "120"})
        with patch("scanner.request_url", side_effect=error) as request, patch(
            "scanner.time.sleep"
        ) as sleep:
            with self.assertRaisesRegex(RuntimeError, "120.0 sn"):
                scanner.api_get("/api/v3/exchangeInfo")

        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
