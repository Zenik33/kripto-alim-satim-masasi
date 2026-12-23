import unittest

from tjk_analiz import select_archived_ordered_pair


class ArchivedOrderedPairTests(unittest.TestCase):
    @staticmethod
    def horse(number, name, score):
        return {
            "number": number,
            "name": name,
            "score": score,
            "hp": 80,
            "form": [1, 2, 3],
            "reliability": 90.0,
        }

    def test_archive_uses_strongest_pair_across_all_races(self):
        races = [
            {
                "number": 1,
                "horses": [
                    self.horse(1, "FIRST_RACE_FIRST", 75.0),
                    self.horse(2, "FIRST_RACE_SECOND", 72.0),
                    self.horse(3, "FIRST_RACE_ALT", 69.0),
                ],
            },
            {
                "number": 5,
                "horses": [
                    self.horse(4, "BEST_RACE_FIRST", 90.0),
                    self.horse(5, "BEST_RACE_SECOND", 88.0),
                    self.horse(6, "BEST_RACE_ALT", 82.0),
                ],
            },
        ]

        pair = select_archived_ordered_pair(races)

        self.assertIsNotNone(pair)
        self.assertEqual(pair["race"]["number"], 5)
        self.assertEqual(pair["first"]["name"], "BEST_RACE_FIRST")
        self.assertEqual(pair["second"]["name"], "BEST_RACE_SECOND")
        self.assertEqual(pair["alternative"]["name"], "BEST_RACE_ALT")


if __name__ == "__main__":
    unittest.main()
