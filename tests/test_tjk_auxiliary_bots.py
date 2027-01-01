import unittest

from datetime import datetime, timezone, timedelta

from tjk_auxiliary_bots import (
    message_fingerprint,
    report_haberci,
    report_supheci,
    should_send_message,
    validate_state_freshness,
)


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
        self.assertIn("ADANA: 8 kosu okundu. | Kaynak: TJK resmi PDF", message)
        self.assertNotIn("Kaynak: tjkbulten.com", message)

    def test_haberci_identifies_track_outside_official_season(self):
        message = report_haberci({
            "status": {"ADANA": "Resmî 2027 yıllık yarış takvimine göre sezon dışında."},
            "track_details": {"ADANA": {"source_kind": "NOT_SCHEDULED"}},
        })
        self.assertIn("Kaynak: TJK resmi yillik takvimine gore sezon disi", message)

    def test_haberci_reports_html_source_per_track(self):
        message = report_haberci({
            "status": {"BURSA": "8 kosu okundu."},
            "track_details": {"BURSA": {"source_kind": "HTML"}},
        })
        self.assertIn("BURSA: 8 kosu okundu. | Kaynak: tjkbulten.com", message)

    def test_haberci_reports_actual_source_when_no_races_were_found(self):
        message = report_haberci({
            "date": "2026-12-25T10:00:00+03:00",
            "status": {"ADANA": "Kaynaklara erişildi ancak doğrulanabilir koşu bulunamadı."},
            "track_details": {"ADANA": {
                "race_count": 0,
                "horse_count": 0,
                "source_kind": "PDF",
                "source_url": "https://example.invalid/program.pdf",
                "coupons": [],
                "strongest_ordered_pair": None,
            }},
        })
        self.assertIn(
            "ADANA: Kaynaklara erişildi ancak doğrulanabilir koşu bulunamadı. | Kaynak: TJK resmi PDF",
            message,
        )

    def test_haberci_reports_actual_source_when_races_fail_validation(self):
        message = report_haberci({
            "status": {"BURSA": "Kaynak okundu ancak geçerli koşu verisi doğrulanamadı."},
            "track_details": {"BURSA": {
                "race_count": 0,
                "horse_count": 0,
                "source_kind": "HTML",
                "source_url": "https://tjkbulten.com/bursa",
                "coupons": [],
                "strongest_ordered_pair": None,
            }},
        })
        self.assertIn(
            "BURSA: Kaynak okundu ancak geçerli koşu verisi doğrulanamadı. | Kaynak: tjkbulten.com",
            message,
        )

    def test_haberci_never_guesses_source_for_failed_track(self):
        message = report_haberci({
            "status": {"ANKARA": "HTML ve PDF kaynagi basarisiz."},
            "track_details": {},
        })
        self.assertIn("ANKARA: HTML ve PDF kaynagi basarisiz. | Kaynak: Kaynak dogrulanamadi", message)
        self.assertNotIn("Kaynak: tjkbulten.com", message)

    def test_haberci_identifies_both_sources_failed(self):
        message = report_haberci({
            "status": {"ADANA": "Okuma hatasi: HTML 403; resmi PDF indirilemedi."},
            "track_details": {"ADANA": {
                "source_kind": "UNAVAILABLE",
                "source_error_type": "RuntimeError",
                "source_error_message": "HTML 403; resmi PDF indirilemedi.",
            }},
        })
        self.assertIn(
            "ADANA: Okuma hatasi: HTML 403; resmi PDF indirilemedi. | Kaynak: HTML ve resmi PDF kaynaklari basarisiz",
            message,
        )
        self.assertNotIn("Kaynak: tjkbulten.com", message)

    def test_fresh_state_is_accepted(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": (now - timedelta(minutes=10)).isoformat(),
            "status": {"ADANA": "8 kosu okundu."},
            "track_details": {"ADANA": {}},
        }
        self.assertIs(validate_state_freshness(state, now=now), state)

    def test_stale_state_is_rejected(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": (now - timedelta(minutes=46)).isoformat(),
            "status": {},
            "track_details": {},
        }
        with self.assertRaisesRegex(RuntimeError, "verisi eski"):
            validate_state_freshness(state, now=now)

    def test_future_state_is_rejected(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": (now + timedelta(minutes=6)).isoformat(),
            "status": {},
            "track_details": {},
        }
        with self.assertRaisesRegex(RuntimeError, "gelecekte"):
            validate_state_freshness(state, now=now)

    def test_naive_or_missing_timestamp_is_rejected(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        for stamp in ("2026-12-25T08:00:00", None):
            with self.subTest(stamp=stamp):
                state = {"date": stamp, "status": {}, "track_details": {}}
                with self.assertRaises(RuntimeError):
                    validate_state_freshness(state, now=now)

    def test_incomplete_state_shape_is_rejected(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {"date": now.isoformat(), "status": []}
        with self.assertRaisesRegex(RuntimeError, "eksik/bozuk"):
            validate_state_freshness(state, now=now)

    def test_coupon_budget_and_combination_limits_are_enforced(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        valid_coupon = {
            "coupon_number": 1,
            "start_number": 1,
            "combinations": 4,
            "cost": 4.0,
            "legs": [{
                "race_number": 1,
                "horses": [{"number": 1, "name": "A"}, {"number": 2, "name": "B"}],
            }],
        }
        for changes in (
            {"cost": "4 TL"},
            {"cost": float("nan")},
            {"cost": float("inf")},
            {"cost": -1},
            {"cost": 100.01},
            {"combinations": True},
            {"combinations": 0},
            {"combinations": 81},
            {"legs": []},
            {"legs": [{"race_number": 0, "horses": [{"number": 1, "name": "A"}]}]},
            {"legs": [{"race_number": 1, "horses": [
                {"number": 1, "name": "A"}, {"number": 1, "name": "A tekrar"}
            ]}]},
        ):
            coupon = {**valid_coupon, **changes}
            state = {
                "date": now.isoformat(),
                "status": {"ADANA": "ok"},
                "track_details": {"ADANA": {"coupons": [coupon]}},
            }
            with self.subTest(changes=changes):
                with self.assertRaises(RuntimeError):
                    validate_state_freshness(state, now=now)

    def test_valid_coupon_budget_shape_is_accepted(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": now.isoformat(),
            "status": {"ADANA": "ok"},
            "track_details": {"ADANA": {"coupons": [{
                "coupon_number": 1,
                "start_number": 1,
                "combinations": 4,
                "cost": 4.0,
                "legs": [{
                    "race_number": 1,
                    "horses": [{"number": 1, "name": "A"}, {"number": 2, "name": "B"}],
                }],
            }]}},
        }
        self.assertIs(validate_state_freshness(state, now=now), state)

    def test_aggregate_counts_must_match_per_track_details(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": now.isoformat(),
            "race_count": 3,
            "horse_count": 8,
            "status": {"ADANA": "ok", "BURSA": "ok"},
            "track_details": {
                "ADANA": {"race_count": 2, "horse_count": 5, "coupons": [], "coupon_count": 0},
                "BURSA": {"race_count": 1, "horse_count": 3, "coupons": [], "coupon_count": 0},
            },
        }
        self.assertIs(validate_state_freshness(state, now=now), state)
        state["race_count"] = 4
        with self.assertRaisesRegex(RuntimeError, "hipodrom toplami"):
            validate_state_freshness(state, now=now)

    def test_per_track_coupon_count_must_match_coupon_list(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": now.isoformat(),
            "status": {"ADANA": "ok"},
            "track_details": {"ADANA": {"coupon_count": 1, "coupons": []}},
        }
        with self.assertRaisesRegex(RuntimeError, "kupon sayisi"):
            validate_state_freshness(state, now=now)

    def test_report_risk_explains_independent_coupon_budgets(self):
        from tjk_auxiliary_bots import report_risk
        message = report_risk({
            "race_count": 2,
            "horse_count": 4,
            "status": {"ADANA": "ok"},
            "track_details": {"ADANA": {"coupons": [
                {"cost": 12.0, "combinations": 12},
                {"cost": 20.0, "combinations": 20},
            ]}},
        })
        self.assertIn("Kupon maliyetleri toplami (bagimsiz kuponlar): 32.00 TL", message)
        self.assertIn("Bu toplam tek bir bahis butcesi degildir", message)

    def test_track_status_and_detail_keys_must_match(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": now.isoformat(),
            "status": {"ADANA": "ok"},
            "track_details": {"BURSA": {"source_kind": "HTML"}},
        }
        with self.assertRaisesRegex(RuntimeError, "durum listesi"):
            validate_state_freshness(state, now=now)

    def test_nonempty_track_statuses_require_matching_details(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": now.isoformat(),
            "status": {"ADANA": "Okuma hatasi: 403"},
            "track_details": {},
        }
        with self.assertRaisesRegex(RuntimeError, "durum listesi"):
            validate_state_freshness(state, now=now)

    def test_empty_status_and_detail_maps_are_consistent(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": now.isoformat(),
            "status": {},
            "track_details": {},
        }
        self.assertIs(validate_state_freshness(state, now=now), state)

    def test_unknown_track_names_are_rejected(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": now.isoformat(),
            "status": {"ADANA": "ok", "DUMMY": "8 kosu okundu."},
            "track_details": {"ADANA": {}, "DUMMY": {}},
        }
        with self.assertRaisesRegex(RuntimeError, "desteklenmeyen hipodrom"):
            validate_state_freshness(state, now=now)

    def test_unpublished_program_is_valid_and_reported_as_information(self):
        now = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": now.isoformat(),
            "status": {
                "ADANA": (
                    "Bu tarih/hipodrom icin resmi program PDF'i bulunamadi (404); "
                    "sonraki taramada tekrar denenecek."
                )
            },
            "track_details": {
                "ADANA": {
                    "race_count": 0,
                    "horse_count": 0,
                    "source_kind": "NOT_PUBLISHED",
                    "source_url": "",
                    "sixfold_starts": [],
                    "coupon_count": 0,
                    "coupons": [],
                    "strongest_ordered_pair": None,
                }
            },
        }

        validate_state_freshness(state, now=now)
        haberci = report_haberci(state)
        supheci = report_supheci(state)

        self.assertIn("Resmi program PDF'i bulunamadi (404)", haberci)
        self.assertIn("resmi program PDF'i bulunamadi; tahmin uretilmedi.", supheci)
        self.assertNotIn("dogrulanmis kosu yok", supheci)

    def test_unknown_source_kind_is_rejected(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        state = {
            "date": now.isoformat(),
            "status": {"ADANA": "ok"},
            "track_details": {"ADANA": {"source_kind": "MYSTERY"}},
        }
        with self.assertRaisesRegex(RuntimeError, "kaynak turu"):
            validate_state_freshness(state, now=now)

    def test_malformed_track_details_are_rejected(self):
        now = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
        cases = [
            {"status": {"ADANA": "ok"}, "track_details": {"ADANA": []}},
            {"status": {"ADANA": "ok"}, "track_details": {"ADANA": {"coupons": {}}}},
            {"status": {"ADANA": "ok"}, "track_details": {"ADANA": {
                "strongest_ordered_pair": {"first": {"number": 1, "name": "A"}}
            }}},
            {"status": {"ADANA": "ok"}, "track_details": {"ADANA": {
                "coupons": [{"legs": [{"horses": [{"number": True, "name": "A"}]}]}]
            }}},
            {"status": {"ADANA": "ok"}, "track_details": {"ADANA": {
                "strongest_ordered_pair": {
                    "race_number": 0,
                    "first": {"number": 1, "name": "A"},
                    "second": {"number": 2, "name": "B"},
                    "alternative": {"number": 3, "name": "C"},
                }
            }}},
            {"status": {"ADANA": "ok"}, "track_details": {"ADANA": {
                "strongest_ordered_pair": {
                    "race_number": 1,
                    "first": {"number": 1, "name": "A"},
                    "second": {"number": 1, "name": "A tekrar"},
                    "alternative": {"number": 3, "name": "C"},
                }
            }}},
            {"status": {"ADANA": 123}, "track_details": {}},
        ]
        for fields in cases:
            with self.subTest(fields=fields):
                state = {"date": now.isoformat(), **fields}
                with self.assertRaises(RuntimeError):
                    validate_state_freshness(state, now=now)


if __name__ == "__main__":
    unittest.main()
