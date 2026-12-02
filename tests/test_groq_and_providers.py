"""Tests for groq_client.py, ai_providers.py (slots, backup fall back, saved-settings migration) and the extra error detail
that ai_client now keeps for troubleshooting. All network traffic is faked."""
import io
import json
import logging
import sys
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ai_chat
import ai_client as ac
import ai_providers as prov
import groq_client as gc

GKEY = "gsk_" + "B" * 40
GOOGLE = "AIza" + "A" * 35


class Resp:
    def __init__(self, data, headers=None):
        self._b = json.dumps(data).encode()
        self.headers = headers or {}

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, body, headers=None):
    return urllib.error.HTTPError("https://x", code, "err", headers or {}, io.BytesIO(json.dumps(body).encode()))


def groq_ok(text="Hello", **extra):
    d = {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 50, "completion_tokens": 4}, "x_groq": {"id": "req_abc"}}
    d.update(extra)
    return d


class GroqModelTests(unittest.TestCase):
    DATA = {"data": [
        {"id": "llama-3.3-70b-versatile", "context_window": 131072, "active": True},
        {"id": "whisper-large-v3", "context_window": 448, "active": True},
        {"id": "meta-llama/llama-guard-4-12b", "context_window": 131072, "active": True},
        {"id": "old-model", "context_window": 8192, "active": False},
        {"id": "qwen/qwen3-32b", "context_window": 131072},
    ]}

    def test_keeps_only_active_chat_models_sorted(self):
        ids = [m["id"] for m in gc.parse_models(self.DATA)]
        self.assertEqual(ids, ["llama-3.3-70b-versatile", "qwen/qwen3-32b"])

    def test_key_test_valid_and_request_shape(self):
        seen = {}

        def opener(url, key, timeout):
            seen.update(url=url, key=key)
            return Resp(self.DATA)

        res = gc.test_key(GKEY, _open=opener)
        self.assertTrue(res.ok)
        self.assertEqual(len(res.models), 2)
        self.assertEqual(res.models[0]["input_tokens"], 131072)
        self.assertTrue(seen["url"].endswith("/models"))
        self.assertNotIn(GKEY, seen["url"])

    def test_key_test_errors_in_plain_words(self):
        def run(code, body=None):
            def opener(url, key, timeout):
                raise http_error(code, body or {"error": {"message": "nope", "type": "x"}})
            return gc.test_key(GKEY, _open=opener)

        self.assertEqual(run(401).status, "invalid")
        self.assertEqual(run(403).status, "forbidden")
        self.assertEqual(run(429).status, "rate_limited")
        r = run(500)
        self.assertEqual(r.status, "error")
        self.assertIn("nope", r.message)

        def offline(url, key, timeout):
            raise urllib.error.URLError("no route")
        self.assertEqual(gc.test_key(GKEY, _open=offline).status, "offline")
        self.assertEqual(gc.test_key("", _open=offline).status, "empty")

    def test_input_limit(self):
        self.assertEqual(gc.model_input_limit(GKEY, "qwen/qwen3-32b", _open=lambda u, k, t: Resp(self.DATA)), 131072)
        self.assertEqual(gc.model_input_limit(GKEY, "missing", _open=lambda u, k, t: Resp(self.DATA)), 0)
        self.assertEqual(gc.model_input_limit("", "qwen/qwen3-32b"), 0)


class GroqChatTests(unittest.TestCase):
    TURNS = [("user", "first"), ("model", "answer"), ("user", "SECRET-QUESTION")]

    def run_chat(self, outcome, **kw):
        seen = {}

        def opener(url, key, body, timeout):
            seen.update(url=url, key=key, body=json.loads(body.decode()))
            if isinstance(outcome, Exception):
                raise outcome
            return outcome if isinstance(outcome, Resp) else Resp(outcome)

        return gc.chat(GKEY, "llama-3.3-70b-versatile", kw.pop("system", "RULES"), self.TURNS, _open=opener, **kw), seen

    def test_success_request_shape_and_roles(self):
        res, seen = self.run_chat(groq_ok("Fine"))
        self.assertTrue(res.success)
        self.assertEqual((res.reply_text, res.prompt_tokens, res.reply_tokens, res.provider), ("Fine", 50, 4, "groq"))
        self.assertTrue(seen["url"].endswith("/chat/completions"))
        self.assertNotIn(GKEY, seen["url"])
        msgs = seen["body"]["messages"]
        self.assertEqual([m["role"] for m in msgs], ["system", "user", "assistant", "user"])
        self.assertEqual(msgs[0]["content"], "RULES")
        self.assertEqual(seen["body"]["model"], "llama-3.3-70b-versatile")

    def test_think_blocks_removed_and_length_marks_truncated(self):
        d = groq_ok("<think>hmm</think>Answer")
        d["choices"][0]["finish_reason"] = "length"
        res, _ = self.run_chat(d)
        self.assertEqual(res.reply_text, "Answer")
        self.assertTrue(res.truncated)

    def test_empty_answer_is_a_failure_that_allows_fall_back(self):
        res, _ = self.run_chat(groq_ok(""))
        self.assertEqual(res.status, "empty")
        self.assertTrue(prov.should_fall_back(res))

    def test_rate_limit_error_has_wait_and_detail(self):
        hdr = {"retry-after": "12", "x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "6s"}
        res, _ = self.run_chat(http_error(429, {"error": {"message": "Rate limit reached for model", "type": "tokens"}}, hdr))
        self.assertEqual((res.status, res.http_status, res.retry_after_s), ("rate_limited", 429, 12.0))
        self.assertIn("about 12 seconds", res.error_message)
        self.assertIn("Rate limit reached", res.detail)
        self.assertIn("tok_left=0", res.rate_info)
        self.assertTrue(prov.should_fall_back(res))

    def test_other_http_errors(self):
        def code(c, body=None):
            return self.run_chat(http_error(c, body or {"error": {"message": "m", "type": "t"}}))[0]
        self.assertEqual(code(401).status, "invalid_key")
        self.assertEqual(code(403).status, "forbidden")
        self.assertEqual(code(404).status, "model_not_found")
        self.assertEqual(code(413).status, "too_long")
        self.assertEqual(code(503).status, "server_busy")
        self.assertIn("HTTP 418", code(418).error_message)
        self.assertFalse(prov.should_fall_back(code(401)))
        self.assertFalse(prov.should_fall_back(code(413)))

    def test_network_failures(self):
        self.assertEqual(self.run_chat(urllib.error.URLError("dns"))[0].status, "offline")
        self.assertEqual(self.run_chat(TimeoutError())[0].status, "timeout")
        self.assertEqual(self.run_chat(ValueError("bad"))[0].status, "error")

    def test_key_never_in_messages_or_log(self):
        with self.assertLogs("totaltraintool", level="INFO") as cap:
            res, _ = self.run_chat(http_error(503, {"error": {"message": f"oops {GKEY} here"}}))
        blob = res.error_message + res.detail + "\n".join(cap.output)
        self.assertNotIn(GKEY, blob)
        self.assertNotIn("SECRET-QUESTION", blob)

    def test_log_line_has_provider_model_status_detail(self):
        with self.assertLogs("totaltraintool", level="INFO") as cap:
            self.run_chat(http_error(503, {"error": {"message": "overloaded", "type": "server_error"}}))
        line = cap.output[-1]
        for want in ("AI CHAT send", "provider=groq", "model=llama-3.3-70b-versatile", "status=server_busy", "http=503",
                     'detail="server_error: overloaded"'):
            self.assertIn(want, line)

    def test_request_id_and_rate_headers_logged_on_success(self):
        with self.assertLogs("totaltraintool", level="INFO") as cap:
            self.run_chat(Resp(groq_ok(), {"x-ratelimit-remaining-requests": "990", "x-ratelimit-remaining-tokens": "7000"}))
        self.assertIn("request_id=req_abc", cap.output[-1])
        self.assertIn("req_left=990", cap.output[-1])


class GoogleDetailTests(unittest.TestCase):
    def test_503_message_and_log_carry_googles_words(self):
        def opener(url, key, body, timeout):
            raise http_error(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "The model is overloaded."}})
        with self.assertLogs("totaltraintool", level="INFO") as cap:
            res = ac.chat(GOOGLE, "gemini-x", "", [("user", "hi")], _open=opener)
        self.assertEqual(res.status, "server_busy")
        self.assertEqual(res.detail, "UNAVAILABLE: The model is overloaded.")
        self.assertIn("Google said: UNAVAILABLE", res.error_message)
        self.assertIn('detail="UNAVAILABLE: The model is overloaded."', cap.output[-1])
        self.assertIn("provider=gemini", cap.output[-1])

    def test_key_test_failure_logs_detail(self):
        def opener(url, key, timeout):
            raise http_error(403, {"error": {"status": "PERMISSION_DENIED", "message": "API has not been used"}})
        with self.assertLogs("totaltraintool", level="INFO") as cap:
            res = ac.test_key(GOOGLE, _open=opener)
        self.assertEqual(res.status, "forbidden")
        self.assertIn("PERMISSION_DENIED", cap.output[-1])

    def test_safe_detail_masks_secrets_and_trims(self):
        self.assertNotIn(GOOGLE, ac.safe_detail(f"bad key {GOOGLE} sent"))
        self.assertNotIn(GKEY, ac.safe_detail(f"bad key {GKEY} sent"))
        self.assertLessEqual(len(ac.safe_detail("x" * 1000)), 220)
        self.assertNotIn("\n", ac.safe_detail("a\nb"))


def cfg(**kw):
    base = dict(gemini_api_key="", groq_api_key="", gemini_model="", ai_primary_provider="", ai_primary_model="",
                ai_backup_provider="", ai_backup_model="")
    base.update(kw)
    return SimpleNamespace(**base)


def reply(ok, status="ok", text="", **kw):
    return ac.AIResponse(reply_text=text, success=ok, status=status, error_message="" if ok else f"{status} msg", **kw)


class SlotTests(unittest.TestCase):
    def test_new_settings(self):
        c = cfg(ai_primary_provider="groq", ai_primary_model="m1", ai_backup_provider="gemini", ai_backup_model="g1")
        self.assertEqual(prov.primary(c), prov.Slot("groq", "m1"))
        self.assertEqual(prov.backup(c), prov.Slot("gemini", "g1"))

    def test_old_gemini_model_is_the_primary(self):
        c = cfg(gemini_api_key=GOOGLE, gemini_model="gemini-old")
        self.assertEqual(prov.primary(c), prov.Slot("gemini", "gemini-old"))
        self.assertIsNone(prov.backup(c))

    def test_nothing_set(self):
        c = cfg()
        self.assertIsNone(prov.primary(c))
        self.assertIsNone(prov.backup(c))

    def test_backup_same_as_primary_is_ignored(self):
        c = cfg(ai_primary_provider="groq", ai_primary_model="m", ai_backup_provider="groq", ai_backup_model="m")
        self.assertIsNone(prov.backup(c))

    def test_ready_needs_key_and_providers_with_key(self):
        c = cfg(groq_api_key=GKEY)
        self.assertTrue(prov.ready(c, prov.Slot("groq", "m")))
        self.assertFalse(prov.ready(c, prov.Slot("gemini", "m")))
        self.assertFalse(prov.ready(c, None))
        self.assertEqual(prov.providers_with_key(c), ["groq"])

    def test_config_has_the_new_fields_and_redacts_the_groq_key(self):
        import config
        import log_submitter
        c = config.AppConfig()
        self.assertEqual((c.groq_api_key, c.ai_primary_provider, c.ai_backup_model), ("", "", ""))
        out = log_submitter.sanitize_config_dict({"groq_api_key": GKEY, "ai_primary_model": "m"})
        self.assertEqual(out["groq_api_key"], "***REDACTED***")
        self.assertEqual(out["ai_primary_model"], "m")

    def test_usage_links_and_rate_text(self):
        self.assertIn("ai.dev", prov.usage_url("gemini"))
        self.assertIn("groq.com", prov.usage_url("groq"))
        t = prov.rate_text("req_left=990 tok_left=7000 req_reset=3m tok_reset=2s")
        self.assertIn("990 requests left today", t)
        self.assertIn("7000 tokens left this minute", t)
        self.assertEqual(prov.rate_text(""), "")


class FallBackTests(unittest.TestCase):
    P, B = prov.Slot("gemini", "g-primary"), prov.Slot("groq", "q-backup")

    def make(self, results, **kw):
        calls = []

        def fake(slot, key, system, turns, label):
            calls.append((slot.short(), key, label))
            return results[len(calls) - 1]

        c = cfg(gemini_api_key=GOOGLE, groq_api_key=GKEY, ai_primary_provider="gemini", ai_primary_model="g-primary",
                ai_backup_provider="groq", ai_backup_model="q-backup", **kw)
        return c, calls, fake

    def test_primary_ok_never_touches_the_backup(self):
        c, calls, fake = self.make([reply(True, text="A")])
        res = prov.send(c, self.P, "S", [("user", "q")], _chat=fake)
        self.assertTrue(res.success)
        self.assertFalse(res.via_backup)
        self.assertEqual(len(calls), 1)

    def test_temporary_failure_falls_back_once_across_providers(self):
        c, calls, fake = self.make([reply(False, "server_busy", http_status=503),
                                    reply(True, text="From backup", provider="groq", model_used="q-backup")])
        with self.assertLogs("totaltraintool", level="INFO") as cap:
            res = prov.send(c, self.P, "S", [("user", "q")], _chat=fake)
        self.assertTrue(res.success)
        self.assertTrue(res.via_backup)
        self.assertEqual([x[0] for x in calls], ["gemini/g-primary", "groq/q-backup"])
        self.assertEqual(calls[1][1], GKEY)                         # the backup provider's own key is used
        self.assertEqual(calls[1][2], "send-backup")
        self.assertEqual(res.attempts, "gemini/g-primary: server_busy -> groq/q-backup: ok")
        self.assertTrue(any("fall back" in line and "status=server_busy" in line for line in cap.output))

    def test_bad_key_or_too_long_does_not_fall_back(self):
        for status in ("invalid_key", "too_long", "blocked", "forbidden", "offline"):
            c, calls, fake = self.make([reply(False, status)])
            res = prov.send(c, self.P, "S", [("user", "q")], _chat=fake)
            self.assertFalse(res.success)
            self.assertEqual(len(calls), 1, status)

    def test_both_fail_message_names_both(self):
        c, calls, fake = self.make([reply(False, "rate_limited"), reply(False, "server_busy")])
        res = prov.send(c, self.P, "S", [("user", "q")], _chat=fake)
        self.assertFalse(res.success)
        self.assertTrue(res.via_backup)
        self.assertIn("Google Gemini / g-primary failed", res.error_message)
        self.assertIn("backup Groq / q-backup also failed", res.error_message)
        self.assertEqual(len(calls), 2)

    def test_no_backup_or_no_backup_key_means_one_attempt(self):
        c, calls, fake = self.make([reply(False, "server_busy")])
        c.ai_backup_provider = c.ai_backup_model = ""
        prov.send(c, self.P, "S", [("user", "q")], _chat=fake)
        self.assertEqual(len(calls), 1)
        c, calls, fake = self.make([reply(False, "server_busy")])
        c.groq_api_key = ""
        prov.send(c, self.P, "S", [("user", "q")], _chat=fake)
        self.assertEqual(len(calls), 1)

    def test_choosing_the_backup_model_itself_has_no_second_try(self):
        c, calls, fake = self.make([reply(False, "server_busy")])
        prov.send(c, self.B, "S", [("user", "q")], _chat=fake)
        self.assertEqual(len(calls), 1)

    def test_chat_session_records_who_answered(self):
        s = ai_chat.ChatSession()
        s.add_user("q")
        s.add_reply(reply(True, text="A", provider="groq", model_used="q-backup", via_backup=True,
                          attempts="gemini/g-primary: server_busy -> groq/q-backup: ok"))
        m = s.messages[-1]
        self.assertEqual(m.source, "groq/q-backup")
        self.assertIn("the backup answered", m.note)
        self.assertIn("## AI (groq/q-backup)", s.transcript_text("groq/q-backup"))


if __name__ == "__main__":
    unittest.main()
