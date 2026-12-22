import unittest

from tjk_analiz import (
    BUDGET_PER_COUPON,
    MAX_COMBINATIONS,
    UNIT_PRICE,
    form_score,
    has_complete_data,
    parse_form,
    format_report,
)


class TJKAnalysisTests(unittest.TestCase):
    def test_year_separator_form_is_split_into_finishes(self):
        self.assertEqual(parse_form("158-477"), [1, 5, 8, 4, 7, 7])

    def test_compact_form_keeps_last_six_results(self):
        self.assertEqual(parse_form("1234567"), [2, 3, 4, 5, 6, 7])

    def test_explicit_tenth_or_worse_is_zero(self):
        self.assertEqual(parse_form("10-1-2"), [0, 1, 2])

    def test_rightmost_form_result_has_highest_weight(self):
        self.assertGreater(form_score([5, 1]), form_score([1, 5]))

    def test_coupon_budget_is_exactly_eighty_combinations(self):
        self.assertEqual(MAX_COMBINATIONS, 80)
        self.assertAlmostEqual(MAX_COMBINATIONS * UNIT_PRICE, BUDGET_PER_COUPON)

    def test_complete_data_requires_two_form_results_and_positive_hp(self):
        self.assertTrue(has_complete_data({"form": [3, 2], "hp": 45}))
        self.assertFalse(has_complete_data({"form": [3], "hp": 45}))
        self.assertFalse(has_complete_data({"form": [3, 2], "hp": 0}))
        self.assertFalse(has_complete_data({"form": [3, 2], "hp": None}))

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
            ],
        }
        report = format_report("TEST", [race], [], [], None)
        main_section = report.split("⚠️ EKSİK VERİ", 1)[0]
        self.assertIn("VALID HORSE", main_section)
        self.assertNotIn("MISSING HP", main_section)
        self.assertIn("MISSING HP", report)
        self.assertIn("Ana seçim dışı", report)


if __name__ == "__main__":
    unittest.main()
