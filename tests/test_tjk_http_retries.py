import unittest

from tjk_analiz import TJK_HTTP_RETRY, session


class TjkHttpRetryTests(unittest.TestCase):
    def test_retries_only_transient_http_statuses(self):
        self.assertEqual(
            TJK_HTTP_RETRY.status_forcelist,
            frozenset({429, 500, 502, 503, 504}),
        )
        self.assertNotIn(403, TJK_HTTP_RETRY.status_forcelist)
        self.assertEqual(TJK_HTTP_RETRY.total, 3)
        self.assertEqual(TJK_HTTP_RETRY.backoff_factor, 0.8)
        self.assertTrue(TJK_HTTP_RETRY.respect_retry_after_header)

    def test_retry_policy_is_attached_to_both_http_adapters(self):
        for url in ("https://example.com", "http://example.com"):
            adapter = session.get_adapter(url)
            self.assertEqual(adapter.max_retries.status_forcelist, TJK_HTTP_RETRY.status_forcelist)
            self.assertEqual(adapter.max_retries.allowed_methods, frozenset({"GET"}))


if __name__ == "__main__":
    unittest.main()
