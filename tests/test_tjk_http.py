import unittest
from unittest.mock import patch

import requests

from tjk_analiz import get_page, get_track_program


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


    def test_http_403_stops_retries_immediately(self):
        forbidden = FakeResponse(status_code=403, text="forbidden")

        with patch(
            "tjk_analiz.session.get",
            return_value=forbidden,
        ) as mocked_get, patch("tjk_analiz.time.sleep") as mocked_sleep:
            with self.assertRaisesRegex(
                RuntimeError,
                "HTTP 403: Kaynak erisimi reddedildi",
            ):
                get_page("adana", "25-12-2026")

        self.assertEqual(mocked_get.call_count, 1)
        mocked_sleep.assert_not_called()

    def test_http_403_uses_verified_official_pdf_fallback(self):
        expected_races = [
            {"number": 1, "horses": [{"number": 1}, {"number": 2}], "source": "official.pdf"}
        ]

        with patch(
            "tjk_analiz.get_page",
            side_effect=RuntimeError("HTTP 403: Kaynak erisimi reddedildi"),
        ) as html_source, patch(
            "tjk_analiz.get_official_pdf_program",
            return_value=expected_races,
        ) as pdf_source:
            races, html, source_url, source_kind = get_track_program(
                "ADANA", "adana", "25-12-2026"
            )

        self.assertIs(races, expected_races)
        self.assertEqual(html, "")
        self.assertEqual(source_url, "official.pdf")
        self.assertEqual(source_kind, "PDF")
        html_source.assert_called_once_with("adana", "25-12-2026")
        pdf_source.assert_called_once_with("ADANA", "25-12-2026")

    def test_http_403_with_official_pdf_404_is_not_classified_as_unpublished(self):
        from tjk_analiz import OfficialProgramNotFoundError

        with patch(
            "tjk_analiz.get_page",
            side_effect=RuntimeError("HTTP 403: Kaynak erisimi reddedildi"),
        ), patch(
            "tjk_analiz.get_official_pdf_program",
            side_effect=OfficialProgramNotFoundError("iki resmi PDF adresi 404"),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "HTML kaynağı erişim/ayrıştırma sorunu.*HTTP 403.*resmî PDF de bulunamadı",
            ) as caught:
                get_track_program("ADANA", "adana", "25-12-2026")

            self.assertNotIsInstance(caught.exception, OfficialProgramNotFoundError)

    def test_http_404_with_official_pdf_404_is_classified_as_unpublished(self):
        from tjk_analiz import OfficialProgramNotFoundError

        with patch(
            "tjk_analiz.get_page",
            side_effect=RuntimeError("Bu tarihte program sayfası bulunamadı"),
        ), patch(
            "tjk_analiz.get_official_pdf_program",
            side_effect=OfficialProgramNotFoundError("iki resmi PDF adresi 404"),
        ):
            with self.assertRaises(OfficialProgramNotFoundError):
                get_track_program("ADANA", "adana", "25-12-2026")

    def test_http_403_and_official_pdf_failure_are_both_reported(self):
        with patch(
            "tjk_analiz.get_page",
            side_effect=RuntimeError("HTTP 403: Kaynak erisimi reddedildi"),
        ), patch(
            "tjk_analiz.get_official_pdf_program",
            side_effect=ValueError("PDF bulunamadi"),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "HTML kaynağı başarısız.*HTTP 403.*resmî PDF kaynağı da başarısız.*PDF bulunamadi",
            ):
                get_track_program("ADANA", "adana", "25-12-2026")


if __name__ == "__main__":
    unittest.main()
