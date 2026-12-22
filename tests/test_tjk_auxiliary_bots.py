import unittest

from tjk_auxiliary_bots import message_fingerprint, should_send_message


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


if __name__ == "__main__":
    unittest.main()
