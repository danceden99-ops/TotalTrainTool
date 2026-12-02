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
        self.assertIn("AI key test (gemini): valid", text)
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


def ok_reply(text="Hello", **extra):
    d = {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}],
         "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 7}}
    d.update(extra)
    return d


class ChatTests(unittest.TestCase):
    TURNS = [("user", "SECRET-QUESTION about loco 3")]

    def run_chat(self, outcome, turns=None, **kw):
        seen = {}

        def opener(url, key, body, timeout):
            seen.update(url=url, key=key, body=json.loads(body.decode()), timeout=timeout)
            if isinstance(outcome, Exception):
                raise outcome
            return Resp(outcome)

        res = ac.chat(GOOD, kw.pop("model", "gemini-2.5-flash"), kw.pop("system", "RULES"), turns or self.TURNS,
                      _open=opener, **kw)
        return res, seen

    def test_success_and_request_shape(self):
        res, seen = self.run_chat(ok_reply("The answer"))
        self.assertTrue(res.success)
        self.assertEqual((res.status, res.reply_text, res.prompt_tokens, res.reply_tokens), ("ok", "The answer", 120, 7))
        self.assertTrue(seen["url"].endswith("/models/gemini-2.5-flash:generateContent"))
        self.assertNotIn(GOOD, seen["url"])                         # the key goes in a header, never the URL
        self.assertEqual(seen["key"], GOOD)
        self.assertEqual(seen["body"]["systemInstruction"]["parts"][0]["text"], "RULES")
        self.assertEqual(seen["body"]["contents"], [{"role": "user", "parts": [{"text": self.TURNS[0][1]}]}])

    def test_history_roles_are_sent_in_order(self):
        turns = [("user", "a"), ("model", "b"), ("user", "c")]
        _, seen = self.run_chat(ok_reply(), turns=turns)
        self.assertEqual([c["role"] for c in seen["body"]["contents"]], ["user", "model", "user"])

    def test_no_system_text_means_no_system_field(self):
        _, seen = self.run_chat(ok_reply(), system="")
        self.assertNotIn("systemInstruction", seen["body"])

    def test_parts_are_joined_and_thoughts_skipped(self):
        data = {"candidates": [{"content": {"parts": [{"text": "hidden", "thought": True}, {"text": "A"}, {"text": "B"}]},
                                "finishReason": "STOP"}]}
        self.assertEqual(self.run_chat(data)[0].reply_text, "AB")

    def test_truncated_reply_is_flagged(self):
        data = ok_reply()
        data["candidates"][0]["finishReason"] = "MAX_TOKENS"
        res, _ = self.run_chat(data)
        self.assertTrue(res.success and res.truncated)

    def test_429_with_retry_info(self):
        body = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "You exceeded your current quota",
                          "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "27s"}]}}
        res, _ = self.run_chat(http_error(429, body))
        self.assertEqual((res.status, res.http_status, res.retry_after_s), ("rate_limited", 429, 27.0))
        self.assertTrue(res.fallback_recommended)
        self.assertIn("about 27 seconds", res.error_message)
        self.assertIn("usage page", res.error_message)

    def test_429_retry_in_message_and_bare(self):
        res, _ = self.run_chat(http_error(429, {"error": {"message": "Quota exceeded. Please retry in 27.966937085s."}}))
        self.assertAlmostEqual(res.retry_after_s, 27.97, places=1)
        bare, _ = self.run_chat(http_error(429, {"error": {"message": "Resource has been exhausted (e.g. check quota)."}}))
        self.assertEqual((bare.status, bare.retry_after_s), ("rate_limited", None))
        self.assertNotIn("suggests waiting", bare.error_message)

    def test_other_http_errors(self):
        cases = [
            (401, {"error": {"message": "x"}}, "invalid_key"),
            (400, {"error": {"message": "API key not valid. Please pass a valid API key.", "details": [{"reason": "API_KEY_INVALID"}]}}, "invalid_key"),
            (403, {"error": {"message": "denied"}}, "forbidden"),
            (404, {"error": {"message": "models/x is not found"}}, "model_not_found"),
            (400, {"error": {"message": "The input token count exceeds the maximum number of tokens allowed 1048576."}}, "too_long"),
            (503, {"error": {"message": "The model is overloaded."}}, "server_busy"),
            (418, {"error": {"message": "teapot"}}, "error"),
        ]
        for code, body, status in cases:
            res, _ = self.run_chat(http_error(code, body))
            self.assertEqual((res.status, res.success), (status, False), code)
            self.assertTrue(res.error_message)
        self.assertTrue(self.run_chat(http_error(404, {}))[0].fallback_recommended)

    def test_blocked_and_empty_answers(self):
        res, _ = self.run_chat({"promptFeedback": {"blockReason": "SAFETY"}})
        self.assertEqual(res.status, "blocked")
        res, _ = self.run_chat({"candidates": [{"finishReason": "SAFETY"}]})
        self.assertEqual(res.status, "blocked")
        res, _ = self.run_chat({"candidates": []})
        self.assertEqual(res.status, "empty")
        res, _ = self.run_chat({"candidates": [{"content": {"parts": [{"text": "  "}]}, "finishReason": "STOP"}]})
        self.assertEqual(res.status, "empty")

    def test_network_failures(self):
        self.assertEqual(self.run_chat(urllib.error.URLError("no route"))[0].status, "offline")
        self.assertEqual(self.run_chat(OSError("down"))[0].status, "offline")
        self.assertEqual(self.run_chat(TimeoutError())[0].status, "timeout")
        self.assertEqual(self.run_chat(urllib.error.URLError(TimeoutError("slow")))[0].status, "timeout")
        bad = self.run_chat(ValueError("junk"))[0]
        self.assertEqual(bad.status, "error")

    def test_bad_inputs_make_no_call(self):
        calls = []

        def opener(*a):
            calls.append(a)
            return Resp(ok_reply())

        for key, model, turns in [("", "m", self.TURNS), (GOOD, "", self.TURNS), (GOOD, "x/../y", self.TURNS),
                                  (GOOD, "m", []), (GOOD, "m", [("model", "hi")])]:
            self.assertFalse(ac.chat(key, model, "", turns, _open=opener).success)
        self.assertEqual(calls, [])

    def test_log_line_has_counts_but_never_key_text_or_answer(self):
        with self.assertLogs("totaltraintool", level="INFO") as cm:
            self.run_chat(ok_reply("PRIVATE-ANSWER"))
        text = " ".join(cm.output)
        self.assertIn("AI CHAT send", text)
        self.assertIn("status=ok", text)
        for secret in (GOOD, "SECRET-QUESTION", "PRIVATE-ANSWER", "RULES"):
            self.assertNotIn(secret, text)

    def test_test_chat_sends_a_tiny_request(self):
        seen = {}

        def opener(url, key, body, timeout):
            seen["body"] = json.loads(body.decode())
            return Resp(ok_reply("OK"))

        res = ac.test_chat(GOOD, "gemini-2.5-flash", _open=opener)
        self.assertTrue(res.success)
        self.assertEqual(seen["body"]["contents"][0]["parts"][0]["text"], ac.TEST_CHAT_PROMPT)

    def test_model_input_limit(self):
        self.assertEqual(ac.model_input_limit(GOOD, "gemini-2.5-flash", _open=lambda u, k, t: Resp({"inputTokenLimit": 1048576})), 1048576)
        self.assertEqual(ac.model_input_limit(GOOD, "gemini-2.5-flash", _open=lambda u, k, t: (_ for _ in ()).throw(OSError())), 0)
        self.assertEqual(ac.model_input_limit("", "m"), 0)

    def test_estimate_tokens(self):
        self.assertEqual((ac.estimate_tokens(""), ac.estimate_tokens("abcd"), ac.estimate_tokens("abcde")), (0, 1, 2))


if __name__ == "__main__":
    unittest.main()
