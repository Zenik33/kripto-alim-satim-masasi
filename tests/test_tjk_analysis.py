import unittest

from tjk_analiz import (
    BUDGET_PER_COUPON,
    MAX_COMBINATIONS,
    UNIT_PRICE,
    form_score,
    build_coupon,
    find_sixfold_starts,
    has_complete_data,
    parse_form,
    format_report,
    strongest_ordered_pair,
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
