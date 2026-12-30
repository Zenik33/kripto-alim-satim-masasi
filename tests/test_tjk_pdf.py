import os
import unittest
from pathlib import Path

from tjk_analiz import (
    _validate_pdf_race_sequence,
    find_sixfold_starts,
    map_pdfozet_horse_row,
    pdf_marker_belongs_to_race_table,
    parse_pdf_races,
)


FIXTURE_DIR = Path(os.environ.get("TJK_PDF_FIXTURE_DIR", "tjk-pdf-probe"))


class TJKPDFBinaryTests(unittest.TestCase):
    def test_sixfold_marker_is_associated_with_the_next_race_table(self):
        # Marker lies in the section after the previous race table and before
        # the current horse table; distance from the table bottom is irrelevant.
        marker = (40, 400, 450, 415)
        current_table = (30, 310, 470, 620)
        self.assertTrue(
            pdf_marker_belongs_to_race_table(
                marker,
                current_table,
                previous_race_table_bottom=180,
            )
        )

    def test_first_race_sixfold_marker_works_without_previous_race(self):
        marker = (7.5, 116.0, 295.9, 139.1)
        current_table = (7.7, 21.6, 296.9, 124.8)
        self.assertTrue(
            pdf_marker_belongs_to_race_table(marker, current_table)
        )

    def test_pdf_marker_extending_below_table_bbox_still_matches_race(self):
        marker = (7.5, 397.0, 295.8, 410.4)
        current_table = (7.7, 274.9, 295.8, 394.5)
        self.assertTrue(
            pdf_marker_belongs_to_race_table(
                marker,
                current_table,
                previous_race_table_bottom=253.5,
            )
        )

    def test_sixfold_marker_from_previous_race_is_not_reused(self):
        marker = (40, 150, 450, 165)
        current_table = (30, 310, 470, 620)
        self.assertFalse(
            pdf_marker_belongs_to_race_table(
                marker,
                current_table,
                previous_race_table_bottom=180,
            )
        )

    def test_sixfold_marker_in_another_column_is_not_associated(self):
        marker = (600, 210, 900, 225)
        current_table = (30, 310, 470, 620)
        self.assertFalse(
            pdf_marker_belongs_to_race_table(
                marker,
                current_table,
                previous_race_table_bottom=180,
            )
        )

    def test_pdfozet_row_mapper_supports_legacy_standard_and_trainer_layouts(self):
        legacy = [str(i) for i in range(11)]
        standard = ["1", "HORSE", "", "KG", "AGE", "WEIGHT", "JOCKEY", "OWNER", "72", "5", "3", "123456"]
        with_trainer = ["1", "HORSE", "", "KG", "AGE", "WEIGHT", "JOCKEY", "OWNER", "TRAINER", "72", "5", "3", "123456"]

        self.assertEqual(map_pdfozet_horse_row(legacy), legacy)
        self.assertEqual(
            map_pdfozet_horse_row(standard),
            ["1", "HORSE", "KG", "AGE", "WEIGHT", "JOCKEY", "OWNER", "72", "5", "3", "123456"],
        )
        self.assertEqual(
            map_pdfozet_horse_row(with_trainer),
            ["1", "HORSE", "KG", "AGE", "WEIGHT", "JOCKEY", "OWNER", "72", "5", "3", "123456"],
        )
        self.assertIsNone(map_pdfozet_horse_row(["x"] * 14))

    def read_fixture(self, name):
        path = FIXTURE_DIR / name
        if not path.is_file():
            self.skipTest(f"Resmî PDF fixture bulunamadı: {path}")
        return path.read_bytes()

    def test_antalya_pdfozet_binary_is_parsed_and_sorted(self):
        pdf = self.read_fixture("antalya-pdfozet.pdf")
        races = parse_pdf_races(
            pdf, "Antalya",
            "https://medya-cdn.tjk.org/raporftp/TJKPDF/2026/2026-12-24/PDFOzet/GunlukYarisProgrami/24.12.2026-Antalya-GunlukYarisProgrami-TR.pdf",
            "24.12.2026",
        )
        self.assertEqual([race["number"] for race in races], list(range(1, 9)))
        self.assertEqual(races[0]["time"], "17:45")
        self.assertEqual(races[0]["distance"], "1500 m")
        self.assertEqual(races[0]["surface"], "Sentetik")
        self.assertEqual(len(races[0]["horses"]), 10)
        first = next(horse for horse in races[0]["horses"] if horse["number"] == 1)
        self.assertEqual(first["name"], "TEMERARIO")
        self.assertEqual(first["hp"], 30.0)
        self.assertEqual(first["kgs"], 9)
        self.assertEqual(first["s20"], 15)
        self.assertEqual(first["form"], [5, 3, 3, 8, 4, 7])

        # Eksik HP ve kısa form uydurulmaz; KGS/s20 ayrı sütunlardan korunur.
        short_history = next(
            horse for horse in races[0]["horses"] if horse["number"] == 4
        )
        self.assertIsNone(short_history["hp"])
        self.assertEqual(short_history["form"], [5])
        self.assertEqual(short_history["kgs"], 23)
        self.assertEqual(short_history["s20"], 19)

        # PDF'deki yıl/blok ayraçlı form da aynı parser ile çözülür.
        block_form = next(
            horse for horse in races[3]["horses"] if horse["number"] == 10
        )
        self.assertEqual(block_form["name"], "ÖNCÜÖZGÜR")
        self.assertEqual(block_form["form"], [4, 6, 0, 0, 6, 8])
        self.assertTrue(races[0]["sixfold_start"])
        self.assertTrue(races[2]["sixfold_start"])

    def test_izmir_pdfozet_binary_is_parsed_with_kgs_s20_and_form(self):
        pdf = self.read_fixture("izmir-pdfozet.pdf")
        races = parse_pdf_races(
            pdf, "İzmir",
            "https://medya-cdn.tjk.org/raporftp/TJKPDF/2026/2026-12-24/PDFOzet/GunlukYarisProgrami/24.12.2026-%C4%B0zmir-GunlukYarisProgrami-TR.pdf",
            "24.12.2026",
        )
        self.assertEqual([race["number"] for race in races], list(range(1, 9)))
        self.assertEqual(races[0]["time"], "14:30")
        self.assertEqual(races[0]["distance"], "1600 m")
        self.assertEqual(races[0]["surface"], "Kum")
        first = next(horse for horse in races[0]["horses"] if horse["number"] == 1)
        self.assertEqual(first["name"], "ÇEŞME KALESİ")
        self.assertEqual(first["hp"], 74.0)
        self.assertEqual(first["kgs"], 82)
        self.assertEqual(first["s20"], 13)
        self.assertEqual(first["form"], [5, 3, 7, 0, 0, 0])
        self.assertTrue(races[0]["sixfold_start"])
        self.assertTrue(races[2]["sixfold_start"])

    def test_bursa_pdfozet_binary_is_parsed_from_another_date_and_layout(self):
        pdf = self.read_fixture("bursa-20261225-pdfozet.pdf")
        races = parse_pdf_races(
            pdf, "Bursa",
            "https://medya-cdn.tjk.org/raporftp/TJKPDF/2026/2026-12-25/PDFOzet/GunlukYarisProgrami/25.12.2026-Bursa-GunlukYarisProgrami-TR.pdf",
            "25.12.2026",
        )
        self.assertEqual([race["number"] for race in races], list(range(1, 9)))
        self.assertEqual(races[0]["time"], "13:30")
        self.assertEqual(races[0]["distance"], "1200 m")
        self.assertEqual(races[0]["surface"], "Kum")
        self.assertEqual(len(races[0]["horses"]), 11)
        first = next(horse for horse in races[0]["horses"] if horse["number"] == 1)
        self.assertEqual(first["name"], "NADİDE KIZ")
        self.assertEqual(first["hp"], 36.0)
        self.assertEqual(first["kgs"], 133)
        self.assertEqual(first["s20"], 17)
        self.assertEqual(first["form"], [7, 2, 4, 4, 2, 4])
        self.assertTrue(races[0]["sixfold_start"])
        self.assertTrue(races[2]["sixfold_start"])

    def test_pdf_from_another_date_is_rejected(self):
        pdf = self.read_fixture("antalya-pdfozet.pdf")
        with self.assertRaisesRegex(ValueError, "tarihi.*eşleşmiyor"):
            parse_pdf_races(pdf, "Antalya", "fixture.pdf", "25.12.2026")

    def test_pdf_from_another_track_is_rejected(self):
        pdf = self.read_fixture("antalya-pdfozet.pdf")
        with self.assertRaisesRegex(ValueError, "hipodrom adı.*eşleşmiyor"):
            parse_pdf_races(pdf, "İzmir", "fixture.pdf", "24.12.2026")


    def test_incomplete_or_duplicate_pdf_race_sequence_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "eksik, yinelenmiş veya sırasız"):
            _validate_pdf_race_sequence([
                {"number": 1}, {"number": 2}, {"number": 4},
            ])
        with self.assertRaisesRegex(ValueError, "eksik, yinelenmiş veya sırasız"):
            _validate_pdf_race_sequence([
                {"number": 1}, {"number": 1},
            ])

    def test_empty_pdf_race_sequence_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "doğrulanabilir koşu tablosu"):
            _validate_pdf_race_sequence([])

    def test_non_pdf_bytes_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "geçerli bir PDF"):
            parse_pdf_races(b"not a pdf", "Antalya", "fixture", "24.12.2026")


    def test_pdf_signature_with_corrupt_body_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "PDF açılamadı"):
            parse_pdf_races(
                b"%PDF-1.7\\nthis is not a valid PDF body",
                "Antalya",
                "corrupt.pdf",
                "24.12.2026",
            )

    def test_expected_date_is_required_for_pdf_validation(self):
        pdf = self.read_fixture("antalya-pdfozet.pdf")
        with self.assertRaisesRegex(ValueError, "beklenen tarih zorunludur"):
            parse_pdf_races(pdf, "Antalya", "fixture.pdf", "")



    def test_adana_resmiprogram_binary_uses_current_layout_and_long_date(self):
        pdf = self.read_fixture("adana-resmiprogram.pdf")
        source_url = (
            "https://medya-cdn.tjk.org/resmiprogram/2026/"
            "20261227-resmi-program-Adana.pdf"
        )
        races = parse_pdf_races(pdf, "ADANA", source_url, "27.12.2026")
        self.assertEqual([race["number"] for race in races], list(range(1, 9)))
        self.assertEqual(races[0]["time"], "17:45")
        self.assertEqual(races[0]["distance"], "2000 m")
        self.assertEqual(races[0]["surface"], "Sentetik")
        first = next(horse for horse in races[0]["horses"] if horse["number"] == 1)
        self.assertEqual(first["name"], "DİNAMİT KIZ")
        self.assertEqual(first["hp"], 65.0)
        self.assertEqual(first["form"], [2, 8, 1, 6, 8, 2])
        self.assertTrue(races[0]["sixfold_start"])
        self.assertTrue(races[2]["sixfold_start"])


    def test_izmir_resmiprogram_binary_parses_turkish_track_and_current_layout(self):
        pdf = self.read_fixture("izmir-resmiprogram.pdf")
        source_url = (
            "https://medya-cdn.tjk.org/resmiprogram/2026/"
            "20261227-resmi-program-%C4%B0zmir.pdf"
        )
        races = parse_pdf_races(pdf, "IZMIR", source_url, "27.12.2026")
        self.assertEqual([race["number"] for race in races], list(range(1, 9)))
        self.assertEqual(races[0]["time"], "14:30")
        self.assertEqual(races[0]["distance"], "1600 m")
        self.assertEqual(races[0]["surface"], "Kum")
        first = next(horse for horse in races[0]["horses"] if horse["number"] == 1)
        self.assertEqual(first["name"], "ALTIN KÜPELİ")
        self.assertEqual(first["hp"], 8.0)
        self.assertEqual(first["form"], [9, 9, 9])
        self.assertTrue(races[0]["sixfold_start"])
        self.assertTrue(races[2]["sixfold_start"])

        # Race 6 announces a combined sixfold pool, but it is not a
        # complete six-race coupon within this eight-race card.
        self.assertTrue(races[5]["sixfold_start"])
        self.assertEqual(races[5]["time"], "17:00")
        self.assertEqual(races[5]["distance"], "1600 m")
        self.assertEqual(len(races[5]["horses"]), 8)
        boaz = next(horse for horse in races[5]["horses"] if horse["number"] == 1)
        self.assertEqual(boaz["name"], "BOAZ")
        self.assertEqual(boaz["hp"], 74.0)
        self.assertEqual(boaz["form"], [4, 5, 7, 5, 8, 6])
        self.assertEqual(find_sixfold_starts("", races), [1, 3])


if __name__ == "__main__":
    unittest.main()
