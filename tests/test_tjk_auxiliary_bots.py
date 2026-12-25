import unittest

from tjk_auxiliary_bots import message_fingerprint, report_haberci, should_send_message


class TJKAuxiliaryBotTests(unittest.TestCase):
    def test_identical_message_is_sent_only_once(self):
        schedule = {}
        message = "Ayni TJK raporu"
        self.assertTrue(should_send_message(schedule, "GIRISCIKIS_BOT_TOKEN", message))
        schedule["message_hash_GIRISCIKIS_BOT_TOKEN"] = message_fingerprint(message)
        self.assertFalse(should_send_message(schedule, "GIRISCIKIS_BOT_TOKEN", message))

    def test_changed_message_is_sent_again(self):
        schedule = {
            "message_hash_RISK_BOT_TOKEN": message_fingerprint("Eski rapor")
        }
        self.assertTrue(should_send_message(schedule, "RISK_BOT_TOKEN", "Yeni rapor"))

    def test_each_bot_has_independent_deduplication(self):
        schedule = {
            "message_hash_GIRISCIKIS_BOT_TOKEN": message_fingerprint("Rapor")
        }
        self.assertTrue(should_send_message(schedule, "SUPHECI_BOT_TOKEN", "Rapor"))

    def test_fingerprint_is_stable_and_content_sensitive(self):
        self.assertEqual(message_fingerprint("abc"), message_fingerprint("abc"))
        self.assertNotEqual(message_fingerprint("abc"), message_fingerprint("abcd"))


    def test_haberci_reports_official_pdf_as_actual_source(self):
        message = report_haberci({
            "date": "2026-12-25",
            "status": {"ADANA": "8 kosu okundu."},
            "track_details": {"ADANA": {"source_kind": "PDF"}},
        })
        self.assertIn("ADANA: 8 kosu okundu. | Kaynak: TJK resmi PDFOzet", message)
        self.assertNotIn("Kaynak: tjkbulten.com", message)

    def test_haberci_reports_html_source_per_track(self):
        message = report_haberci({
            "status": {"BURSA": "8 kosu okundu."},
            "track_details": {"BURSA": {"source_kind": "HTML"}},
        })
        self.assertIn("BURSA: 8 kosu okundu. | Kaynak: tjkbulten.com", message)

    def test_haberci_never_guesses_source_for_failed_track(self):
        message = report_haberci({
            "status": {"ANKARA": "HTML ve PDF kaynagi basarisiz."},
            "track_details": {},
        })
        self.assertIn("ANKARA: HTML ve PDF kaynagi basarisiz. | Kaynak: Kaynak dogrulanamadi", message)
        self.assertNotIn("Kaynak: tjkbulten.com", message)


if __name__ == "__main__":
    unittest.main()
