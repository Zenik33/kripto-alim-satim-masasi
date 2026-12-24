import unittest
from unittest.mock import patch

import requests

from tjk_analiz import get_page


class FakeResponse:
    def __init__(self, status_code=200, text="x" * 1200):
        self.status_code = status_code
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(
                f"{self.status_code} HTTP error",
                response=self,
            )


class TJKHttpAccessTests(unittest.TestCase):
    def test_404_on_dated_url_falls_back_to_track_url(self):
        missing = FakeResponse(status_code=404, text="")
        valid = FakeResponse(text="24 Aralik 2026 valid page " * 120)

        with patch(
            "tjk_analiz.session.get",
            side_effect=[missing, valid],
        ) as mocked_get:
            page, used_url = get_page("adana", "24-aralik-2026")

        self.assertEqual(page, valid.text)
        self.assertTrue(used_url.endswith("/adana"))
        self.assertEqual(mocked_get.call_count, 2)
        self.assertEqual(mocked_get.call_args_list[0].kwargs["timeout"], 25)


    def test_fallback_page_for_a_different_date_is_rejected(self):
        missing = FakeResponse(status_code=404, text="")
        wrong_date = FakeResponse(text="23 Aralik 2026 valid page " * 120)

        with patch(
            "tjk_analiz.session.get",
            side_effect=[missing, wrong_date],
        ) as mocked_get:
            with self.assertRaisesRegex(
                RuntimeError,
                "tarih istenen yarış günüyle eşleşmiyor",
            ):
                get_page("adana", "24-aralik-2026")

        self.assertEqual(mocked_get.call_count, 2)

    def test_transient_http_503_retries_then_returns_page(self):
        unavailable = FakeResponse(status_code=503, text="")
        valid = FakeResponse(text="24 Aralik 2026 valid page " * 120)

        with patch(
            "tjk_analiz.session.get",
            side_effect=[unavailable, valid],
        ) as mocked_get, patch("tjk_analiz.time.sleep") as mocked_sleep:
            page, used_url = get_page("adana", "24-aralik-2026")

        self.assertEqual(page, valid.text)
        self.assertTrue(used_url.endswith("/24-aralik-2026"))
        self.assertEqual(mocked_get.call_count, 2)
        mocked_sleep.assert_called_once_with(1)

    def test_short_success_response_is_not_accepted_and_fallback_is_tried(self):
        short = FakeResponse(text="too short")
        valid = FakeResponse(text="24 Aralik 2026 valid page " * 120)

        with patch(
            "tjk_analiz.session.get",
            side_effect=[short, valid],
        ) as mocked_get:
            page, used_url = get_page("adana", "24-aralik-2026")

        self.assertEqual(page, valid.text)
        self.assertTrue(used_url.endswith("/adana"))
        self.assertEqual(mocked_get.call_count, 2)


if __name__ == "__main__":
    unittest.main()
