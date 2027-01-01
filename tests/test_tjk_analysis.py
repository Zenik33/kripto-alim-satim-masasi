import unittest
from unittest.mock import Mock, patch

import requests
import tjk_analiz

from tjk_analiz import (
    official_pdf_program_fallback_url,
    get_official_pdf_program,
    OfficialProgramNotFoundError,
    pdf_program_date_matches,
    map_resmiprogram_horse_row,
    map_resmiprogram_horse_chunk,
    extract_pdf_race_metadata,
    BUDGET_PER_COUPON,
    MAX_COMBINATIONS,
    UNIT_PRICE,
    form_score,
    score_race,
    build_coupon,
    build_all_coupons,
    find_sixfold_starts,
    has_complete_data,
    parse_form,
    format_report,
    strongest_ordered_pair,
    format_prediction_performance,
    evaluate_prediction_snapshot,
    parse_race_results,
    track_is_in_official_season,
)


class TJKAnalysisTests(unittest.TestCase):
    def test_official_2027_season_calendar_marks_boundaries_correctly(self):
        from datetime import date

        self.assertFalse(track_is_in_official_season("Adana", date(2027, 1, 1)))
        self.assertTrue(track_is_in_official_season("Adana", date(2027, 1, 2)))
        self.assertFalse(track_is_in_official_season("Bursa", date(2027, 1, 3)))
        self.assertTrue(track_is_in_official_season("Bursa", date(2027, 1, 4)))
        self.assertFalse(track_is_in_official_season("Ankara", date(2027, 4, 14)))
        self.assertTrue(track_is_in_official_season("Ankara", date(2027, 4, 15)))
        self.assertTrue(track_is_in_official_season("Antalya", date(2027, 1, 1)))
        self.assertTrue(track_is_in_official_season("Izmir", date(2027, 1, 1)))

    def test_official_season_calendar_does_not_guess_unknown_year_or_track(self):
        from datetime import date

        self.assertIsNone(track_is_in_official_season("Adana", date(2028, 1, 1)))
        self.assertIsNone(track_is_in_official_season("Unknown", date(2027, 1, 1)))

    def test_official_pdf_fetch_classifies_all_404_responses_as_unpublished(self):
        def not_found_response():
            response = Mock()
            response.status_code = 404
            response.raise_for_status.side_effect = requests.HTTPError(
                "404 Client Error",
                response=response,
            )
            return response

        with patch.object(
            tjk_analiz.session,
            "get",
            side_effect=[not_found_response(), not_found_response()],
        ):
            with self.assertRaises(OfficialProgramNotFoundError) as context:
                get_official_pdf_program("Adana", "28-aralik-2026")

        self.assertIn("tum adresler 404", str(context.exception))

    def test_track_program_reports_html_403_when_official_pdfs_return_404(self):
        response = Mock()
        response.status_code = 403
        html_error = requests.HTTPError("403 Client Error", response=response)
        with patch.object(
            tjk_analiz,
            "get_page",
            side_effect=html_error,
        ), patch.object(
            tjk_analiz,
            "get_official_pdf_program",
            side_effect=OfficialProgramNotFoundError("PDF 404"),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "HTML kaynağı erişim/ayrıştırma sorunu.*403.*resmî PDF de bulunamadı",
            ):
                tjk_analiz.get_track_program(
                    "Adana",
                    "adana",
                    "28-aralik-2026",
                )

    def test_track_program_does_not_classify_wrapped_http_403_as_unpublished(self):
        with patch.object(
            tjk_analiz,
            "get_page",
            side_effect=RuntimeError("HTTP 403: Kaynak erisimi reddedildi"),
        ), patch.object(
            tjk_analiz,
            "get_official_pdf_program",
            side_effect=OfficialProgramNotFoundError("PDF 404"),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "HTML kaynağı erişim/ayrıştırma sorunu.*403.*resmî PDF de bulunamadı",
            ):
                tjk_analiz.get_track_program(
                    "Adana",
                    "adana",
                    "28-aralik-2026",
                )

    def test_track_program_classifies_wrapped_http_404_as_unpublished(self):
        with patch.object(
            tjk_analiz,
            "get_page",
            side_effect=RuntimeError("HTTP 404: Program page not found"),
        ), patch.object(
            tjk_analiz,
            "get_official_pdf_program",
            side_effect=OfficialProgramNotFoundError("PDF 404"),
        ):
            with self.assertRaises(OfficialProgramNotFoundError) as context:
                tjk_analiz.get_track_program(
                    "Adana",
                    "adana",
                    "28-aralik-2026",
                )

        self.assertIn("HTTP 404", str(context.exception))

    def test_track_program_classifies_missing_html_program_page_as_unpublished(self):
        with patch.object(
            tjk_analiz,
            "get_page",
            side_effect=RuntimeError("Bu tarihte program sayfası bulunamadı"),
        ), patch.object(
            tjk_analiz,
            "get_official_pdf_program",
            side_effect=OfficialProgramNotFoundError("PDF 404"),
        ):
            with self.assertRaises(OfficialProgramNotFoundError) as context:
                tjk_analiz.get_track_program(
                    "Adana",
                    "adana",
                    "28-aralik-2026",
                )

        self.assertIn("program sayfası 404", str(context.exception))

    def test_track_program_keeps_html_parse_errors_as_real_errors(self):
        with patch.object(
            tjk_analiz,
            "get_page",
            side_effect=RuntimeError("HTML parse error"),
        ), patch.object(
            tjk_analiz,
            "get_official_pdf_program",
            side_effect=OfficialProgramNotFoundError("PDF 404"),
        ):
            with self.assertRaisesRegex(RuntimeError, "ayrıştırma sorunu"):
                tjk_analiz.get_track_program(
                    "Adana",
                    "adana",
                    "28-aralik-2026",
                )

    def test_result_evaluation_accepts_matching_horse_names_with_number_suffix(self):
        snapshot = {
            "horses": [
                {"number": 1, "name": "Şampiyon Kız"},
                {"number": 2, "name": "Güzel At"},
            ],
        }
        results = [
            {"number": 1, "position": 1, "name": "Sampiyon Kiz (1)"},
            {"number": 2, "position": 2, "name": "Guzel At (2)"},
        ]
        self.assertIsNotNone(evaluate_prediction_snapshot(snapshot, results))

    def test_result_evaluation_rejects_horse_name_number_mismatch(self):
        snapshot = {
            "horses": [
                {"number": 1, "name": "Şampiyon Kız"},
                {"number": 2, "name": "Güzel At"},
            ],
        }
        results = [
            {"number": 1, "position": 1, "name": "Baska At (1)"},
            {"number": 2, "position": 2, "name": "Guzel At (2)"},
        ]
        self.assertIsNone(evaluate_prediction_snapshot(snapshot, results))

    def test_parsed_official_result_names_are_checked_against_archive(self):
        snapshot = {
            "horses": [
                {"number": 1, "name": "Şampiyon Kız"},
                {"number": 2, "name": "Güzel At"},
            ],
        }
        matching_html = """
        <table>
          <tr><th>Sıra</th><th>At</th></tr>
          <tr><td>1</td><td>Sampiyon Kiz (1)</td></tr>
          <tr><td>2</td><td>Guzel At (2)</td></tr>
        </table>
        """
        matching_rows = parse_race_results(matching_html)
        self.assertIsNotNone(matching_rows)
        self.assertIsNotNone(evaluate_prediction_snapshot(snapshot, matching_rows))

        mismatching_html = matching_html.replace(
            "Sampiyon Kiz (1)", "Baska At (1)"
        )
        mismatching_rows = parse_race_results(mismatching_html)
        self.assertIsNotNone(mismatching_rows)
        self.assertIsNone(evaluate_prediction_snapshot(snapshot, mismatching_rows))

    def test_result_evaluation_rejects_unusable_names_when_both_sources_provide_names(self):
        snapshot = {
            "horses": [
                {"number": 1, "name": "Şampiyon Kız"},
                {"number": 2, "name": "Güzel At"},
            ],
        }
        results = [
            {"number": 1, "position": 1, "name": "!!! (1)"},
            {"number": 2, "position": 2, "name": "Guzel At (2)"},
        ]
        self.assertIsNone(evaluate_prediction_snapshot(snapshot, results))

    def test_result_evaluation_keeps_legacy_rows_without_names_compatible(self):
        snapshot = {
            "horses": [
                {"number": 1, "name": "Şampiyon Kız"},
                {"number": 2, "name": "Güzel At"},
            ],
        }
        results = [
            {"number": 1, "position": 1},
            {"number": 2, "position": 2},
        ]
        self.assertIsNotNone(evaluate_prediction_snapshot(snapshot, results))

    def test_year_separator_form_is_split_into_finishes(self):
        self.assertEqual(parse_form("158-477"), [1, 5, 8, 4, 7, 7])

    def test_compact_form_keeps_last_six_results(self):
        self.assertEqual(parse_form("1234567"), [2, 3, 4, 5, 6, 7])

    def test_explicit_tenth_or_worse_is_zero(self):
        self.assertEqual(parse_form("10-1-2"), [0, 1, 2])

    def test_single_two_digit_finish_is_not_split_into_two_results(self):
        self.assertEqual(parse_form("10"), [0])
        self.assertEqual(parse_form("11"), [0])
        self.assertEqual(parse_form("12"), [0])

    def test_complete_data_rejects_boolean_and_out_of_range_form_results(self):
        base = {"hp": 80}
        for form in ([True, 2], [-1, 2], [1, 10], [1.0, 2], ["1", 2]):
            with self.subTest(form=form):
                self.assertFalse(
                    has_complete_data({**base, "form": form})
                )
        self.assertTrue(
            has_complete_data({"form": [0, 9], "hp": 80})
        )

    def test_score_race_rejects_boolean_nonfinite_and_nonpositive_hp(self):
        invalid_values = [True, False, float("nan"), float("inf"), float("-inf"), 0, -1, "90", None]
        for hp in invalid_values:
            with self.subTest(hp=hp):
                horse = {"form": [], "hp": hp}
                score_race([horse])
                self.assertIsNone(horse["score"])
                self.assertEqual(horse["data_confidence"], 0.0)

    def test_hp_above_official_scale_is_not_treated_as_valid_data(self):
        for hp in (141, 1000, 10**1000):
            with self.subTest(hp=str(hp)[:20]):
                horse = {"form": [1, 2], "hp": hp}
                score_race([horse])
                self.assertFalse(has_complete_data(horse))
                self.assertEqual(horse["data_confidence"], 34.1)
                self.assertLess(horse["score"], 100.0)

        self.assertFalse(has_complete_data({"form": [1, 2], "hp": 141}))

    def test_score_race_uses_form_hp_and_relative_weight_55_35_10(self):
        horses = [
            {"number": 1, "form": [1, 1, 1, 1, 1, 1], "hp": 80, "weight": 50},
            {"number": 2, "form": [1, 1, 1, 1, 1, 1], "hp": 80, "weight": 55},
            {"number": 3, "form": [1, 1, 1, 1, 1, 1], "hp": 80, "weight": 60},
        ]
        scored = score_race(horses)
        by_number = {horse["number"]: horse for horse in scored}
        self.assertGreater(by_number[1]["score"], by_number[2]["score"])
        self.assertGreater(by_number[2]["score"], by_number[3]["score"])
        self.assertAlmostEqual(
            by_number[1]["score"] - by_number[3]["score"],
            10.0,
            places=2,
        )
        self.assertEqual(by_number[1]["data_confidence"], 100.0)

    def test_data_confidence_reflects_missing_weight_component(self):
        horses = [
            {"number": 1, "form": [1, 1, 1, 1, 1, 1], "hp": 80},
            {"number": 2, "form": [1, 1, 1, 1, 1, 1], "hp": 80, "weight": 56},
        ]
        score_race(horses)
        by_number = {horse["number"]: horse for horse in horses}
        self.assertEqual(by_number[1]["data_confidence"], 90.0)
        self.assertEqual(by_number[2]["data_confidence"], 100.0)
        # Eksik kilo verisi siralama puanini bozmaz; kalan agirliklar dagitilir.
        self.assertIsNotNone(by_number[1]["score"])

    def test_score_race_redistributes_missing_or_invalid_weight(self):
        horses = [
            {"number": 1, "form": [1, 2, 3], "hp": 80, "weight": None},
            {"number": 2, "form": [1, 2, 3], "hp": 80, "weight": 999},
        ]
        score_race(horses)
        self.assertAlmostEqual(horses[0]["score"], horses[1]["score"], places=6)
        self.assertEqual(horses[0]["data_confidence"], 77.9)
        self.assertEqual(horses[1]["data_confidence"], 77.9)

    def test_score_race_accepts_finite_positive_hp(self):
        horse = {"form": [], "hp": 100}
        score_race([horse])
        self.assertIsNotNone(horse["score"])
        self.assertGreater(horse["score"], 50.0)

    def test_rightmost_form_result_has_highest_weight(self):
        self.assertGreater(form_score([5, 1]), form_score([1, 5]))

    def test_coupon_budget_is_exactly_eighty_combinations(self):
        self.assertEqual(MAX_COMBINATIONS, 80)
        self.assertAlmostEqual(MAX_COMBINATIONS * UNIT_PRICE, BUDGET_PER_COUPON)

    def test_each_sixfold_coupon_keeps_its_own_100_tl_budget(self):
        races = []
        for number in range(1, 13):
            races.append({
                "number": number,
                "data_warning": "",
                "horses": [
                    {"number": 1, "name": f"TOP {number}", "score": 80.0,
                     "hp": 90, "form": [1, 2]},
                    {"number": 2, "name": f"NEXT {number}", "score": 79.0,
                     "hp": 89, "form": [2, 1]},
                ],
            })

        coupons = build_all_coupons(races, [1, 7])
        self.assertEqual(len(coupons), 2)
        self.assertEqual([coupon["start_number"] for coupon in coupons], [1, 7])
        for coupon in coupons:
            self.assertEqual(coupon["budget"], BUDGET_PER_COUPON)
            self.assertLessEqual(coupon["cost"], BUDGET_PER_COUPON)
        self.assertGreater(
            sum(coupon["cost"] for coupon in coupons),
            BUDGET_PER_COUPON,
        )

    def test_complete_data_requires_two_form_results_and_positive_hp(self):
        self.assertTrue(has_complete_data({"form": [3, 2], "hp": 45}))
        self.assertFalse(has_complete_data({"form": [3], "hp": 45}))
        self.assertFalse(has_complete_data({"form": [3, 2], "hp": 0}))
        self.assertFalse(has_complete_data({"form": [3, 2], "hp": None}))

    def test_coupon_is_rejected_when_a_race_number_is_missing(self):
        races = []
        for number in (1, 2, 4, 5, 6, 7):
            races.append({
                "number": number,
                "data_warning": "",
                "horses": [{
                    "number": 1,
                    "name": f"HORSE {number}",
                    "score": 75.0,
                    "hp": 80,
                    "form": [1, 2],
                }],
            })

        self.assertIsNone(build_coupon(races, 1))

    def test_sixfold_start_requires_six_consecutive_parsed_races(self):
        races = [
            {"number": number, "sixfold_start": number == 1}
            for number in (1, 2, 4, 5, 6, 7)
        ]

        self.assertEqual(find_sixfold_starts("", races), [])

    def test_sixfold_start_ignores_boolean_and_invalid_race_ids(self):
        races = [
            {"number": number, "sixfold_start": number == 1}
            for number in range(1, 7)
        ]
        races[0]["number"] = True
        self.assertEqual(find_sixfold_starts("", races), [])
        self.assertEqual(
            find_sixfold_starts("", [None, {"number": False, "sixfold_start": True}]),
            [],
        )

    def test_coupon_rejects_duplicate_race_numbers(self):
        races = []
        for number in range(1, 7):
            races.append({
                "number": number,
                "data_warning": "",
                "horses": [{
                    "number": 1, "name": f"HORSE {number}",
                    "score": 75.0, "hp": 80, "form": [1, 2],
                }],
            })
        duplicate = dict(races[0])
        races.append(duplicate)
        self.assertIsNone(build_coupon(races, 1))

    def test_coupon_rejects_boolean_race_identifiers(self):
        races = []
        for number in range(1, 7):
            races.append({
                "number": number,
                "data_warning": "",
                "horses": [{
                    "number": 1, "name": f"HORSE {number}",
                    "score": 75.0, "hp": 80, "form": [1, 2],
                }],
            })
        races[0]["number"] = True
        self.assertIsNone(build_coupon(races, 1))
        self.assertIsNone(build_coupon(races, True))

    def test_coupon_rejects_duplicate_horse_numbers_in_a_leg(self):
        races = []
        for number in range(1, 7):
            races.append({
                "number": number,
                "data_warning": "",
                "horses": [
                    {"number": 1, "name": "FIRST", "score": 75.0,
                     "hp": 80, "form": [1, 2]},
                    {"number": 1, "name": "DUPLICATE", "score": 74.0,
                     "hp": 79, "form": [2, 1]},
                ],
            })
        self.assertIsNone(build_coupon(races, 1))

    def test_complete_data_rejects_boolean_or_non_finite_hp(self):
        import math
        self.assertFalse(has_complete_data({"form": [1, 2], "hp": True}))
        self.assertFalse(has_complete_data({"form": [1, 2], "hp": math.inf}))
        self.assertFalse(has_complete_data({"form": [1, 2], "hp": float("nan")}))

    def test_coupon_keeps_real_race_numbers_instead_of_shifting_legs(self):
        races = []
        for number in range(1, 7):
            races.append({
                "number": number,
                "data_warning": "",
                "horses": [{
                    "number": 1,
                    "name": f"HORSE {number}",
                    "score": 75.0,
                    "hp": 80,
                    "form": [1, 2],
                }],
            })

        coupon = build_coupon(races, 1)
        self.assertIsNotNone(coupon)
        self.assertEqual(
            [race["number"] for race in coupon["races"]],
            [1, 2, 3, 4, 5, 6],
        )

    def test_ordered_pair_skips_race_with_data_integrity_warning(self):
        horses = [
            {"number": 3, "name": "FIRST", "score": 80.0,
             "hp": 90, "form": [1, 2, 1], "reliability": 90.0},
            {"number": 5, "name": "SECOND", "score": 76.0,
             "hp": 85, "form": [2, 1, 2], "reliability": 90.0},
            {"number": 7, "name": "ALTERNATIVE", "score": 70.0,
             "hp": 80, "form": [3, 2, 3], "reliability": 90.0},
        ]
        race = {
            "number": 4,
            "data_warning": "Tekrarlanan at numarasi: 3",
            "horses": horses,
        }
        self.assertIsNone(strongest_ordered_pair([race]))


    def test_get_page_does_not_retry_permanent_http_401_or_403(self):
        from unittest.mock import patch
        import requests
        from tjk_analiz import get_page

        class ForbiddenResponse:
            def __init__(self, status_code):
                self.status_code = status_code
                self.text = ""

            def raise_for_status(self):
                raise requests.HTTPError(
                    f"{self.status_code} Client Error",
                    response=self,
                )

        for status_code in (401, 403):
            with self.subTest(status_code=status_code):
                with patch(
                    "tjk_analiz.session.get",
                    return_value=ForbiddenResponse(status_code),
                ) as mocked_get:
                    with self.assertRaisesRegex(
                        RuntimeError,
                        f"HTTP {status_code}: Kaynak erisimi reddedildi",
                    ):
                        get_page("adana", "24-12-2026")

                self.assertEqual(mocked_get.call_count, 1)

    def test_parse_tjk_date_slug_accepts_live_turkish_month_names(self):
        from tjk_analiz import parse_tjk_date_slug

        self.assertEqual(
            parse_tjk_date_slug("27-aralik-2026").strftime("%Y-%m-%d"),
            "2026-12-27",
        )
        self.assertEqual(
            parse_tjk_date_slug("24-12-2026").strftime("%Y-%m-%d"),
            "2026-12-24",
        )
        for invalid in ("32-aralik-2026", "27-foo-2026", "2026-12-27", None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_tjk_date_slug(invalid)

    def test_get_official_pdf_program_parses_live_date_slug(self):
        from unittest.mock import patch
        from tjk_analiz import get_official_pdf_program

        class FakeResponse:
            content = b"%PDF-test"

            def raise_for_status(self):
                return None

        expected = [{"number": 1}]
        with patch("tjk_analiz.session.get", return_value=FakeResponse()) as get, patch(
            "tjk_analiz.parse_pdf_races", return_value=expected
        ) as parse:
            result = get_official_pdf_program("ADANA", "27-aralik-2026")

        self.assertIs(result, expected)
        self.assertIn("/2026/2026-12-27/PDFOzet/", get.call_args.args[0])
        self.assertEqual(parse.call_args.args[3], "27.12.2026")

    def test_official_pdf_program_url_accepts_live_date_slug(self):
        from tjk_analiz import official_pdf_program_url

        url = official_pdf_program_url("ADANA", "27-aralik-2026")
        self.assertIn("/2026/2026-12-27/PDFOzet/GunlukYarisProgrami/", url)
        self.assertIn("27.12.2026-Adana-", url)

    def test_official_pdf_result_url_accepts_live_date_slug(self):
        from tjk_analiz import official_pdf_result_url

        url = official_pdf_result_url("ADANA", "27-aralik-2026")
        self.assertIn("/2026/2026-12-27/PDFOzetSonuc/GunlukYarisSonuclari/", url)
        self.assertIn("27.12.2026-Adana-", url)

    def test_official_pdf_program_url_encodes_turkish_track_names(self):
        from tjk_analiz import official_pdf_program_url

        self.assertEqual(
            official_pdf_program_url("IZMIR", "24-12-2026"),
            "https://medya-cdn.tjk.org/raporftp/TJKPDF/2026/2026-12-24/"
            "PDFOzet/GunlukYarisProgrami/24.12.2026-%C4%B0zmir-GunlukYarisProgrami-TR.pdf",
        )
        self.assertIn(
            "24.12.2026-%C4%B0stanbul-",
            official_pdf_program_url("ISTANBUL", "24-12-2026"),
        )

    def test_official_pdf_program_url_covers_all_enabled_tracks(self):
        from tjk_analiz import official_pdf_program_url

        expected = {
            "ADANA": "24.12.2026-Adana-",
            "ANKARA": "24.12.2026-Ankara-",
            "ANTALYA": "24.12.2026-Antalya-",
            "BURSA": "24.12.2026-Bursa-",
            "ISTANBUL": "24.12.2026-%C4%B0stanbul-",
            "IZMIR": "24.12.2026-%C4%B0zmir-",
            "KOCAELI": "24.12.2026-Kocaeli-",
        }
        for track, filename_prefix in expected.items():
            with self.subTest(track=track):
                url = official_pdf_program_url(track, "24-12-2026")
                self.assertIn("/2026/2026-12-24/PDFOzet/GunlukYarisProgrami/", url)
                self.assertIn(filename_prefix, url)
                self.assertTrue(url.endswith("GunlukYarisProgrami-TR.pdf"))

    def test_get_track_program_falls_back_to_official_pdf_after_html_403(self):
        from unittest.mock import patch
        from tjk_analiz import get_track_program

        expected_races = [{"number": 1, "source": "verified-pdf-url"}]
        with patch(
            "tjk_analiz.get_page",
            side_effect=RuntimeError("HTTP 403: Kaynak erisimi reddedildi"),
        ), patch(
            "tjk_analiz.get_official_pdf_program",
            return_value=expected_races,
        ) as pdf_fetch:
            races, html, source_url, source_kind = get_track_program(
                "ADANA", "adana", "24-12-2026"
            )

        self.assertIs(races, expected_races)
        self.assertEqual(html, "")
        self.assertEqual(source_url, "verified-pdf-url")
        self.assertEqual(source_kind, "PDF")
        pdf_fetch.assert_called_once_with("ADANA", "24-12-2026")

    def test_get_track_program_falls_back_for_every_supported_track(self):
        from unittest.mock import patch
        from tjk_analiz import TRACKS, get_track_program

        for track_name, track_slug in TRACKS.items():
            with self.subTest(track=track_name), patch(
                "tjk_analiz.get_page",
                side_effect=RuntimeError("HTTP 403: Kaynak erisimi reddedildi"),
            ), patch(
                "tjk_analiz.get_official_pdf_program",
                return_value=[{"number": 1, "source": "official-pdf"}],
            ) as pdf_fetch:
                races, html, source_url, source_kind = get_track_program(
                    track_name, track_slug, "27-12-2026"
                )

            self.assertEqual(len(races), 1)
            self.assertEqual(html, "")
            self.assertEqual(source_url, "official-pdf")
            self.assertEqual(source_kind, "PDF")
            pdf_fetch.assert_called_once_with(track_name, "27-12-2026")

    def test_get_track_program_explains_when_both_sources_fail(self):
        from unittest.mock import patch
        from tjk_analiz import get_track_program

        with patch(
            "tjk_analiz.get_page",
            side_effect=RuntimeError("HTTP 403: HTML erisimi reddedildi"),
        ), patch(
            "tjk_analiz.get_official_pdf_program",
            side_effect=RuntimeError("HTTP 404: Resmi PDF bulunamadi"),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                r"HTML kaynağı başarısız.*HTTP 403.*resmî PDF kaynağı da başarısız.*HTTP 404",
            ):
                get_track_program("ADANA", "adana", "27-12-2026")

    def test_get_track_program_keeps_html_as_primary_source(self):
        from unittest.mock import patch
        from tjk_analiz import get_track_program

        expected_races = [{"number": 1}]
        with patch(
            "tjk_analiz.get_page",
            return_value=("<html>program</html>", "html-url"),
        ), patch(
            "tjk_analiz.parse_races",
            return_value=expected_races,
        ), patch(
            "tjk_analiz.get_official_pdf_program",
        ) as pdf_fetch:
            races, html, source_url, source_kind = get_track_program(
                "ADANA", "adana", "24-12-2026"
            )

        self.assertIs(races, expected_races)
        self.assertEqual(html, "<html>program</html>")
        self.assertEqual(source_url, "html-url")
        self.assertEqual(source_kind, "HTML")
        pdf_fetch.assert_not_called()

    def test_official_pdf_result_url_uses_verified_result_path(self):
        from tjk_analiz import official_pdf_result_url

        self.assertEqual(
            official_pdf_result_url("IZMIR", "24-12-2026"),
            "https://medya-cdn.tjk.org/raporftp/TJKPDF/2026/2026-12-24/"
            "PDFOzetSonuc/GunlukYarisSonuclari/24.12.2026-%C4%B0zmir-GunlukYarisSonuclari-TR.pdf",
        )
        self.assertIn(
            "24.12.2026-%C4%B0stanbul-",
            official_pdf_result_url("ISTANBUL", "24-12-2026"),
        )

    def test_official_pdf_result_url_rejects_unknown_track_and_bad_date(self):
        from tjk_analiz import official_pdf_result_url

        with self.assertRaisesRegex(ValueError, "desteklenmeyen hipodrom"):
            official_pdf_result_url("DIYARBAKIR", "24-12-2026")
        with self.assertRaisesRegex(ValueError, "GG-AA-YYYY"):
            official_pdf_result_url("ADANA", "2026-12-24")

    def test_result_pdf_parser_rejects_non_pdf_payload(self):
        from tjk_analiz import parse_pdf_race_results

        with self.assertRaisesRegex(ValueError, "geçerli bir PDF"):
            parse_pdf_race_results(b"<html>not a pdf</html>", "IZMIR", "24.12.2026")

    def test_official_pdf_program_url_rejects_unknown_track_and_bad_date(self):
        from tjk_analiz import official_pdf_program_url

        with self.assertRaisesRegex(ValueError, "desteklenmeyen hipodrom"):
            official_pdf_program_url("DIYARBAKIR", "24-12-2026")
        with self.assertRaisesRegex(ValueError, "GG-AA-YYYY"):
            official_pdf_program_url("ADANA", "2026-12-24")

    def test_official_tjk_embedded_number_table_is_recognized_and_parsed(self):
        from bs4 import BeautifulSoup
        from tjk_analiz import is_horse_table, parse_horse_row

        html = """
        <table>
          <tr><th>At</th><th>Yaş / Don / Cinsiyet</th><th>Kilo</th>
              <th>Jokey</th><th>Start</th><th>H.P.</th><th>Son 6 Y.</th></tr>
          <tr><td>1 ALTINBORA</td><td>3y ke</td><td>57.5</td>
              <td>Ö. Yıldırım</td><td>1</td><td>85</td><td>203232</td></tr>
          <tr><td>2 ASALAT SAHİBİ</td><td>3y ae</td><td>56</td>
              <td>M. Çelik</td><td>2</td><td>72</td><td>114162</td></tr>
        </table>
        """
        table = BeautifulSoup(html, "html.parser").find("table")
        self.assertTrue(is_horse_table(table))
        headers = [cell.get_text(" ", strip=True) for cell in table.find("tr").find_all(["th", "td"], recursive=False)]
        horse = parse_horse_row(table.find_all("tr")[1], headers)
        self.assertEqual(horse["number"], 1)
        self.assertEqual(horse["name"], "ALTINBORA")
        self.assertEqual(horse["weight"], 57.5)
        self.assertEqual(horse["hp"], 85)
        self.assertEqual(horse["form"], [2, 0, 3, 2, 3, 2])

    def test_unrelated_at_table_without_form_or_hp_is_not_horse_table(self):
        from bs4 import BeautifulSoup
        from tjk_analiz import is_horse_table

        table = BeautifulSoup(
            "<table><tr><th>At</th><th>Kilo</th><th>Fiyat</th></tr>"
            "<tr><td>1 HORSE A</td><td>57</td><td>10</td></tr></table>",
            "html.parser",
        ).find("table")
        self.assertFalse(is_horse_table(table))

    def test_horse_row_parser_rejects_rows_with_missing_cells(self):
        from bs4 import BeautifulSoup
        from tjk_analiz import parse_horse_row

        row = BeautifulSoup(
            "<tr><td>1</td><td>HORSE A(1)</td><td>1-2</td></tr>",
            "html.parser",
        ).find("tr")
        self.assertIsNone(
            parse_horse_row(row, ["No", "At İsmi", "HP", "Form"])
        )

    def test_horse_row_parser_rejects_fractional_horse_numbers(self):
        from bs4 import BeautifulSoup
        from tjk_analiz import parse_horse_row

        row = BeautifulSoup(
            "<tr><td>1.5</td><td>HORSE A(1)</td><td>80</td><td>1-2</td></tr>",
            "html.parser",
        ).find("tr")
        self.assertIsNone(
            parse_horse_row(row, ["No", "At İsmi", "HP", "Form"])
        )

    def test_result_parser_reads_official_finish_positions_and_horse_numbers(self):
        from tjk_analiz import parse_race_results

        html = """
        <table>
          <tr><th>S</th><th>At</th><th>Drce</th></tr>
          <tr><td>1</td><td>SPIC AND SPAN(8)</td><td>1.21.58</td></tr>
          <tr><td>2</td><td>GENERAL SHERMAN(1)</td><td>1.21.69</td></tr>
          <tr><td>3</td><td>LEVERO(4)</td><td>1.22.04</td></tr>
        </table>
        """
        rows = parse_race_results(html)
        self.assertEqual(
            [(row["position"], row["number"]) for row in rows],
            [(1, 8), (2, 1), (3, 4)],
        )

    def test_result_parser_does_not_match_owner_column_as_finish_position(self):
        from tjk_analiz import parse_race_results

        html = """
        <table>
          <tr><th>Sahip</th><th>Sıra</th><th>At</th></tr>
          <tr><td>OWNER A</td><td>1</td><td>HORSE A(1)</td></tr>
          <tr><td>OWNER B</td><td>2</td><td>HORSE B(2)</td></tr>
        </table>
        """
        rows = parse_race_results(html)
        self.assertEqual(
            [(row["position"], row["number"]) for row in rows],
            [(1, 1), (2, 2)],
        )

    def test_result_parser_rejects_ambiguous_finish_position_text(self):
        from tjk_analiz import parse_race_results

        html = """
        <table>
          <tr><th>Sıra</th><th>At</th></tr>
          <tr><td>1/2</td><td>Winner (3)</td></tr>
          <tr><td>2</td><td>Runner Up (8)</td></tr>
        </table>
        """
        self.assertIsNone(parse_race_results(html))

    def test_result_parser_rejects_duplicate_or_incomplete_rows(self):
        from tjk_analiz import parse_race_results

        duplicate = """
        <table><tr><th>S</th><th>At</th></tr>
        <tr><td>1</td><td>HORSE A(1)</td></tr>
        <tr><td>1</td><td>HORSE B(2)</td></tr></table>
        """
        incomplete = """
        <table><tr><th>S</th><th>At</th></tr>
        <tr><td>K</td><td>HORSE A(1)</td></tr></table>
        """
        self.assertIsNone(parse_race_results(duplicate))
        self.assertIsNone(parse_race_results(incomplete))

    def test_prediction_evaluation_scores_winner_pair_and_coupon_legs(self):
        from tjk_analiz import evaluate_prediction_snapshot

        snapshot = {
            "horses": [
                {"number": 3},
                {"number": 8},
                {"number": 1},
                {"number": 4},
            ],
            "ordered_pair": {
                "first": 3,
                "second": 8,
                "alternative": 1,
            },
            "sixfold_legs": [
                {"coupon_number": 1, "race_number": 1,
                 "selected_numbers": [3, 8]},
            ],
        }
        results = [
            {"position": 1, "number": 3},
            {"position": 2, "number": 8},
            {"position": 3, "number": 1},
            {"position": 4, "number": 4},
        ]
        evaluation = evaluate_prediction_snapshot(snapshot, results)
        self.assertEqual(evaluation["winner_number"], 3)
        self.assertEqual(evaluation["winner_prediction_rank"], 1)
        self.assertTrue(evaluation["winner_in_top3"])
        self.assertTrue(evaluation["ordered_pair"]["exact_ordered_pair"])
        self.assertEqual(evaluation["sixfold_coupons"][0]["hit_legs"], 1)
        self.assertEqual(evaluation["sixfold_coupons"][0]["evaluated_legs"], 1)
        self.assertIsNone(evaluation["sixfold_coupons"][0]["all_legs_hit"])

    def test_prediction_evaluation_requires_six_consecutive_races_for_full_coupon(self):
        from tjk_analiz import evaluate_prediction_snapshot

        snapshot = {
            "race_number": 3,
            "horses": [{"number": 3}, {"number": 8}],
            "sixfold_legs": [{
                "coupon_number": 1,
                "start_number": 1,
                "race_number": 2,
                "selected_numbers": [3],
            }, {
                "coupon_number": 1,
                "start_number": 1,
                "race_number": 3,
                "selected_numbers": [3],
            }],
        }
        results = [
            {"position": 1, "number": 3},
            {"position": 2, "number": 8},
        ]
        evaluation = evaluate_prediction_snapshot(snapshot, results)
        self.assertEqual(evaluation["sixfold_coupons"], [{
            "start_number": 1,
            "coupon_number": 1,
            "evaluated_legs": 1,
            "hit_legs": 1,
            "all_legs_hit": None,
            "complete": False,
            "legs": [{
                "start_number": 1,
                "race_number": 3,
                "winner": 3,
                "hit": True,
            }],
        }])

    def test_prediction_evaluation_deduplicates_identical_coupon_legs_and_rejects_conflicts(self):
        from tjk_analiz import evaluate_prediction_snapshot

        base = {
            "race_number": 1,
            "horses": [{"number": 3}, {"number": 8}],
            "sixfold_legs": [
                {"coupon_number": 1, "start_number": 1, "race_number": 1,
                 "selected_numbers": [3, 8]},
                {"coupon_number": 1, "start_number": 1, "race_number": 1,
                 "selected_numbers": [8, 3]},
            ],
        }
        results = [
            {"position": 1, "number": 3},
            {"position": 2, "number": 8},
        ]
        evaluation = evaluate_prediction_snapshot(base, results)
        self.assertEqual(evaluation["sixfold_coupons"][0]["evaluated_legs"], 1)

        base["sixfold_legs"][1]["selected_numbers"] = [8]
        evaluation = evaluate_prediction_snapshot(base, results)
        self.assertEqual(evaluation["sixfold_coupons"], [])

    def test_missing_ordered_pair_alternative_is_not_counted_as_a_miss(self):
        from tjk_analiz import evaluate_prediction_snapshot

        snapshot = {
            "horses": [{"number": 3}, {"number": 8}],
            "ordered_pair": {"first": 3, "second": 8, "alternative": None},
            "sixfold_legs": [],
        }
        results = [
            {"position": 1, "number": 3},
            {"position": 2, "number": 8},
        ]
        evaluation = evaluate_prediction_snapshot(snapshot, results)
        self.assertTrue(evaluation["ordered_pair"]["first_finished_first"])
        self.assertTrue(evaluation["ordered_pair"]["exact_ordered_pair"])
        self.assertIsNone(evaluation["ordered_pair"]["alternative_finished_second"])

    def test_prediction_evaluation_rejects_duplicate_ranked_horse_numbers(self):
        from tjk_analiz import evaluate_prediction_snapshot

        snapshot = {
            "horses": [{"number": 3}, {"number": 3}],
            "sixfold_legs": [],
        }
        results = [
            {"position": 1, "number": 3},
            {"position": 2, "number": 8},
        ]
        self.assertIsNone(evaluate_prediction_snapshot(snapshot, results))

    def test_prediction_evaluation_rejects_any_malformed_ranked_horse(self):
        from tjk_analiz import evaluate_prediction_snapshot

        results = [
            {"position": 1, "number": 3},
            {"position": 2, "number": 8},
        ]
        malformed_entries = [
            None,
            {},
            {"number": True},
            {"number": 0},
            {"number": "8"},
        ]
        for malformed in malformed_entries:
            with self.subTest(malformed=malformed):
                snapshot = {
                    "horses": [{"number": 3}, {"number": 8}, malformed],
                    "sixfold_legs": [],
                }
                self.assertIsNone(
                    evaluate_prediction_snapshot(snapshot, results)
                )

    def test_prediction_evaluation_does_not_score_invalid_ordered_pair(self):
        from tjk_analiz import evaluate_prediction_snapshot

        snapshot = {
            "horses": [{"number": 3}, {"number": 8}],
            "ordered_pair": {"first": 3, "second": 3, "alternative": 8},
            "sixfold_legs": [],
        }
        results = [
            {"position": 1, "number": 3},
            {"position": 2, "number": 8},
        ]
        evaluation = evaluate_prediction_snapshot(snapshot, results)
        self.assertIsNone(evaluation["ordered_pair"])

    def test_prediction_evaluation_rejects_invalid_result_data(self):
        from tjk_analiz import evaluate_prediction_snapshot

        self.assertIsNone(evaluate_prediction_snapshot(
            {"horses": [{"number": 1}]},
            [{"position": 1, "number": 1}],
        ))
        self.assertIsNone(evaluate_prediction_snapshot(
            {"horses": [{"number": 1}]},
            [{"position": 1, "number": 1},
             {"position": 1, "number": 2}],
        ))



    def test_sixfold_aggregation_rejects_tampered_published_evaluation(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import (
            aggregate_sixfold_coupon_results,
            evaluate_prediction_snapshot,
        )

        now = datetime(2026, 12, 23, 18, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        snapshot = {
            "race_number": 1,
            "horses": [
                {"number": 1, "name": "ALPHA"},
                {"number": 2, "name": "BETA"},
            ],
            "sixfold_legs": [{
                "coupon_number": 1,
                "start_number": 1,
                "race_number": 1,
                "selected_numbers": [2],
            }],
        }
        finish_order = [
            {"position": 1, "number": 1, "name": "ALPHA"},
            {"position": 2, "number": 2, "name": "BETA"},
        ]
        evaluation = evaluate_prediction_snapshot(
            snapshot, finish_order, archive_race_number=1
        )
        self.assertIsNotNone(evaluation)
        tampered = dict(evaluation)
        tampered["winner_number"] = 2
        snapshot["published_result"] = {
            "finish_order": finish_order,
            "evaluation": tampered,
        }

        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            summaries = aggregate_sixfold_coupon_results(
                "ankara", now, root=root
            )
            self.assertEqual(summaries, [])


    def test_sixfold_aggregation_waits_for_all_six_races(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import aggregate_sixfold_coupon_results

        now = datetime(2026, 12, 23, 18, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            for race_number in range(1, 5):
                snapshot = {
                    "race_number": race_number,
                    "sixfold_legs": [{
                        "coupon_number": 1,
                        "race_number": race_number,
                        "selected_numbers": [race_number],
                    }],
                    "published_result": {
                        "evaluation": {"winner_number": race_number}
                    },
                }
                with open(
                    os.path.join(directory, f"{race_number:02d}.json"),
                    "w",
                    encoding="utf-8",
                ) as file:
                    json.dump(snapshot, file)

            partial = aggregate_sixfold_coupon_results(
                "ankara", now, root=root
            )
            self.assertEqual(partial[0]["evaluated_legs"], 4)
            self.assertFalse(partial[0]["complete"])
            self.assertIsNone(partial[0]["all_legs_hit"])

            for race_number in (5, 6):
                snapshot = {
                    "race_number": race_number,
                    "sixfold_legs": [{
                        "coupon_number": 1,
                        "race_number": race_number,
                        "selected_numbers": [race_number + 10],
                    }],
                    "published_result": {
                        "evaluation": {"winner_number": race_number}
                    },
                }
                with open(
                    os.path.join(directory, f"{race_number:02d}.json"),
                    "w",
                    encoding="utf-8",
                ) as file:
                    json.dump(snapshot, file)

            complete = aggregate_sixfold_coupon_results(
                "ankara", now, root=root
            )
            self.assertEqual(complete[0]["evaluated_legs"], 6)
            self.assertTrue(complete[0]["complete"])
            self.assertEqual(complete[0]["hit_legs"], 4)
            self.assertFalse(complete[0]["all_legs_hit"])

            with open(
                os.path.join(directory, "coupons.json"),
                encoding="utf-8",
            ) as file:
                saved = json.load(file)
            self.assertEqual(saved["coupons"][0]["missed_legs"], 2)

    def test_historical_performance_excludes_malformed_coupon_pick_lists(self):
        import json
        import os
        import tempfile
        from tjk_analiz import aggregate_prediction_performance

        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            snapshot = {
                "race_number": 1,
                "sixfold_legs": [{
                    "start_number": 1,
                    "coupon_number": 1,
                    "race_number": 1,
                    "selected_numbers": [4, "invalid"],
                }],
                "published_result": {
                    "evaluation": {
                        "winner_number": 4,
                        "winner_prediction_rank": 1,
                        "ordered_pair": None,
                    }
                },
            }
            with open(
                os.path.join(directory, "01.json"),
                "w",
                encoding="utf-8",
            ) as file:
                json.dump(snapshot, file)

            metrics = aggregate_prediction_performance(root)
            self.assertEqual(metrics["overall"]["evaluated_races"], 1)
            self.assertEqual(metrics["overall"]["sixfold_leg_sample"], 0)
            self.assertEqual(metrics["overall"]["complete_coupons"], 0)

    def test_historical_performance_aggregates_only_evaluated_archives(self):
        import json
        import os
        import tempfile
        from tjk_analiz import aggregate_prediction_performance, format_prediction_performance

        with tempfile.TemporaryDirectory() as root:
            fixtures = [
                ("2026-12-22", "ankara", 1, 8, 1, True, True, [8, 2]),
                ("2026-12-22", "ankara", 2, 4, 4, False, False, [1, 2]),
                ("2026-12-23", "adana", 1, 7, 2, True, False, [7, 3]),
            ]
            for date_name, track, race, winner, rank, first_hit, exact_hit, picks in fixtures:
                directory = os.path.join(root, date_name, track)
                os.makedirs(directory, exist_ok=True)
                snapshot = {
                    "race_number": race,
                    "sixfold_legs": [{
                        "coupon_number": 1,
                        "race_number": race,
                        "selected_numbers": picks,
                    }],
                    "published_result": {
                        "evaluation": {
                            "winner_number": winner,
                            "winner_prediction_rank": rank,
                            "ordered_pair": {
                                "first_finished_first": first_hit,
                                "exact_ordered_pair": exact_hit,
                                "alternative_finished_second": False,
                            },
                        }
                    },
                }
                with open(os.path.join(directory, f"{race:02d}.json"), "w", encoding="utf-8") as file:
                    json.dump(snapshot, file)
            # Sonuçsuz arşiv örnekleme dahil edilmemeli.
            with open(os.path.join(root, "2026-12-23", "adana", "02.json"), "w", encoding="utf-8") as file:
                json.dump({"horses": [{"number": 1}]}, file)
            # Bozuk JSON sessizce atlanmalı.
            with open(os.path.join(root, "2026-12-23", "adana", "03.json"), "w", encoding="utf-8") as file:
                file.write("{broken")

            metrics = aggregate_prediction_performance(root)
            overall = metrics["overall"]
            self.assertEqual(overall["evaluated_races"], 3)
            self.assertEqual(overall["top3_hits"], 2)
            self.assertEqual(overall["top5_hits"], 3)
            self.assertEqual(overall["winner_rank_sample"], 3)
            self.assertEqual(overall["winner_rank_sum"], 7)
            self.assertEqual(overall["winner_not_ranked"], 0)
            self.assertAlmostEqual(
                overall["winner_reciprocal_rank_sum"] / 3,
                (1 + 0.25 + 0.5) / 3,
            )
            self.assertEqual(
                overall["confidence_cohorts"]["low"]["sample"], 0
            )
            self.assertEqual(overall["pair_first_sample"], 3)
            self.assertEqual(overall["pair_first_hits"], 2)
            self.assertEqual(overall["pair_exact_hits"], 1)
            self.assertEqual(overall["sixfold_leg_sample"], 3)
            self.assertEqual(overall["sixfold_leg_hits"], 2)
            self.assertEqual(metrics["tracks"]["ankara"]["evaluated_races"], 2)
            report = "\n".join(format_prediction_performance(metrics))
            self.assertIn("Sonuçla eşleşen koşu: 3", report)
            self.assertIn("Altılı ayak isabeti: 2/3", report)

    def test_historical_performance_handles_empty_and_partial_samples(self):
        import json
        import os
        import tempfile
        from tjk_analiz import aggregate_prediction_performance, format_prediction_performance

        with tempfile.TemporaryDirectory() as root:
            empty = aggregate_prediction_performance(root)
            report = "\n".join(format_prediction_performance(empty))
            self.assertIn("başarı oranı hesaplanmadı", report)

            directory = os.path.join(root, "2026-12-23", "bursa")
            os.makedirs(directory)
            snapshot = {
                "race_number": 1,
                "sixfold_legs": [
                    {"coupon_number": 5, "race_number": 1, "selected_numbers": [2]}
                ],
                "published_result": {
                    "evaluation": {
                        "winner_number": 2,
                        "winner_prediction_rank": 1,
                        "ordered_pair": None,
                    }
                },
            }
            with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as file:
                json.dump(snapshot, file)
            partial = aggregate_prediction_performance(root)["overall"]
            self.assertEqual(partial["evaluated_races"], 1)
            self.assertEqual(partial["complete_coupons"], 0)
            self.assertEqual(partial["successful_complete_coupons"], 0)
            self.assertEqual(partial["pair_exact_sample"], 0)

    def test_sixfold_aggregation_rejects_malformed_and_duplicate_selections(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import aggregate_sixfold_coupon_results

        now = datetime(2026, 12, 23, 18, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        for selected in ([4, "bad"], [4, 4], [True, 4], []):
            with self.subTest(selected=selected), tempfile.TemporaryDirectory() as root:
                directory = os.path.join(root, "2026-12-23", "ankara")
                os.makedirs(directory)
                snapshot = {
                    "race_number": 1,
                    "sixfold_legs": [{
                        "coupon_number": 1,
                        "start_number": 1,
                        "race_number": 1,
                        "selected_numbers": selected,
                    }],
                    "published_result": {
                        "evaluation": {"winner_number": 4}
                    },
                }
                with open(
                    os.path.join(directory, "01.json"),
                    "w",
                    encoding="utf-8",
                ) as file:
                    json.dump(snapshot, file)

                summaries = aggregate_sixfold_coupon_results(
                    "ankara", now, root=root
                )
                self.assertEqual(summaries, [])

    def test_sixfold_aggregation_rejects_conflicting_same_race_leg(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import aggregate_sixfold_coupon_results

        now = datetime(2026, 12, 23, 18, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            snapshot = {
                "race_number": 1,
                "sixfold_legs": [
                    {"coupon_number": 2, "race_number": 1,
                     "selected_numbers": [4]},
                    {"coupon_number": 2, "race_number": 1,
                     "selected_numbers": [4, 5]},
                ],
                "published_result": {
                    "evaluation": {"winner_number": 4}
                },
            }
            with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            summary = aggregate_sixfold_coupon_results(
                "ankara", now, root=root
            )
            # Different selections are not an identical duplicate, even if
            # both include the eventual winner; the coupon is ambiguous.
            self.assertEqual(summary, [])

    def test_published_result_is_attached_to_prediction_once(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import archive_race_result

        now = datetime(2026, 12, 23, 16, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        snapshot = {
            "horses": [
                {"number": 8, "name": "TOP"},
                {"number": 1, "name": "SECOND"},
            ],
            "ordered_pair": {"first": 8, "second": 1, "alternative": None},
            "sixfold_legs": [],
            "result_status": "pending",
            "result_last_error": "old temporary error",
            "result_expired_at": "stale-expiry-marker",
        }
        results = [
            {"position": 1, "number": 8, "name": "TOP(8)"},
            {"position": 2, "number": 1, "name": "SECOND(1)"},
        ]
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            path = os.path.join(directory, "01.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            first = archive_race_result(
                "ankara", "23-aralik-2026", 1, results, now, root=root
            )
            second = archive_race_result(
                "ankara", "23-aralik-2026", 1, results, now, root=root
            )
            self.assertTrue(first)
            self.assertFalse(second)

            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertIn("published_result", saved)
            self.assertEqual(saved["result_status"], "matched")
            self.assertNotIn("result_last_error", saved)
            self.assertNotIn("result_expired_at", saved)
            self.assertIn("result_matched_at", saved)
            self.assertTrue(
                saved["published_result"]["evaluation"]["ordered_pair"][
                    "exact_ordered_pair"
                ]
            )

    def test_published_result_rejects_snapshot_race_identity_mismatch(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import archive_race_result

        now = datetime(2026, 12, 23, 16, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        snapshot = {
            "race_number": 2,
            "horses": [
                {"number": 8, "name": "TOP"},
                {"number": 1, "name": "SECOND"},
            ],
            "sixfold_legs": [],
        }
        results = [
            {"position": 1, "number": 8, "name": "TOP(8)"},
            {"position": 2, "number": 1, "name": "SECOND(1)"},
        ]
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            path = os.path.join(directory, "01.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            matched = archive_race_result(
                "ankara", "23-aralik-2026", 1, results, now, root=root
            )
            self.assertFalse(matched)
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertNotIn("published_result", saved)


    def test_legacy_coupon_leg_uses_archive_race_identity_during_evaluation(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import archive_race_result

        now = datetime(2026, 12, 23, 16, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        snapshot = {
            "horses": [{"number": 8, "name": "TOP"}, {"number": 1, "name": "SECOND"}],
            "sixfold_legs": [{
                "coupon_number": 1,
                "start_number": 1,
                "selected_numbers": [8],
            }],
        }
        results = [
            {"position": 1, "number": 8, "name": "TOP(8)"},
            {"position": 2, "number": 1, "name": "SECOND(1)"},
        ]
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            path = os.path.join(directory, "03.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            matched = archive_race_result(
                "ankara", "23-aralik-2026", 3, results, now, root=root
            )
            self.assertTrue(matched)
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            coupons = saved["published_result"]["evaluation"]["sixfold_coupons"]
            self.assertEqual(len(coupons), 1)
            self.assertEqual(coupons[0]["evaluated_legs"], 1)
            self.assertEqual(coupons[0]["legs"][0]["race_number"], 3)
            self.assertTrue(coupons[0]["legs"][0]["hit"])

    def test_legacy_coupon_leg_rejects_conflicting_explicit_race_identity(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import archive_race_result

        now = datetime(2026, 12, 23, 16, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        snapshot = {
            "horses": [{"number": 8, "name": "TOP"}, {"number": 1, "name": "SECOND"}],
            "sixfold_legs": [{
                "coupon_number": 1,
                "start_number": 1,
                "race_number": 2,
                "selected_numbers": [8],
            }],
        }
        results = [
            {"position": 1, "number": 8, "name": "TOP(8)"},
            {"position": 2, "number": 1, "name": "SECOND(1)"},
        ]
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            path = os.path.join(directory, "03.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            matched = archive_race_result(
                "ankara", "23-aralik-2026", 3, results, now, root=root
            )
            self.assertTrue(matched)
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            coupons = saved["published_result"]["evaluation"]["sixfold_coupons"]
            self.assertEqual(coupons, [])

    def test_published_result_rejects_impossible_prediction_date(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import archive_race_result

        now = datetime(2026, 12, 23, 16, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        snapshot = {"horses": [{"number": 8}, {"number": 1}], "sixfold_legs": []}
        results = [
            {"position": 1, "number": 8},
            {"position": 2, "number": 1},
        ]
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-02-30", "ankara")
            os.makedirs(directory)
            path = os.path.join(directory, "01.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            matched = archive_race_result(
                "ankara",
                "23-subat-2026",
                1,
                results,
                now,
                root=root,
                prediction_date="2026-02-30",
            )
            self.assertFalse(matched)
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertNotIn("published_result", saved)

    def test_published_result_rejects_boolean_race_number(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import archive_race_result

        now = datetime(2026, 12, 23, 16, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        snapshot = {"horses": [{"number": 8}, {"number": 1}], "sixfold_legs": []}
        results = [
            {"position": 1, "number": 8},
            {"position": 2, "number": 1},
        ]
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            path = os.path.join(directory, "01.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            matched = archive_race_result(
                "ankara", "23-aralik-2026", True, results, now, root=root
            )
            self.assertFalse(matched)
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertNotIn("published_result", saved)


    def test_pre_race_archive_validates_sixfold_coupon_integrity(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import archive_pre_race_predictions

        now = datetime(2026, 12, 23, 10, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        races = [
            {"number": number, "time": "14:30", "data_warning": "", "horses": []}
            for number in range(2, 8)
        ]
        valid_coupon = {
            "coupon_number": 1,
            "start_number": 2,
            "races": races,
            "picks": [[{"number": number + 10}] for number in range(2, 8)],
        }
        with tempfile.TemporaryDirectory() as root:
            archived = archive_pre_race_predictions(
                "ankara", races, [valid_coupon], None, now, root=root
            )
            self.assertEqual(archived, 6)
            for number in range(2, 8):
                path = os.path.join(
                    root, "2026-12-23", "ankara", f"{number:02d}.json"
                )
                with open(path, encoding="utf-8") as file:
                    snapshot = json.load(file)
                self.assertEqual(len(snapshot["sixfold_legs"]), 1)
                leg = snapshot["sixfold_legs"][0]
                self.assertEqual(leg["coupon_number"], 1)
                self.assertEqual(leg["start_number"], 2)
                self.assertEqual(leg["race_number"], number)
                self.assertEqual(leg["selected_numbers"], [number + 10])

        malformed_coupon = {
            "coupon_number": 1,
            "start_number": 2,
            "races": races,
            "picks": [[{"number": number + 10}] for number in range(2, 7)],
        }
        with tempfile.TemporaryDirectory() as root:
            archive_pre_race_predictions(
                "ankara", races, [malformed_coupon], None, now, root=root
            )
            for number in range(2, 8):
                path = os.path.join(
                    root, "2026-12-23", "ankara", f"{number:02d}.json"
                )
                with open(path, encoding="utf-8") as file:
                    snapshot = json.load(file)
                self.assertEqual(snapshot["sixfold_legs"], [])

    def test_pre_race_snapshot_is_archived_once_and_not_overwritten(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import archive_pre_race_predictions

        race = {
            "number": 1,
            "time": "14:30",
            "source": "https://example.test/race",
            "data_warning": "",
            "horses": [
                {"number": 2, "name": "TOP", "score": 80.0,
                 "hp": 90, "form": [1, 2], "data_confidence": 90.0},
                {"number": 3, "name": "NEXT", "score": 75.0,
                 "hp": 80, "form": [2, 1], "data_confidence": 85.0},
            ],
        }
        now = datetime(2026, 12, 23, 10, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            count = archive_pre_race_predictions(
                "istanbul", [race], [], None, now, root=root
            )
            self.assertEqual(count, 1)
            path = os.path.join(root, "2026-12-23", "istanbul", "01.json")
            with open(path, encoding="utf-8") as file:
                first = json.load(file)

            race["horses"][0]["score"] = 99.0
            second_count = archive_pre_race_predictions(
                "istanbul", [race], [], None, now, root=root
            )
            self.assertEqual(second_count, 0)
            with open(path, encoding="utf-8") as file:
                second = json.load(file)
            self.assertEqual(second["horses"][0]["score"], first["horses"][0]["score"])

    def test_pre_race_snapshot_skips_started_and_unreliable_races(self):
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import archive_pre_race_predictions

        now = datetime(2026, 12, 23, 15, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        races = [
            {"number": 1, "time": "14:30", "data_warning": "",
             "horses": []},
            {"number": 2, "time": "16:00", "data_warning": "Eksik at verisi",
             "horses": []},
            {"number": 3, "time": "16:30", "data_warning": "",
             "horses": []},
        ]
        with tempfile.TemporaryDirectory() as root:
            count = archive_pre_race_predictions(
                "istanbul", races, [], None, now, root=root
            )
            self.assertEqual(count, 1)

    def test_pre_race_archive_rejects_malformed_ordered_pair_numbers(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import archive_pre_race_predictions

        now = datetime(2026, 12, 23, 10, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        race = {
            "number": 1, "time": "14:30", "data_warning": "",
            "horses": [],
        }
        malformed_pairs = [
            {
                "race": race,
                "first": {"number": True},
                "second": {"number": 2},
                "alternative": {"number": 3},
            },
            {
                "race": race,
                "first": {"number": 1},
                "second": {"number": 1},
                "alternative": {"number": 3},
            },
            {
                "race": {"number": True},
                "first": {"number": 1},
                "second": {"number": 2},
                "alternative": {"number": 3},
            },
        ]

        for pair in malformed_pairs:
            with tempfile.TemporaryDirectory() as root:
                archived = archive_pre_race_predictions(
                    "ankara", [race], [], pair, now, root=root
                )
                self.assertEqual(archived, 1)
                path = os.path.join(root, "2026-12-23", "ankara", "01.json")
                with open(path, encoding="utf-8") as file:
                    snapshot = json.load(file)
                self.assertIsNone(snapshot["ordered_pair"])

    def test_ordered_pair_preserves_first_and_second_order(self):
        horses = [
            {"number": 3, "name": "FIRST", "score": 80.0,
             "hp": 90, "form": [1, 2, 1], "reliability": 90.0},
            {"number": 5, "name": "SECOND", "score": 76.0,
             "hp": 85, "form": [2, 1, 2], "reliability": 90.0},
            {"number": 7, "name": "ALTERNATIVE", "score": 70.0,
             "hp": 80, "form": [3, 2, 3], "reliability": 90.0},
        ]
        pair = strongest_ordered_pair([{"number": 4, "horses": horses}])
        self.assertIsNotNone(pair)
        self.assertEqual(pair["first"]["name"], "FIRST")
        self.assertEqual(pair["second"]["name"], "SECOND")
        self.assertEqual(pair["alternative"]["name"], "ALTERNATIVE")

    def test_ordered_pair_rejects_incomplete_data(self):
        horses = [
            {"number": 3, "name": "FIRST", "score": 80.0,
             "hp": 90, "form": [1, 2], "reliability": 90.0},
            {"number": 5, "name": "SECOND", "score": 76.0,
             "hp": 85, "form": [2, 1], "reliability": 90.0},
            {"number": 7, "name": "MISSING HP", "score": 99.0,
             "hp": None, "form": [1, 1], "reliability": 100.0},
            {"number": 8, "name": "ALTERNATIVE", "score": 70.0,
             "hp": 80, "form": [3, 2], "reliability": 90.0},
        ]
        pair = strongest_ordered_pair([{"number": 4, "horses": horses}])
        self.assertIsNotNone(pair)
        self.assertEqual(pair["alternative"]["name"], "ALTERNATIVE")
        self.assertNotEqual(pair["alternative"]["name"], "MISSING HP")

    def test_ordered_pair_rejects_large_leader_gap(self):
        horses = [
            {"number": 3, "name": "FIRST", "score": 90.0,
             "hp": 90, "form": [1, 2], "reliability": 90.0},
            {"number": 5, "name": "SECOND", "score": 60.0,
             "hp": 85, "form": [2, 1], "reliability": 90.0},
            {"number": 7, "name": "ALTERNATIVE", "score": 58.0,
             "hp": 80, "form": [3, 2], "reliability": 90.0},
        ]
        self.assertIsNone(
            strongest_ordered_pair([{"number": 4, "horses": horses}])
        )

    def test_incomplete_horse_is_not_shown_in_main_top_five(self):
        race = {
            "number": 7,
            "time": "17:30",
            "distance": "1400 m",
            "surface": "Kum",
            "data_warning": None,
            "horses": [
                {
                    "number": 1, "name": "VALID HORSE", "score": 56.2,
                    "hp": 42, "form": [2, 1],
                    "data_confidence": 79.0,
                },
                {
                    "number": 5, "name": "MISSING HP", "score": 49.0,
                    "hp": None, "form": [5],
                    "data_confidence": 50.0,
                },
                {
                    "number": 8, "name": "NO SCORE DATA", "score": None,
                    "hp": None, "form": [],
                    "data_confidence": 0.0,
                },
            ],
        }
        report = format_report("TEST", [race], [], [], None)
        main_section = report.split("⚠️ EKSİK VERİ", 1)[0]
        self.assertIn("VALID HORSE", main_section)
        self.assertNotIn("MISSING HP", main_section)
        self.assertIn("MISSING HP", report)
        self.assertIn("NO SCORE DATA", report)
        self.assertIn("Ana seçim dışı", report)
        self.assertIn(
            "Veri kapsamı: 1/3 at ana sıralamaya uygun; 2 at dışarıda "
            "(HP eksik/geçersiz: 2, form yetersiz: 2; "
            "neden sayımları aynı at için çakışabilir).",
            report,
        )


    def test_filter_upcoming_sixfold_starts_excludes_started_and_unknown_races(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        now = datetime(2026, 12, 29, 16, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        races = [
            {"number": 1, "time": "15:30"},
            {"number": 2, "time": "16:30"},
            {"number": 3, "time": "not-known"},
        ]
        self.assertEqual(
            tjk_analiz.filter_upcoming_sixfold_starts(
                races, [1, 2, 3, 4], now
            ),
            [2],
        )

    def test_live_report_hides_started_race_picks_and_pair(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        now = datetime(2026, 12, 29, 16, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        horses = [
            {"number": 1, "name": "PAST WINNER", "score": 80.0,
             "hp": 90, "form": [1, 2], "reliability": 90.0,
             "data_confidence": 90.0},
            {"number": 2, "name": "PAST SECOND", "score": 78.0,
             "hp": 85, "form": [2, 1], "reliability": 90.0,
             "data_confidence": 90.0},
            {"number": 3, "name": "PAST THIRD", "score": 76.0,
             "hp": 80, "form": [3, 2], "reliability": 90.0,
             "data_confidence": 90.0},
        ]
        race = {
            "number": 1, "time": "15:30", "distance": "1200 m",
            "surface": "Kum", "horses": horses,
        }
        coupon = {
            "coupon_number": 1, "start_number": 1,
            "races": [race], "picks": [[]], "combinations": 1,
            "cost": 1.25, "budget": 100.0, "remaining": 98.75,
        }
        pair = {
            "race": race, "first": horses[0], "second": horses[1],
            "alternative": horses[2],
        }

        report = format_report(
            "TEST", [race], [1], [coupon], pair, now=now
        )

        self.assertIn("Koşu saati geçti", report)
        self.assertNotIn("PAST WINNER", report)
        self.assertNotIn("1. ALTILI GANYAN", report)
        self.assertNotIn("EN GÜÇLÜ SIRALI İKİLİ", report)
        self.assertIn("Saati geçmiş koşu içeren kuponlar", report)

    def test_live_report_keeps_future_race_picks(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        now = datetime(2026, 12, 29, 15, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        race = {
            "number": 2, "time": "16:30", "distance": "1200 m",
            "surface": "Kum",
            "horses": [{
                "number": 1, "name": "UPCOMING HORSE", "score": 60.0,
                "hp": 50, "form": [1, 2], "data_confidence": 90.0,
            }],
        }
        report = format_report("TEST", [race], [], [], None, now=now)
        self.assertIn("UPCOMING HORSE", report)
        self.assertNotIn("Koşu saati geçti", report)

    def test_race_is_upcoming_rejects_invalid_time_and_naive_clock(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        now = datetime(2026, 12, 29, 15, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        self.assertFalse(tjk_analiz.race_is_upcoming({"time": "25:99"}, now))
        self.assertFalse(tjk_analiz.race_is_upcoming({"time": "16:00"}, datetime(2026, 12, 29, 15, 0)))

    def test_report_describes_actual_scoring_components_and_source(self):
        race = {
            "number": 1,
            "time": "12:00",
            "distance": "1200 m",
            "surface": "Kum",
            "horses": [{
                "number": 1,
                "name": "TEST HORSE",
                "score": 60.0,
                "hp": 50,
                "form": [1, 2],
                "weight": 56.0,
                "data_confidence": 90.0,
            }],
        }
        official_pdf = format_report(
            "TEST", [race], [], [], None, source_kind="PDF"
        )
        self.assertIn("form %55, HP %35, kilo %10", official_pdf)
        self.assertIn("Jokey, mesafe ve pist uyumu", official_pdf)
        self.assertIn("TJK resmi günlük yarış programı PDF'i", official_pdf)
        self.assertNotIn("yalnızca form ve HP", official_pdf)

        independent_html = format_report(
            "TEST", [race], [], [], None, source_kind="HTML"
        )
        self.assertIn("tjkbulten.com", independent_html)
        self.assertIn("resmi bağlantısı olmayan bağımsız", independent_html)

        unknown = format_report("TEST", [race], [], [], None)
        self.assertIn("Kaynak türü rapor kaydında doğrulanamadı", unknown)

    def test_historical_sixfold_aggregation_uses_prediction_date(self):
        import json
        import os
        import tempfile
        from datetime import datetime, date
        from zoneinfo import ZoneInfo
        from tjk_analiz import aggregate_sixfold_coupon_results

        now = datetime(2026, 12, 24, 1, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            snapshot = {
                "race_number": 1,
                "sixfold_legs": [{
                    "coupon_number": 1,
                    "race_number": 1,
                    "selected_numbers": [8, 1],
                }],
                "published_result": {"evaluation": {"winner_number": 8}},
            }
            with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            summaries = aggregate_sixfold_coupon_results(
                "ankara", now, root=root, prediction_date=date(2026, 12, 23)
            )
            self.assertEqual(summaries[0]["evaluated_legs"], 1)
            with open(os.path.join(directory, "coupons.json"), encoding="utf-8") as file:
                payload = json.load(file)
            self.assertEqual(payload["date"], "2026-12-23")

    def test_pending_archived_results_are_matched_after_midnight(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from unittest.mock import patch
        from zoneinfo import ZoneInfo
        import tjk_analiz

        now = datetime(2026, 12, 24, 1, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        snapshot = {
            "schema_version": 1,
            "date": "2026-12-23",
            "track": "ankara",
            "race_number": 1,
            "scheduled_start": "2026-12-23T14:30:00+03:00",
            "horses": [
                {"number": 8, "name": "TOP"},
                {"number": 1, "name": "SECOND"},
            ],
            "ordered_pair": {"first": 8, "second": 1, "alternative": None},
            "sixfold_legs": [],
        }
        results = [
            {"position": 1, "number": 8, "name": "TOP(8)"},
            {"position": 2, "number": 1, "name": "SECOND(1)"},
        ]
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            path = os.path.join(directory, "01.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            with patch.object(tjk_analiz, "fetch_race_results", return_value=results) as fetch, patch.object(
                tjk_analiz.time, "sleep"
            ):
                count = tjk_analiz.process_pending_archived_results(
                    now, root=root, lookback_days=2, max_checks=10
                )

            self.assertEqual(count, 1)
            fetch.assert_called_once_with("ankara", "23-aralik-2026", 1)
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertTrue(saved["published_result"]["evaluation"]["ordered_pair"]["exact_ordered_pair"])



    def test_pending_archived_results_skips_future_and_already_matched(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from unittest.mock import patch
        from zoneinfo import ZoneInfo
        import tjk_analiz

        now = datetime(2026, 12, 24, 1, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            snapshots = [
                {"race_number": 1, "scheduled_start": "2026-12-24T02:00:00+03:00", "horses": []},
                {"race_number": 2, "scheduled_start": "2026-12-23T14:30:00+03:00", "published_result": {"evaluation": {}}, "horses": []},
            ]
            for index, snapshot in enumerate(snapshots, start=1):
                with open(os.path.join(directory, f"{index:02d}.json"), "w", encoding="utf-8") as file:
                    json.dump(snapshot, file)

            with patch.object(tjk_analiz, "fetch_race_results") as fetch:
                count = tjk_analiz.process_pending_archived_results(
                    now, root=root, lookback_days=2, max_checks=10
                )
            self.assertEqual(count, 0)
            fetch.assert_not_called()

    def test_pending_result_polling_obeys_thirty_minute_cooldown(self):
        import json
        import os
        import tempfile
        from datetime import datetime, timedelta
        from unittest.mock import patch
        from zoneinfo import ZoneInfo
        import tjk_analiz

        now = datetime(2026, 12, 24, 1, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            recent = {
                "race_number": 1,
                "scheduled_start": "2026-12-23T14:30:00+03:00",
                "result_last_checked_at": (now - timedelta(minutes=10)).isoformat(),
                "result_check_attempts": 2,
                "horses": [{"number": 1}, {"number": 2}],
            }
            due = {
                "race_number": 2,
                "scheduled_start": "2026-12-23T15:00:00+03:00",
                "result_last_checked_at": (now - timedelta(minutes=31)).isoformat(),
                "result_check_attempts": 1,
                "horses": [{"number": 1}, {"number": 2}],
            }
            for number, snapshot in ((1, recent), (2, due)):
                with open(os.path.join(directory, f"{number:02d}.json"), "w", encoding="utf-8") as file:
                    json.dump(snapshot, file)

            with patch.object(tjk_analiz, "fetch_race_results", return_value=None) as fetch, patch.object(
                tjk_analiz.time, "sleep"
            ):
                checked = tjk_analiz.process_pending_archived_results(
                    now, root=root, lookback_days=1, max_checks=10
                )

            self.assertEqual(checked, 0)
            fetch.assert_called_once_with("ankara", "23-aralik-2026", 2)
            with open(os.path.join(directory, "01.json"), encoding="utf-8") as file:
                unchanged = json.load(file)
            with open(os.path.join(directory, "02.json"), encoding="utf-8") as file:
                retried = json.load(file)
            self.assertEqual(unchanged["result_check_attempts"], 2)
            self.assertEqual(retried["result_check_attempts"], 2)
            self.assertEqual(retried["result_last_checked_at"], now.isoformat())

    def test_pending_result_polling_respects_maximum_checks_per_run(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from unittest.mock import patch
        from zoneinfo import ZoneInfo
        import tjk_analiz

        now = datetime(2026, 12, 24, 1, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            for number in range(1, 4):
                snapshot = {
                    "race_number": number,
                    "scheduled_start": "2026-12-23T14:30:00+03:00",
                    "horses": [{"number": 1}, {"number": 2}],
                }
                with open(os.path.join(directory, f"{number:02d}.json"), "w", encoding="utf-8") as file:
                    json.dump(snapshot, file)

            with patch.object(tjk_analiz, "fetch_race_results", return_value=None) as fetch, patch.object(
                tjk_analiz.time, "sleep"
            ):
                tjk_analiz.process_pending_archived_results(
                    now, root=root, lookback_days=1, max_checks=1
                )

            self.assertEqual(fetch.call_count, 1)
            fetch.assert_called_once_with("ankara", "23-aralik-2026", 1)
            with open(os.path.join(directory, "01.json"), encoding="utf-8") as file:
                checked = json.load(file)
            with open(os.path.join(directory, "02.json"), encoding="utf-8") as file:
                waiting = json.load(file)
            self.assertEqual(checked["result_check_attempts"], 1)
            self.assertNotIn("result_check_attempts", waiting)

    def test_pending_result_polling_records_retry_after_fetch_error(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from unittest.mock import patch
        from zoneinfo import ZoneInfo
        import tjk_analiz

        now = datetime(2026, 12, 24, 1, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            path = os.path.join(directory, "01.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump({
                    "race_number": 1,
                    "scheduled_start": "2026-12-23T14:30:00+03:00",
                    "horses": [{"number": 1}, {"number": 2}],
                }, file)

            with patch.object(
                tjk_analiz, "fetch_race_results", side_effect=RuntimeError("temporary network error")
            ), patch.object(tjk_analiz.time, "sleep"):
                count = tjk_analiz.process_pending_archived_results(
                    now, root=root, lookback_days=1, max_checks=1
                )

            self.assertEqual(count, 0)
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual(saved["result_check_attempts"], 1)
            self.assertEqual(saved["result_last_checked_at"], now.isoformat())


    def test_result_parser_rejects_rows_missing_required_result_columns(self):
        from tjk_analiz import parse_race_results

        html = """
        <table><tr><th>S</th><th>At</th><th>Derece</th></tr>
        <tr><td>1</td><td>HORSE A(1)</td><td>1:20</td></tr>
        <tr><td>2</td><td>HORSE B(2)</td></tr>
        </table>
        """
        self.assertIsNone(parse_race_results(html))

    def test_result_parser_rejects_fractional_finish_positions(self):
        from tjk_analiz import parse_race_results

        html = """
        <table><tr><th>S</th><th>At</th></tr>
        <tr><td>1.5</td><td>HORSE A(1)</td></tr>
        <tr><td>2</td><td>HORSE B(2)</td></tr>
        </table>
        """
        self.assertIsNone(parse_race_results(html))

    def test_result_parser_rejects_numeric_finish_row_without_horse_number(self):
        from tjk_analiz import parse_race_results

        html = """
        <table><tr><th>S</th><th>At</th></tr>
        <tr><td>1</td><td>HORSE A(1)</td></tr>
        <tr><td>2</td><td>HORSE B</td></tr>
        </table>
        """
        self.assertIsNone(parse_race_results(html))

    def test_result_parser_still_ignores_non_numeric_nonfinishers(self):
        from tjk_analiz import parse_race_results

        html = """
        <table><tr><th>S</th><th>At</th></tr>
        <tr><td>1</td><td>HORSE A(1)</td></tr>
        <tr><td>2</td><td>HORSE B(2)</td></tr>
        <tr><td>ÇK</td><td>HORSE C</td></tr>
        </table>
        """
        rows = parse_race_results(html)
        self.assertEqual(
            [(row["position"], row["number"]) for row in rows],
            [(1, 1), (2, 2)],
        )

    def test_result_parser_rejects_gaps_in_finish_positions(self):
        from tjk_analiz import parse_race_results

        html = """
        <table><tr><th>S</th><th>At</th></tr>
        <tr><td>1</td><td>HORSE A(1)</td></tr>
        <tr><td>3</td><td>HORSE C(3)</td></tr>
        </table>
        """
        self.assertIsNone(parse_race_results(html))

    def test_prediction_evaluation_rejects_gaps_in_finish_positions(self):
        from tjk_analiz import evaluate_prediction_snapshot

        snapshot = {
            "horses": [{"number": 1}, {"number": 2}, {"number": 3}],
            "ordered_pair": {"first": 1, "second": 2, "alternative": 3},
            "sixfold_legs": [],
        }
        results = [
            {"position": 1, "number": 1},
            {"position": 3, "number": 3},
        ]
        self.assertIsNone(evaluate_prediction_snapshot(snapshot, results))


    def test_sixfold_aggregation_keeps_independent_starts_separate(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import aggregate_sixfold_coupon_results

        now = datetime(2026, 12, 23, 18, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            for race_number in range(1, 7):
                start_number = 1 if race_number <= 3 else 4
                snapshot = {
                    "race_number": race_number,
                    "sixfold_legs": [{
                        "start_number": start_number,
                        "coupon_number": 1,
                        "race_number": race_number,
                        "selected_numbers": [race_number],
                    }],
                    "published_result": {
                        "evaluation": {"winner_number": race_number}
                    },
                }
                with open(os.path.join(directory, f"{race_number:02d}.json"), "w", encoding="utf-8") as file:
                    json.dump(snapshot, file)

            summaries = aggregate_sixfold_coupon_results("ankara", now, root=root)
            self.assertEqual(len(summaries), 2)
            self.assertEqual(
                [(item["start_number"], item["coupon_number"], item["evaluated_legs"], item["complete"])
                 for item in summaries],
                [(1, 1, 3, False), (4, 1, 3, False)],
            )

    def test_prediction_evaluation_rejects_boolean_result_identifiers(self):
        from tjk_analiz import evaluate_prediction_snapshot

        snapshot = {"horses": [{"number": 1}, {"number": 2}]}
        results = [
            {"position": 1, "number": True},
            {"position": 2, "number": 2},
        ]
        self.assertIsNone(evaluate_prediction_snapshot(snapshot, results))

    def test_historical_performance_requires_coupon_legs_to_match_start_number(self):
        import json
        import os
        import tempfile
        from tjk_analiz import aggregate_prediction_performance

        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            # Six consecutive races alone are insufficient: the recorded
            # coupon starts at race 2, so races 1..6 are the wrong six legs.
            for race_number in range(1, 7):
                snapshot = {
                    "race_number": race_number,
                    "sixfold_legs": [{
                        "start_number": 2,
                        "coupon_number": 7,
                        "race_number": race_number,
                        "selected_numbers": [race_number],
                    }],
                    "published_result": {
                        "evaluation": {
                            "winner_number": race_number,
                            "winner_prediction_rank": 1,
                            "ordered_pair": None,
                        }
                    },
                }
                with open(
                    os.path.join(directory, f"{race_number:02d}.json"),
                    "w",
                    encoding="utf-8",
                ) as file:
                    json.dump(snapshot, file)

            metrics = aggregate_prediction_performance(root)["overall"]
            self.assertEqual(metrics["top1_hits"], 6)
            self.assertEqual(metrics["sixfold_leg_sample"], 6)
            self.assertEqual(metrics["complete_coupons"], 0)
            self.assertEqual(metrics["successful_complete_coupons"], 0)

    def test_performance_aggregation_rejects_snapshot_identity_mismatch(self):
        import json
        import os
        import tempfile
        from tjk_analiz import aggregate_prediction_performance

        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            snapshots = [
                {
                    "race_number": True, "date": "2026-12-23", "track": "ankara",
                    "published_result": {"evaluation": {"winner_number": 1}},
                },
                {
                    "race_number": 1, "date": "2026-12-22", "track": "ankara",
                    "published_result": {"evaluation": {"winner_number": 1}},
                },
                {
                    "race_number": 1, "date": "2026-12-23", "track": "bursa",
                    "published_result": {"evaluation": {"winner_number": 1}},
                },
                {
                    "race_number": True, "date": "2026-12-23", "track": "ankara",
                    "published_result": {"evaluation": {"winner_number": 1}},
                },
            ]
            for index, snapshot in enumerate(snapshots, start=1):
                with open(os.path.join(directory, f"{index:02d}.json"), "w", encoding="utf-8") as file:
                    json.dump(snapshot, file)

            metrics = aggregate_prediction_performance(root)
            self.assertEqual(metrics["overall"]["evaluated_races"], 0)
            self.assertEqual(metrics["tracks"]["ankara"]["evaluated_races"], 0)

    def test_historical_performance_rejects_tampered_published_evaluation(self):
        import json
        import os
        import tempfile
        from tjk_analiz import aggregate_prediction_performance

        snapshot = {
            "date": "2026-12-23",
            "track": "ankara",
            "race_number": 1,
            "horses": [{"number": 1}, {"number": 2}],
            "published_result": {
                "finish_order": [
                    {"number": 1, "position": 1},
                    {"number": 2, "position": 2},
                ],
                "evaluation": {
                    "winner_number": 2,
                    "winner_prediction_rank": 2,
                    "winner_in_top3": True,
                    "winner_in_top5": True,
                    "ordered_pair": None,
                    "sixfold_coupons": [],
                    "resulting_horses": 2,
                },
            },
        }
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            metrics = aggregate_prediction_performance(root)
            self.assertEqual(metrics["overall"]["evaluated_races"], 0)

    def test_historical_performance_ignores_boolean_winner_values(self):
        import json
        import os
        import tempfile
        from tjk_analiz import aggregate_prediction_performance

        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as file:
                json.dump({
                    "race_number": 1,
                    "published_result": {"evaluation": {"winner_number": True}},
                }, file)
            metrics = aggregate_prediction_performance(root)
            self.assertEqual(metrics["overall"]["evaluated_races"], 0)



    def test_pending_result_is_explicitly_expired_after_retention_window(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from unittest.mock import patch
        from zoneinfo import ZoneInfo
        import tjk_analiz

        now = datetime(2026, 12, 23, 12, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-15", "ankara")
            os.makedirs(directory)
            path = os.path.join(directory, "01.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump({
                    "race_number": 1,
                    "scheduled_start": "2026-12-15T14:30:00+03:00",
                    "horses": [{"number": 1}, {"number": 2}],
                }, file)

            with patch.object(tjk_analiz, "fetch_race_results") as fetch:
                stats = tjk_analiz.process_pending_archived_results(
                    now, root=root, lookback_days=7, retention_days=7,
                    max_checks=10, return_stats=True,
                )

            fetch.assert_not_called()
            self.assertEqual(stats["expired"], 1)
            self.assertEqual(stats["archived"], 0)
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual(saved["result_status"], "expired")
            self.assertIn("result_expired_at", saved)
            self.assertNotIn("published_result", saved)

    def test_result_without_published_table_remains_pending_and_counted(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from unittest.mock import patch
        from zoneinfo import ZoneInfo
        import tjk_analiz

        now = datetime(2026, 12, 23, 12, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-22", "ankara")
            os.makedirs(directory)
            path = os.path.join(directory, "01.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump({
                    "race_number": 1,
                    "scheduled_start": "2026-12-22T14:30:00+03:00",
                    "horses": [{"number": 1}, {"number": 2}],
                }, file)

            with patch.object(tjk_analiz, "fetch_race_results", return_value=None), patch.object(
                tjk_analiz.time, "sleep"
            ):
                stats = tjk_analiz.process_pending_archived_results(
                    now, root=root, lookback_days=7, retention_days=7,
                    max_checks=10, return_stats=True,
                )

            self.assertEqual(stats["checked"], 1)
            self.assertEqual(stats["pending"], 1)
            self.assertEqual(stats["expired"], 0)
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            self.assertEqual(saved["result_status"], "pending")
            self.assertEqual(saved["result_check_attempts"], 1)

    def test_result_polling_rejects_non_integer_and_boolean_limits(self):
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        import tjk_analiz

        now = datetime(2026, 12, 23, 12, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            for kwargs in (
                {"lookback_days": True},
                {"lookback_days": 1.5},
                {"max_checks": False},
                {"max_checks": "5"},
                {"retention_days": True},
            ):
                with self.subTest(kwargs=kwargs):
                    with self.assertRaises(ValueError):
                        tjk_analiz.process_pending_archived_results(
                            now, root=root, **kwargs
                        )

    def test_pending_stats_include_backlog_beyond_check_limit_and_clear_old_error(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from unittest.mock import patch
        from zoneinfo import ZoneInfo
        import tjk_analiz

        now = datetime(2026, 12, 24, 1, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            for number in range(1, 4):
                snapshot = {
                    "race_number": number,
                    "scheduled_start": "2026-12-23T14:30:00+03:00",
                    "horses": [{"number": 1}, {"number": 2}],
                }
                if number == 1:
                    snapshot["result_last_error"] = "old temporary error"
                with open(
                    os.path.join(directory, f"{number:02d}.json"),
                    "w",
                    encoding="utf-8",
                ) as file:
                    json.dump(snapshot, file)

            with patch.object(
                tjk_analiz, "fetch_race_results", return_value=None
            ) as fetch, patch.object(tjk_analiz.time, "sleep"):
                stats = tjk_analiz.process_pending_archived_results(
                    now, root=root, lookback_days=1, max_checks=1,
                    return_stats=True,
                )

            self.assertEqual(stats["checked"], 1)
            self.assertEqual(stats["pending"], 3)
            fetch.assert_called_once()
            with open(
                os.path.join(directory, "01.json"), encoding="utf-8"
            ) as file:
                checked = json.load(file)
            self.assertNotIn("result_last_error", checked)
            self.assertEqual(checked["result_status"], "pending")


    def test_result_parser_rejects_dead_heat_instead_of_inventing_unique_order(self):
        from tjk_analiz import parse_race_results

        html = """
        <table>
          <tr><th>Sıra</th><th>At</th></tr>
          <tr><td>1</td><td>Birinci At (1)</td></tr>
          <tr><td>1</td><td>Diğer Birinci (2)</td></tr>
          <tr><td>3</td><td>Üçüncü At (3)</td></tr>
        </table>
        """
        self.assertIsNone(parse_race_results(html))


    def test_result_parser_ignores_colspan_nonfinisher_notice(self):
        from tjk_analiz import parse_race_results

        html = """
        <table>
          <tr><th>Sıra</th><th>At</th></tr>
          <tr><td>1</td><td>HORSE A (1)</td></tr>
          <tr><td>2</td><td>HORSE B (2)</td></tr>
          <tr><td colspan="2">Koşuyu tamamlayamayan atlar</td></tr>
        </table>
        """
        rows = parse_race_results(html)
        self.assertEqual(
            [(row["position"], row["number"]) for row in rows],
            [(1, 1), (2, 2)],
        )


    def test_ordered_pair_ignores_boolean_nonfinite_and_text_scores(self):
        from tjk_analiz import strongest_ordered_pair

        def horse(number, score):
            return {
                "number": number,
                "name": f"HORSE_{number}",
                "score": score,
                "hp": 80,
                "form": [1, 2, 3],
                "reliability": 90.0,
                "data_confidence": 90.0,
            }

        race = {
            "number": 1,
            "horses": [
                horse(1, 90.0),
                horse(2, 88.0),
                horse(3, 85.0),
                horse(4, True),
                horse(5, float("inf")),
                horse(6, "99.0"),
            ],
        }
        pair = strongest_ordered_pair([race])
        self.assertIsNotNone(pair)
        self.assertEqual(
            [pair["first"]["number"], pair["second"]["number"], pair["alternative"]["number"]],
            [1, 2, 3],
        )

    def test_score_race_handles_missing_form_or_hp_without_crashing(self):
        from tjk_analiz import has_complete_data, score_race

        horses = [
            {"number": 1, "hp": 100},
            {"number": 2, "form": [1, 2, 3]},
            {"number": 3},
        ]
        scored = score_race(horses)
        by_number = {horse["number"]: horse for horse in scored}
        self.assertGreater(by_number[1]["score"], 50.0)
        self.assertEqual(by_number[1]["data_confidence"], 35.0)
        self.assertGreater(by_number[2]["score"], 50.0)
        self.assertEqual(by_number[2]["data_confidence"], 42.9)
        self.assertIsNone(by_number[3]["score"])
        self.assertFalse(has_complete_data(None))
        self.assertFalse(has_complete_data([]))

    def test_form_helpers_reject_non_sequence_form_values(self):
        from tjk_analiz import form_reliability, form_score, score_race

        for malformed in ("123456", 123456, {"recent": 1}, True):
            with self.subTest(form=malformed):
                self.assertIsNone(form_score(malformed))
                self.assertEqual(form_reliability(malformed), 0.0)

        horses = [
            {"number": 1, "form": "111111", "hp": 100},
            {"number": 2, "form": [1, 2, 3], "hp": 80},
        ]
        scored = score_race(horses)
        malformed_horse = next(h for h in scored if h["number"] == 1)
        self.assertEqual(malformed_horse["reliability"], 30.0)
        self.assertEqual(malformed_horse["score"], 65.0)

    def test_malformed_entries_in_form_sequence_zero_form_reliability(self):
        from tjk_analiz import (
            form_reliability, has_complete_data, score_race,
        )

        malformed_forms = (
            [1, "2", 3],
            [1, True, 3],
            [1, 10, 3],
            [1, -1, 3],
        )
        for form in malformed_forms:
            with self.subTest(form=form):
                self.assertEqual(form_reliability(form), 0.0)
                self.assertFalse(has_complete_data({
                    "form": form,
                    "hp": 100,
                }))

        horses = [
            {"number": 1, "form": [1, "2", 3], "hp": 100},
            {"number": 2, "hp": 100},
        ]
        scored = score_race(horses)
        by_number = {horse["number"]: horse for horse in scored}
        # Bozuk form, HP-only kayıttan daha yüksek güven üretmemeli.
        self.assertEqual(by_number[1]["data_confidence"], 35.0)
        self.assertEqual(by_number[1]["score"], by_number[2]["score"])

    def test_form_score_does_not_treat_boolean_as_first_place(self):
        from tjk_analiz import form_score

        self.assertEqual(form_score([True]), 5.0)
        self.assertEqual(form_score([False]), 5.0)
        self.assertEqual(form_score([1]), 100.0)


    def test_huge_integer_hp_and_scores_are_rejected_without_overflow(self):
        from tjk_analiz import (
            _is_finite_number, has_complete_data, has_valid_score, score_race,
        )

        huge = 10 ** 1000
        self.assertFalse(_is_finite_number(huge))
        self.assertFalse(has_complete_data({
            "form": [1, 2],
            "hp": huge,
        }))
        self.assertFalse(has_valid_score({"score": huge}))

        horses = [
            {"number": 1, "form": [1, 2], "hp": huge},
            {"number": 2, "form": [1, 2], "hp": 80},
        ]
        scored = score_race(horses)
        self.assertEqual(len(scored), 2)
        self.assertTrue(all(isinstance(horse["score"], float) for horse in scored))

    def test_horse_name_removes_pdf_number_and_detached_punctuation(self):
        from bs4 import BeautifulSoup
        from tjk_analiz import get_horse_name_from_cell, parse_horse_name

        self.assertEqual(parse_horse_name("14-) ROYAL PRYTANIA"), "ROYAL PRYTANIA")
        self.assertEqual(parse_horse_name("14 - ) ROYAL PRYTANIA"), "ROYAL PRYTANIA")
        self.assertEqual(parse_horse_name(") ROYAL PRYTANIA"), "ROYAL PRYTANIA")
        self.assertEqual(parse_horse_name("13.) PRINCESS DİDİ"), "PRINCESS DİDİ")
        self.assertEqual(parse_horse_name("1.ÇEŞME KALESİ"), "ÇEŞME KALESİ")

        cell = BeautifulSoup(
            "<td><a>) ROYAL PRYTANIA</a></td>",
            "html.parser",
        ).find("td")
        self.assertEqual(get_horse_name_from_cell(cell), "ROYAL PRYTANIA")


    def test_embedded_number_layout_accepts_official_son_deger_header(self):
        from bs4 import BeautifulSoup
        from tjk_analiz import is_horse_table, parse_horse_row

        html = """
        <table>
          <tr><th>At</th><th>Kilo</th><th>HP</th><th>Son Değer</th></tr>
          <tr><td>1 ALTINBORA</td><td>57,5</td><td>82</td><td>4600-68</td></tr>
        </table>
        """
        table = BeautifulSoup(html, "html.parser").find("table")
        self.assertTrue(is_horse_table(table))

        headers = [
            cell.get_text(" ", strip=True)
            for cell in table.find("tr").find_all(["th", "td"], recursive=False)
        ]
        horse = parse_horse_row(table.find_all("tr")[1], headers)
        self.assertEqual(horse["number"], 1)
        self.assertEqual(horse["name"], "ALTINBORA")
        self.assertEqual(horse["weight"], 57.5)
        self.assertEqual(horse["form"], [4, 6, 0, 0, 6, 8])
        self.assertEqual(horse["hp"], 82.0)

    def test_official_detailed_tjk_pdf_table_with_number_inside_horse_name_is_parsed(self):
        from tjk_analiz import parse_races

        # Resmî ayrıntılı PDF görünümünde "Forma" sütunu bulunur;
        # at numarası ise "At İsmi" alanında "1.ÇEŞME KALESİ" biçimindedir.
        html = """
        <h2>1. Koşu – Saat: 14.30</h2>
        <p>ŞARTLI 3, 4 ve Yukarı Araplar, 59.5 kg 1600m Kum</p>
        <table>
          <tr>
            <th>Forma</th><th>At İsmi</th><th>Yaş</th><th>Orijin</th>
            <th>Siklet</th><th>Jokey</th><th>Sahip</th><th>Antrenör</th>
            <th>St</th><th>HP</th><th>Son 6 Y.</th><th>KGS</th>
            <th>s20</th><th>En iyi D.</th><th>Gny</th><th>AGF</th><th>İdm</th>
          </tr>
          <tr>
            <td></td><td>1.ÇEŞME KALESİ</td><td>5y k a</td>
            <td>TAMERİNOĞLU - MENKİBE</td><td>59,5</td><td>E.AKPINAR</td>
            <td>G. Ş ÖZBELGE</td><td>V.ÖNDER</td><td>3</td><td>74</td>
            <td>537000</td><td>82</td><td>13</td><td>1.53.10</td><td></td><td></td><td></td>
          </tr>
          <tr>
            <td></td><td>2.SİYAH PENÇE</td><td>5y d a</td>
            <td>ÖZHABER - DENİZMERYEM</td><td>59,5</td><td>S.AKŞİN</td>
            <td>DEM ÇİFTÇİ</td><td>A.ATAŞ</td><td>1</td><td>72</td>
            <td>555466</td><td>11</td><td>15</td><td></td><td></td><td></td><td></td>
          </tr>
        </table>
        """

        races = parse_races(html, "İzmir", "official-tjk-detailed-fixture")
        self.assertEqual(len(races), 1)
        self.assertEqual(races[0]["number"], 1)
        self.assertEqual(races[0]["time"], "14:30")
        by_number = {horse["number"]: horse for horse in races[0]["horses"]}
        self.assertEqual(set(by_number), {1, 2})
        self.assertEqual(by_number[1]["name"], "ÇEŞME KALESİ")
        self.assertEqual(by_number[1]["weight"], 59.5)
        self.assertEqual(by_number[1]["hp"], 74.0)
        self.assertEqual(by_number[1]["form"], [5, 3, 7, 0, 0, 0])

    def test_pdf_race_time_rejects_out_of_range_clock_values(self):
        from tjk_analiz import parse_pdf_race_time

        self.assertEqual(parse_pdf_race_time("2. Koşu 14.58"), "14:58")
        self.assertEqual(parse_pdf_race_time("2. Koşu 17:45"), "17:45")
        self.assertEqual(parse_pdf_race_time("2. Koşu 58.00"), "")
        self.assertEqual(parse_pdf_race_time("2. Koşu 25:70"), "")

    def test_pdf_race_time_uses_matching_nearby_heading_when_table_header_is_bad(self):
        from tjk_analiz import parse_pdf_race_time

        self.assertEqual(
            parse_pdf_race_time(
                "2. Koşu 58.00",
                ["2. Koşu 15.00"],
            ),
            "15:00",
        )


    def test_official_tjk_pdf_summary_table_layout_is_parsed_as_race(self):
        from tjk_analiz import parse_races

        # TJK'nin resmi PDFOzet programinda gorulen tablo duzeni:
        # No + At İsmi + Kilo + Son Değer; HP her zaman bulunmayabilir.
        html = """
        <h2>1. Koşu — 17.45</h2>
        <p>Maiden, 2 Yaşlı İngilizler, 57.00 kg 1500m. Sentetik</p>
        <table>
          <tr>
            <th>No</th><th>At İsmi</th><th>Takı</th><th>Yaş</th>
            <th>Kilo</th><th>Jokey</th><th>Sahip</th><th>Antrenör</th>
            <th>Derece/İstatistik</th><th>Son Değer</th>
          </tr>
          <tr><td>1(8)</td><td>TEMERARIO</td><td>KG SK</td><td>2y</td>
              <td>60</td><td>E.ÇANKAYA</td><td>SEM KATI</td><td>30 9 15</td>
              <td></td><td>533847</td></tr>
          <tr><td>2(1)</td><td>AKARCA ARAS</td><td>SK</td><td>2y</td>
              <td>57</td><td>MS.ÇELİK</td><td>TUR. AKARCA</td><td>27 20 16</td>
              <td></td><td>3943</td></tr>
        </table>
        """

        races = parse_races(html, "Antalya", "official-tjk-pdfozet-fixture")
        self.assertEqual(len(races), 1)
        self.assertEqual(races[0]["number"], 1)
        self.assertEqual(races[0]["time"], "17:45")
        self.assertEqual(
            {
                horse["number"]: horse["name"]
                for horse in races[0]["horses"]
            },
            {1: "TEMERARIO", 2: "AKARCA ARAS"},
        )
        horse_by_number = {horse["number"]: horse for horse in races[0]["horses"]}
        self.assertEqual(horse_by_number[1]["weight"], 60.0)
        self.assertEqual(horse_by_number[1]["form"], [5, 3, 3, 8, 4, 7])
        self.assertIsNone(horse_by_number[1]["hp"])

    def test_official_pdfozet_no_at_layout_is_recognized(self):
        from tjk_analiz import parse_races

        # Resmî TJK PDFOzet'te görülen gerçek sütun başlıkları:
        # No | At | Takı | Yaş | Kilo | Jokey | Sahip | İstatistik.
        html = """
        <h2>1. Koşu — 14.30</h2>
        <p>ŞARTLI 3/DHÖW/Y1, 4 ve Yukarı Araplar, 59.5 kg 1600m. Kum</p>
        <table>
          <tr>
            <th>No</th><th>At</th><th>Takı</th><th>Yaş</th>
            <th>Kilo</th><th>Jokey</th><th>Sahip</th><th>İstatistik</th>
          </tr>
          <tr><td>1(3)</td><td>ÇEŞME KALESİ</td><td>KG SK</td><td>5y</td>
              <td>59,5</td><td>E.AKPINAR</td><td>G. Ş ÖZBELGE</td><td>74 82 13 537000</td></tr>
          <tr><td>2(1)</td><td>SİYAH PENÇE</td><td>DB SKG SK</td><td>5y</td>
              <td>59,5</td><td>S.AKŞIN</td><td>DEM ÇİFTÇİ</td><td>72 11 15 555466</td></tr>
        </table>
        """

        races = parse_races(html, "İzmir", "official-tjk-pdfozet-no-at-fixture")
        self.assertEqual(len(races), 1)
        self.assertEqual(races[0]["time"], "14:30")
        by_number = {horse["number"]: horse for horse in races[0]["horses"]}
        self.assertEqual(set(by_number), {1, 2})
        self.assertEqual(by_number[1]["name"], "ÇEŞME KALESİ")
        self.assertEqual(by_number[1]["weight"], 59.5)
        self.assertEqual(by_number[1]["jockey"], "E.AKPINAR")


    def test_official_pdfozet_compact_statistics_are_split_without_guessing(self):
        from tjk_analiz import parse_races, parse_compact_statistics

        html = """
        <h2>1. Koşu — 14.30</h2>
        <p>ŞARTLI 3, 4 ve Yukarı Araplar, 59.5 kg 1600m. Kum</p>
        <table>
          <tr><th>No</th><th>At</th><th>Takı</th><th>Yaş</th>
              <th>Kilo</th><th>Jokey</th><th>Sahip</th><th>İstatistik</th></tr>
          <tr><td>1(3)</td><td>ÇEŞME KALESİ</td><td>KG SK</td><td>5y</td>
              <td>59,5</td><td>E.AKPINAR</td><td>G. Ş ÖZBELGE</td>
              <td>74 82 13 537000</td></tr>
          <tr><td>2(1)</td><td>BLUE STARLINK</td><td>KG</td><td>2y</td>
              <td>57</td><td>O.YILDIZ</td><td>CÜN. İŞÇİ</td><td>14 18 87</td></tr>
        </table>
        """

        races = parse_races(html, "İzmir", "official-tjk-pdfozet-statistics-fixture")
        self.assertEqual(len(races), 1)
        by_number = {horse["number"]: horse for horse in races[0]["horses"]}

        first = by_number[1]
        self.assertEqual(first["hp"], 74.0)
        self.assertEqual(first["kgs"], 82)
        self.assertEqual(first["s20"], 13)
        self.assertEqual(first["form"], [5, 3, 7, 0, 0, 0])

        second = by_number[2]
        self.assertIsNone(second["hp"])
        self.assertEqual(second["kgs"], 14)
        self.assertEqual(second["s20"], 18)
        self.assertEqual(second["form"], [8, 7])

        self.assertIsNone(parse_compact_statistics("74 82 25 537000"))
        self.assertIsNone(parse_compact_statistics("74 82 13"))
        self.assertIsNone(parse_compact_statistics("74 82 13 537000 EXTRA"))

    def test_official_pdfozet_separate_statistics_and_last_value_columns(self):
        from tjk_analiz import parse_races

        html = """
        <h2>1. Koşu — 17.45</h2>
        <p>Maiden, 2 Yaşlı İngilizler, 57 kg 1500m. Sentetik</p>
        <table>
          <tr><th>No</th><th>At İsmi</th><th>Takı</th><th>Yaş</th>
              <th>Kilo</th><th>Jokey</th><th>Sahip</th>
              <th>Antrenör</th><th>Derece/İstatistik</th><th>Son Değer</th></tr>
          <tr><td>1(8)</td><td>TEMERARIO</td><td>KG SK</td><td>2y</td>
              <td>60</td><td>E.ÇANKAYA</td><td>SEM KATI</td><td>V.ÖNDER</td>
              <td>30 9 15</td><td>533847</td></tr>
          <tr><td>2(1)</td><td>AKARCA ARAS</td><td>SK</td><td>2y</td>
              <td>57</td><td>MS.ÇELİK</td><td>TUR. AKARCA</td><td>A.ATAŞ</td>
              <td>27 20 16</td><td>3943</td></tr>
        </table>
        """

        races = parse_races(html, "Antalya", "official-tjk-pdfozet-separate-stats")
        self.assertEqual(len(races), 1)
        horses = {horse["number"]: horse for horse in races[0]["horses"]}

        first = horses[1]
        self.assertEqual(first["hp"], 30.0)
        self.assertEqual(first["kgs"], 9)
        self.assertEqual(first["s20"], 15)
        self.assertEqual(first["form"], [5, 3, 3, 8, 4, 7])

        second = horses[2]
        self.assertEqual(second["hp"], 27.0)
        self.assertEqual(second["kgs"], 20)
        self.assertEqual(second["s20"], 16)
        self.assertEqual(second["form"], [3, 9, 4, 3])

    def test_official_son_deger_column_is_parsed_as_form(self):
        from bs4 import BeautifulSoup
        from tjk_analiz import parse_horse_row

        html = """
        <table>
          <tr><th>No</th><th>At İsmi</th><th>Kilo</th><th>Son Değer</th></tr>
          <tr><td>10</td><td>ÖNCÜÖZGÜR</td><td>55,5</td><td>4600-68</td></tr>
          <tr><td>14</td><td>KING VOLKAN</td><td>51</td><td>0-78863</td></tr>
        </table>
        """
        soup = BeautifulSoup(html, "html.parser")
        table = soup.find("table")
        headers = [
            cell.get_text(" ", strip=True)
            for cell in table.find("tr").find_all(["th", "td"], recursive=False)
        ]
        rows = table.find_all("tr")[1:]
        first = parse_horse_row(rows[0], headers)
        second = parse_horse_row(rows[1], headers)

        self.assertEqual(first["form"], [4, 6, 0, 0, 6, 8])
        self.assertEqual(second["form"], [0, 7, 8, 8, 6, 3])
        self.assertEqual(first["weight"], 55.5)
        self.assertIsNone(first["hp"])


    def test_historical_performance_segments_by_archived_top_pick_data_confidence(self):
        import json
        import os
        import tempfile
        from tjk_analiz import aggregate_prediction_performance, format_prediction_performance

        with tempfile.TemporaryDirectory() as root:
            fixtures = [
                ("2026-12-23", "ankara", 1, 1, 35),
                ("2026-12-23", "ankara", 2, 2, 62),
                ("2026-12-23", "ankara", 3, 3, 88),
                ("2026-12-23", "ankara", 4, 1, None),
                ("2026-12-23", "ankara", 5, 1, 101),
            ]
            for date_name, track, race, winner_rank, confidence in fixtures:
                directory = os.path.join(root, date_name, track)
                os.makedirs(directory, exist_ok=True)
                horses = [
                    {"number": 1, "data_confidence": confidence},
                    {"number": 2, "data_confidence": 70},
                    {"number": 3, "data_confidence": 70},
                ]
                snapshot = {
                    "race_number": race,
                    "horses": horses,
                    "published_result": {
                        "evaluation": {
                            "winner_number": 1,
                            "winner_prediction_rank": winner_rank,
                            "ordered_pair": None,
                        }
                    },
                }
                with open(os.path.join(directory, f"{race:02d}.json"), "w", encoding="utf-8") as file:
                    json.dump(snapshot, file)

            metrics = aggregate_prediction_performance(root)
            cohorts = metrics["overall"]["confidence_cohorts"]
            self.assertEqual(metrics["overall"]["evaluated_races"], 5)
            self.assertEqual(cohorts["low"], {"sample": 1, "top1_hits": 1, "top3_hits": 1})
            self.assertEqual(cohorts["medium"], {"sample": 1, "top1_hits": 0, "top3_hits": 1})
            self.assertEqual(cohorts["high"], {"sample": 1, "top1_hits": 0, "top3_hits": 1})
            report = "\\n".join(format_prediction_performance(metrics))
            self.assertIn("İlk tahminin veri güveni kırılımı", report)
            self.assertIn("kazanma olasılığı değildir", report)

    def test_historical_performance_segments_by_surface_and_distance(self):
        import json
        import os
        import tempfile
        from tjk_analiz import aggregate_prediction_performance, format_prediction_performance

        with tempfile.TemporaryDirectory() as root:
            fixtures = [
                (1, "Çim", "1000 m", "Maiden", 1),
                (2, "Kum", "1400 m", "Handikap 15", 2),
                (3, "Sentetik", "1800 m", "Şartlı 4", 3),
                (4, "Çim", "2200 m", "Maiden", None),
                (5, "Belirsiz", "bilinmiyor", "", 1),
            ]
            directory = os.path.join(root, "2026-12-23", "ankara")
            os.makedirs(directory)
            for race, surface, distance, race_type, rank in fixtures:
                snapshot = {
                    "race_number": race,
                    "surface": surface,
                    "distance": distance,
                    "race_type": race_type,
                    "published_result": {
                        "evaluation": {
                            "winner_number": 1,
                            "winner_prediction_rank": rank,
                            "ordered_pair": None,
                        }
                    },
                }
                with open(os.path.join(directory, f"{race:02d}.json"), "w", encoding="utf-8") as file:
                    json.dump(snapshot, file)

            metrics = aggregate_prediction_performance(root)
            overall = metrics["overall"]
            self.assertEqual(overall["evaluated_races"], 5)
            self.assertEqual(overall["surface_cohorts"]["Çim"]["sample"], 2)
            self.assertEqual(overall["surface_cohorts"]["Kum"]["top3_hits"], 1)
            self.assertEqual(overall["surface_cohorts"]["Sentetik"]["top1_hits"], 0)
            self.assertEqual(overall["distance_cohorts"]["<1200 m"]["sample"], 1)
            self.assertEqual(overall["distance_cohorts"]["1200–1599 m"]["sample"], 1)
            self.assertEqual(overall["distance_cohorts"]["1600–1999 m"]["sample"], 1)
            self.assertEqual(overall["distance_cohorts"]["≥2000 m"]["top3_hits"], 0)
            self.assertEqual(overall["race_type_cohorts"]["Maiden"]["sample"], 2)
            self.assertEqual(overall["race_type_cohorts"]["Handikap 15"]["top3_hits"], 1)
            report = "\n".join(format_prediction_performance(metrics))
            self.assertIn("Pist türü kırılımı:", report)
            self.assertIn("Mesafe kırılımı:", report)
            self.assertIn("Yarış sınıfı kırılımı:", report)
            self.assertIn("Çim: ilk 1 1/2 (%50.0;", report)
            self.assertIn("%9.5-%90.5 %95 güven aralığı", report)

    def test_performance_report_includes_wilson_intervals_for_hit_rates(self):
        lines = format_prediction_performance({
            "overall": {
                "evaluated_races": 4,
                "top1_hits": 1,
                "top3_hits": 3,
                "top5_hits": 4,
            },
            "tracks": {},
        })
        report = "\n".join(lines)
        self.assertIn("Kazanan ilk sıradaki tahminde: 1/4 (%25.0; %4.6-%69.9 %95 güven aralığı)", report)
        self.assertIn("Kazanan ilk 3 tahminde: 3/4 (%75.0;", report)
        self.assertIn("Kazanan ilk 5 tahminde: 4/4 (%100.0;", report)

    def test_performance_report_marks_small_cohort_samples_inline(self):
        lines = format_prediction_performance({
            "overall": {
                "evaluated_races": 45,
                "top1_hits": 20,
                "top3_hits": 35,
                "surface_cohorts": {
                    "Çim": {"sample": 2, "top1_hits": 2, "top3_hits": 2},
                    "Kum": {"sample": 12, "top1_hits": 6, "top3_hits": 9},
                },
            },
            "tracks": {
                "ANTALYA": {
                    "evaluated_races": 1,
                    "top3_hits": 1,
                    "sixfold_leg_hits": 1,
                    "sixfold_leg_sample": 1,
                },
            },
        })
        report = "\\n".join(lines)
        self.assertIn("Çim: ilk 1 2/2", report)
        self.assertIn("çok küçük örneklem", report)
        self.assertIn("Kum: ilk 1 6/12", report)
        self.assertIn("küçük örneklem", report)
        self.assertIn("ANTALYA: ilk 3 1/1", report)

    def test_performance_report_warns_about_very_small_samples(self):
        lines = format_prediction_performance({
            "overall": {"evaluated_races": 4},
            "tracks": {},
        })
        self.assertIn(
            "⚠️ Çok küçük örneklem: oranlar yalnızca ön gözlemdir.",
            lines,
        )

    def test_performance_report_labels_limited_and_larger_samples(self):
        limited = format_prediction_performance({
            "overall": {"evaluated_races": 45},
            "tracks": {},
        })
        broad = format_prediction_performance({
            "overall": {"evaluated_races": 120},
            "tracks": {},
        })
        self.assertIn("ℹ️ Sınırlı örneklem: oranları ihtiyatla değerlendirin.", limited)
        self.assertIn(
            "ℹ️ Genişleyen örneklem: geçmiş sonuçtur, gelecek yarış olasılığı değildir.",
            broad,
        )

if __name__ == "__main__":
    unittest.main()


class OfficialProgramPdfFallbackTests(unittest.TestCase):
    def test_new_official_program_url_uses_resmiprogram_path(self):
        self.assertEqual(
            official_pdf_program_fallback_url("ADANA", "27-12-2026"),
            "https://medya-cdn.tjk.org/resmiprogram/2026/20261227-resmi-program-Adana.pdf",
        )
        self.assertEqual(
            official_pdf_program_fallback_url("İzmir", "27-12-2026"),
            "https://medya-cdn.tjk.org/resmiprogram/2026/20261227-resmi-program-%C4%B0zmir.pdf",
        )

    def test_official_pdf_fetch_uses_new_url_when_legacy_path_fails(self):
        legacy_failure = requests.HTTPError("404 legacy PDF")
        response = Mock()
        response.content = b"%PDF-valid"
        response.raise_for_status.return_value = None
        expected_races = [{"number": 1, "horses": [{"number": 1, "name": "TEST"}]}]

        with patch.object(
            tjk_analiz.session,
            "get",
            side_effect=[legacy_failure, response],
        ) as get, patch.object(
            tjk_analiz,
            "parse_pdf_races",
            return_value=expected_races,
        ) as parse:
            result = get_official_pdf_program("ADANA", "27-12-2026")

        self.assertEqual(result, expected_races)
        self.assertEqual(get.call_count, 2)
        self.assertIn("/resmiprogram/2026/20261227-resmi-program-Adana.pdf", get.call_args_list[1].args[0])
        parse.assert_called_once_with(
            b"%PDF-valid",
            "ADANA",
            get.call_args_list[1].args[0],
            "27.12.2026",
        )

    def test_official_pdf_fetch_rejects_unparseable_fallback_pdf(self):
        response = Mock()
        response.content = b"%PDF-invalid"
        response.raise_for_status.return_value = None
        with patch.object(
            tjk_analiz.session,
            "get",
            side_effect=[requests.HTTPError("404 legacy PDF"), response],
        ), patch.object(
            tjk_analiz,
            "parse_pdf_races",
            side_effect=ValueError("wrong track"),
        ):
            with self.assertRaisesRegex(RuntimeError, "Tüm resmî PDF adresleri başarısız"):
                get_official_pdf_program("ADANA", "27-12-2026")


class OfficialProgramPdfDateTests(unittest.TestCase):
    def test_pdf_date_validation_accepts_numeric_and_turkish_long_dates(self):
        self.assertTrue(pdf_program_date_matches("Program Tarihi: 27.12.2026", "27.12.2026"))
        self.assertTrue(pdf_program_date_matches("27 Aralık 2026 Pazar", "27.12.2026"))
        self.assertTrue(pdf_program_date_matches("27 ARALIK 2026 PAZAR", "27.12.2026"))

    def test_pdf_date_validation_rejects_other_days_and_invalid_expected_dates(self):
        self.assertFalse(pdf_program_date_matches("28 Aralık 2026 Pazar", "27.12.2026"))
        self.assertFalse(pdf_program_date_matches("27 Aralık 2026 Pazar", "not-a-date"))


class ResmiprogramHorseRowTests(unittest.TestCase):
    def test_current_official_horse_columns_are_mapped_to_scoring_fields(self):
        mapped = map_resmiprogram_horse_row([
            "6", "TAKEACHANCEONME", "3y de / Approve - Mo Name",
            "56", "M. A. Solmaz", "B. Balkar Balkaroğlu",
            "Y. Misdik", "5", "55", "042311", "KG DB SKUL",
        ])
        self.assertEqual(mapped, [
            "6", "TAKEACHANCEONME", "KG DB SKUL",
            "3y de / Approve - Mo Name", "56", "M. A. Solmaz",
            "B. Balkar Balkaroğlu", "55", "", "", "042311",
        ])

    def test_current_official_horse_row_rejects_unexpected_columns(self):
        self.assertIsNone(map_resmiprogram_horse_row(["1", "ONLY TWO"]))


class ResmiprogramMetadataTests(unittest.TestCase):
    def test_distance_and_surface_support_new_metre_wording(self):
        distance, surface, race_type = extract_pdf_race_metadata(
            "3 YK. İNGİLİZLER / HANDİKAP - 15 / H1 SENTETİK PİST / 2000 METRE"
        )
        self.assertEqual(distance, "2000 m")
        self.assertEqual(surface, "Sentetik")
        self.assertIn("HANDİKAP", race_type)

    def test_distance_and_surface_keep_legacy_abbreviated_format(self):
        distance, surface, _ = extract_pdf_race_metadata("KV-7 / KUM / 1400 m")
        self.assertEqual(distance, "1400 m")
        self.assertEqual(surface, "Kum")


class ResmiprogramHorseChunkTests(unittest.TestCase):
    def test_text_extraction_splits_joined_owner_and_trainer(self):
        mapped = map_resmiprogram_horse_chunk(
            1,
            "KAZANCI",
            [
                "8y ka Tamerinoğlu (Kuruş.3136/97) - Lalezar",
                "60",
                "(Ap.) M. Göl",
                "Abdullatif Batmacı O. Taşdemir",
                "6",
                "63",
                "498343",
                "KG DB GKR",
            ],
        )
        self.assertEqual(mapped[5], "(Ap.) M. Göl")
        self.assertEqual(mapped[6], "Abdullatif Batmacı")
        self.assertEqual(mapped[7], "63")
        self.assertEqual(mapped[10], "498343")


class PredictionArchiveFilenameIdentityTests(unittest.TestCase):
    def test_aggregators_reject_snapshot_race_number_that_disagrees_with_filename(self):
        import json
        import os
        import tempfile
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from tjk_analiz import (
            aggregate_prediction_performance,
            aggregate_sixfold_coupon_results,
        )

        now = datetime(2026, 12, 28, 18, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
        snapshot = {
            "schema_version": 1,
            "date": "2026-12-28",
            "track": "ankara",
            "race_number": 2,
            "horses": [{"number": 1}],
            "sixfold_legs": [{
                "coupon_number": 1,
                "start_number": 2,
                "race_number": 2,
                "selected_numbers": [1],
            }],
            "published_result": {
                "evaluation": {
                    "winner_number": 1,
                    "winner_prediction_rank": 1,
                    "ordered_pair": None,
                }
            },
        }

        with tempfile.TemporaryDirectory() as root:
            directory = os.path.join(root, "2026-12-28", "ankara")
            os.makedirs(directory)
            # The record claims to be race 2 but is stored as 01.json.
            with open(os.path.join(directory, "01.json"), "w", encoding="utf-8") as file:
                json.dump(snapshot, file)

            performance = aggregate_prediction_performance(root)
            # Explicit snapshot identity is authoritative for legacy alternate filenames.
            self.assertEqual(performance["overall"]["evaluated_races"], 1)
            summaries = aggregate_sixfold_coupon_results("ankara", now, root=root)
            self.assertEqual(len(summaries), 1)
            self.assertEqual(summaries[0]["evaluated_legs"], 1)
            self.assertEqual(summaries[0]["legs"][0]["race_number"], 2)
