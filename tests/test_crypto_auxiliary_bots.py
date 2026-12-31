import unittest
from unittest.mock import mock_open, patch

import auxiliary_bots


class ShadowPerformanceReportTests(unittest.TestCase):
    def test_shadow_performance_lines_show_net_results_and_sample_size(self):
        data = {"shadow_statistics": {
            "4h": {"count": 12, "win_rate": 58.3333, "average": 0.42,
                   "pending": 7, "sample_strength": "kesifsel"},
            "12h": {"count": 4, "win_rate": 25.0, "average": -0.31,
                    "pending": 2, "sample_strength": "kesifsel"},
        }}
        lines = auxiliary_bots.shadow_performance_lines(data)
        self.assertEqual(len(lines), 2)
        self.assertIn("4h: 12 olcum", lines[0])
        self.assertIn("net basari %58.33", lines[0])
        self.assertIn("ortalama net %0.42", lines[0])
        self.assertIn("bekleyen 7", lines[0])

    def test_shadow_performance_lines_ignore_malformed_horizon_data(self):
        self.assertEqual(
            auxiliary_bots.shadow_performance_lines({
                "shadow_statistics": {
                    "4h": "broken",
                    "12h": {"count": True, "win_rate": None, "average": None},
                }
            }),
            ["Golge 12h: 0 olcum | net basari %- (GA95 -) | ortalama net %- | PF - | bekleyen 0 | kacirilan 0 | bozuk 0 | orneklem belirsiz"],
        )

    def test_shadow_performance_lines_show_cohorts_and_pending_filter_breakdowns(self):
        data = {"shadow_statistics": {
            "4h": {
                "count": 0,
                "pending": 56,
                "missed": 0,
                "invalid": 0,
                "win_rate": None,
                "average": None,
                "profit_factor": None,
                "win_rate_ci_95": None,
                "sample_strength": "kesifsel",
                "cohorts": {
                    "approved": {"count": 0, "pending": 0, "missed": 0},
                    "rejected_near_miss": {"count": 0, "pending": 56, "missed": 0},
                },
                "score_bands": {
                    "70-74": {"count": 0, "pending": 56, "missed": 0},
                },
                "rejection_reasons": {
                    "Gunluk puan yetersiz": {"count": 0, "pending": 56, "missed": 0},
                },
                "market_regimes": {
                    "bull_normal_vol": {"count": 0, "pending": 56, "missed": 0},
                },
            }
        }}
        lines = auxiliary_bots.shadow_performance_lines(data)
        joined = "\n".join(lines)
        self.assertIn("bekleyen 56", joined)
        self.assertIn("Yakin red: 0 olcum, 56 bekleyen", joined)
        self.assertIn("Puan 70-74: 0 olcum, 56 bekleyen", joined)
        self.assertIn("Red nedeni Gunluk puan yetersiz: 0 olcum, 56 bekleyen", joined)
        self.assertIn("Rejim bull_normal_vol: 0 olcum, 56 bekleyen", joined)

    def test_helper_reports_include_regime_and_shadow_performance(self):
        data = {
            "approved_candidates": [],
            "strategy_version": "v7.3",
            "market_regime": "bear_high_vol",
            "shadow_statistics": {
                "4h": {"count": 8, "win_rate": 37.5, "average": -0.65,
                       "pending": 3, "sample_strength": "kesifsel"}
            },
        }
        sent = []
        with patch.object(auxiliary_bots, "telegram_send",
                          side_effect=lambda t, c, m, n: sent.append((m, n))):
            auxiliary_bots.report_supheci("token", "chat", data)
            auxiliary_bots.report_gunlukcu("token", "chat", {
                **data,
                "portfolio": {"performance": {}, "initial_balance": 100,
                              "cash": 100, "realized_pnl_total": 0},
            })
        self.assertIn("Strateji: v7.3", sent[0][0])
        self.assertIn("BTC piyasa rejimi: bear_high_vol", sent[0][0])
        self.assertIn("Golge 4h: 8 olcum", sent[0][0])
        self.assertIn("Golge 4h: 8 olcum", sent[1][0])



class AuxiliaryDeliveryIsolationTests(unittest.TestCase):
    def test_one_helper_timeout_does_not_fail_main_or_mark_report_sent(self):
        valid_data = {
            "approved_candidates": [],
            "portfolio": {},
        }
        saved_states = []

        with patch("auxiliary_bots.os.path.exists", return_value=True), \
             patch("builtins.open", mock_open(read_data="{}")), \
             patch("auxiliary_bots.json.load", return_value=valid_data), \
             patch("auxiliary_bots.validate_scan_freshness", return_value=valid_data), \
             patch("auxiliary_bots.load_schedule_state", return_value={}), \
             patch("auxiliary_bots.save_schedule_state",
                   side_effect=lambda state: saved_states.append(dict(state))), \
             patch("auxiliary_bots.os.getenv",
                   side_effect=lambda key: "chat" if key == "TELEGRAM_CHAT_ID" else "token"), \
             patch("auxiliary_bots.report_giris_cikis"), \
             patch("auxiliary_bots.report_supheci"), \
             patch("auxiliary_bots.report_risk"), \
             patch("auxiliary_bots.report_haberci", side_effect=TimeoutError()), \
             patch("auxiliary_bots.report_gunlukcu"):
            failures = auxiliary_bots.main()

        self.assertEqual(failures, ["Masa Haberci"])
        self.assertTrue(saved_states)
        self.assertTrue(all("haberci_bucket" not in state for state in saved_states))
        self.assertIn("gunlukcu_date", saved_states[-1])


if __name__ == "__main__":
    unittest.main()
