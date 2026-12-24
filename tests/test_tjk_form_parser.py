import unittest

import tjk_analiz


class OfficialTjkFormParserTests(unittest.TestCase):
    def test_year_block_form_with_four_digit_prefix_is_split_into_digits(self):
        self.assertEqual(
            tjk_analiz.parse_form("4600-68"),
            [4, 6, 0, 0, 6, 8],
        )

    def test_year_block_form_with_leading_zero_is_preserved(self):
        self.assertEqual(
            tjk_analiz.parse_form("0-78863"),
            [0, 7, 8, 8, 6, 3],
        )

    def test_explicit_tenth_place_remains_a_single_zero_result(self):
        self.assertEqual(
            tjk_analiz.parse_form("10-1-2"),
            [0, 1, 2],
        )

    def test_compact_six_digit_form_remains_unchanged(self):
        self.assertEqual(
            tjk_analiz.parse_form("203232"),
            [2, 0, 3, 2, 3, 2],
        )


if __name__ == "__main__":
    unittest.main()
