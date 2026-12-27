import io
import unittest
import urllib.error
from unittest.mock import patch

import scanner


class BinanceHTTPHandlingTests(unittest.TestCase):
    def test_http_451_stops_without_retry_or_alternate_host(self):
        error = urllib.error.HTTPError(
            "https://data-api.binance.vision/api/v3/exchangeInfo",
            451,
            "Unavailable For Legal Reasons",
            {},
            io.BytesIO(b"regional restriction"),
        )
        with patch("scanner.request_url", side_effect=error) as request, patch(
            "scanner.time.sleep"
        ) as sleep:
            with self.assertRaisesRegex(RuntimeError, "HTTP 451"):
                scanner.api_get("/api/v3/exchangeInfo")

        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
