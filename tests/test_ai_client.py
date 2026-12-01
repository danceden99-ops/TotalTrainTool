"""Tests for ai_client.py: key cleaning, live test result mapping (with a fake network), model list."""
import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ai_client as ac

GOOD = "AIza" + "A" * 35          # 39 characters


class Resp:
    def __init__(self, data):
        self._b = json.dumps(data).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, body):
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(json.dumps(body).encode()))


MODELS_PAGE_1 = {"models": [
    {"name": "models/gemini-2.5-pro", "displayName": "Gemini 2.5 Pro", "supportedGenerationMethods": ["generateContent"], "inputTokenLimit": 1000000},
    {"name": "models/gemini-2.5-flash", "displayName": "Gemini 2.5 Flash", "supportedGenerationMethods": ["generateContent", "countTokens"]},
    {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
    {"name": "models/gemini-2.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]},
], "nextPageToken": "p2"}
MODELS_PAGE_2 = {"models": [
    {"name": "models/gemini-3.0-flash", "displayName": "Gemini 3 Flash", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-2.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemma-3-27b-it", "supportedGenerationMethods": ["generateContent"]},
]}


class CleanKeyTests(unittest.TestCase):
    def test_good_key_unchanged(self):
        r = ac.clean_key(GOOD)
        self.assertTrue(r.ok)
        self.assertEqual((r.key, r.fixes, r.warnings, r.errors), (GOOD, [], [], []))

    def test_leading_and_trailing_spaces_and_newline(self):
        r = ac.clean_key("  " + GOOD + " \r\n")
        self.assertEqual(r.key, GOOD)
        self.assertTrue(any("spaces or line breaks" in f for f in r.fixes))
        self.assertTrue(r.ok)

    def test_quotes_and_name_prefix(self):
        r = ac.clean_key('GEMINI_API_KEY="' + GOOD + '"')
        self.assertEqual(r.key, GOOD)
        self.assertTrue(r.ok)
        self.assertEqual(ac.clean_key("Bearer " + GOOD).key, GOOD)
        self.assertEqual(ac.clean_key("“" + GOOD + "”").key, GOOD)

    def test_hidden_characters(self):
        r = ac.clean_key("​" + GOOD + "﻿")
        self.assertEqual(r.key, GOOD)
        self.assertTrue(any("hidden" in f for f in r.fixes))

    def test_space_inside_is_an_error(self):
        r = ac.clean_key(GOOD[:20] + " " + GOOD[20:])
        self.assertFalse(r.ok)
        self.assertTrue(any("inside" in e for e in r.errors))

    def test_pasted_twice_is_an_error(self):
        r = ac.clean_key(GOOD[:30] * 2)
        self.assertFalse(r.ok)
        self.assertTrue(any("twice" in e for e in r.errors))

    def test_key_format_and_length_are_not_judged(self):
        for k in ("abc123def456ghi789jkl012mno345pq", "AQ." + "Ab8R-_" * 8 + "xyz",
                  "X" * 53, "k" * 12 + "9" * 11):
            r = ac.clean_key(k)
            self.assertTrue(r.ok, k)
            self.assertEqual((r.warnings, r.errors, r.fixes), ([], [], []), k)
            self.assertEqual(r.key, k)

    def test_equals_inside_an_unlabelled_key_is_kept(self):
        k = "AQ.Ab8RN6" + "x" * 30 + "=" + "y" * 10
        self.assertEqual(ac.clean_key(k).key, k)
        self.assertEqual(ac.clean_key("MY_TOKEN: " + "z" * 30).key, "z" * 30)

    def test_non_ascii_is_an_error(self):
        self.assertFalse(ac.clean_key("AIza" + "é" * 35).ok)

    def test_empty_inputs(self):
        for raw in (None, "", "   \n\t"):
            self.assertFalse(ac.clean_key(raw).ok)
            self.assertEqual(ac.clean_key(raw).feedback(), "")

    def test_mask_never_reveals_middle(self):
        m = ac.mask_key("AIzaSyD-1234567890abcdefghijklmnopqrstu")
        self.assertEqual(m, "AIza...rstu")
        self.assertEqual(ac.mask_key("short"), "set")
        self.assertEqual(ac.mask_key(""), "")


class LiveTestTests(unittest.TestCase):
    def test_valid_with_two_pages_and_filtering_and_order(self):
        calls = []

        def fake(url, key, timeout):
            calls.append((url, key))
            return Resp(MODELS_PAGE_1 if "pageToken" not in url else MODELS_PAGE_2)

        res = ac.test_key(GOOD, _open=fake)
        self.assertTrue(res.ok)
        ids = [m["id"] for m in res.models]
        self.assertEqual(ids, ["gemini-3.0-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.5-pro",
                               "gemma-3-27b-it"])
        self.assertEqual(len(calls), 2)
        self.assertIn("pageToken=p2", calls[1][0])
        self.assertTrue(all(GOOD not in u for u, _ in calls))        # key is never put in the URL
        self.assertTrue(all(k == GOOD for _, k in calls))            # it travels in the header argument

    def test_log_records_the_outcome_but_never_the_key(self):
        with self.assertLogs("totaltraintool", "INFO") as cm:
            ac.test_key(GOOD, _open=lambda u, k, t: Resp(MODELS_PAGE_2))
        text = "\n".join(cm.output)
        self.assertIn("AI key test: valid", text)
        self.assertIn("models=3", text)
        self.assertNotIn(GOOD, text)
        self.assertNotIn("AIza", text)

    def test_invalid_key(self):
        def fake(url, key, timeout):
            raise http_error(400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                                             "details": [{"reason": "API_KEY_INVALID"}]}})
        res = ac.test_key(GOOD, _open=fake)
        self.assertEqual(res.status, "invalid")
        self.assertNotIn(GOOD, res.message)

    def test_401_is_invalid(self):
        def fake(url, key, timeout):
            raise http_error(401, {"error": {"message": "bad"}})
        self.assertEqual(ac.test_key(GOOD, _open=fake).status, "invalid")

    def test_forbidden_and_rate_limited(self):
        def f403(url, key, timeout):
            raise http_error(403, {"error": {"message": "PERMISSION_DENIED"}})

        def f429(url, key, timeout):
            raise http_error(429, {"error": {"message": "quota"}})
        self.assertEqual(ac.test_key(GOOD, _open=f403).status, "forbidden")
        self.assertEqual(ac.test_key(GOOD, _open=f429).status, "rate_limited")

    def test_offline(self):
        def fake(url, key, timeout):
            raise urllib.error.URLError("no route")
        res = ac.test_key(GOOD, _open=fake)
        self.assertEqual(res.status, "offline")
        self.assertIn("LNWI", res.message)

    def test_timeout_is_offline(self):
        def fake(url, key, timeout):
            raise TimeoutError()
        self.assertEqual(ac.test_key(GOOD, _open=fake).status, "offline")

    def test_unexpected_http_and_garbage_reply(self):
        def f500(url, key, timeout):
            raise http_error(500, {"error": {"message": "boom"}})

        class Bad:
            def read(self): return b"not json"
            def __enter__(self): return self
            def __exit__(self, *a): return False
        self.assertEqual(ac.test_key(GOOD, _open=f500).status, "error")
        self.assertEqual(ac.test_key(GOOD, _open=lambda u, k, t: Bad()).status, "error")

    def test_empty_key_makes_no_call(self):
        def fake(url, key, timeout):
            raise AssertionError("should not be called")
        self.assertEqual(ac.test_key("  ", _open=fake).status, "empty")

    def test_valid_but_no_text_models(self):
        res = ac.test_key(GOOD, _open=lambda u, k, t: Resp({"models": [
            {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]}]}))
        self.assertTrue(res.ok)
        self.assertEqual(res.models, [])
        self.assertIn("no models", res.message)


class RedactionTests(unittest.TestCase):
    def test_submit_logs_redacts_the_key_but_keeps_the_model(self):
        import log_submitter
        out = log_submitter.sanitize_config_dict({"gemini_api_key": GOOD, "gemini_model": "gemini-2.5-flash",
                                                  "withrottle_host": "192.168.7.1"})
        self.assertEqual(out["gemini_api_key"], "***REDACTED***")
        self.assertEqual(out["gemini_model"], "gemini-2.5-flash")
        self.assertNotIn(GOOD, json.dumps(out))

    def test_config_defaults_have_no_key(self):
        import config
        c = config.AppConfig()
        self.assertEqual((c.gemini_api_key, c.gemini_model), ("", ""))


class SavedModelTests(unittest.TestCase):
    models = [{"id": "gemini-2.5-flash"}, {"id": "gemini-2.5-pro"}]

    def test_ok_and_nothing_to_check(self):
        self.assertEqual(ac.check_saved_model("gemini-2.5-flash", self.models), "")
        self.assertEqual(ac.check_saved_model("", self.models), "")
        self.assertEqual(ac.check_saved_model("old-model", []), "")

    def test_retired_model_warns(self):
        w = ac.check_saved_model("gemini-1.5-flash", self.models)
        self.assertIn("gemini-1.5-flash", w)
        self.assertIn("no longer offered", w)


if __name__ == "__main__":
    unittest.main()
