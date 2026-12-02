"""Chat conversation logic: history, first-message data, failed sends, size meter, transcript and saved copies."""
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ai_chat
import ai_client
import ai_digest as ad


def reply(text="An answer", truncated=False):
    return ai_client.AIResponse(reply_text=text, success=True, status="ok", truncated=truncated)


class ConversationTests(unittest.TestCase):
    def test_first_message_carries_the_data_later_ones_do_not(self):
        s = ai_chat.ChatSession()
        m1 = s.add_user("Why did loco 3 stop?", data_text="DIGEST...\nQUESTION:\nWhy did loco 3 stop?", data_rows=12,
                        data_stamp="10:00:00")
        s.add_reply(reply("Because of a steal."))
        m2 = s.add_user("And loco 4?", data_text="SHOULD NOT BE USED", data_rows=99)
        self.assertTrue(m1.with_data and m1.data_rows == 12)
        self.assertEqual(m1.sent_text, "DIGEST...\nQUESTION:\nWhy did loco 3 stop?")
        self.assertFalse(m2.with_data)
        self.assertEqual((m2.sent_text, m2.data_rows), ("And loco 4?", 0))
        self.assertEqual(s.turns(), [("user", m1.sent_text), ("model", "Because of a steal."), ("user", "And loco 4?")])
        self.assertTrue(s.has_data)
        self.assertEqual(s.data_stamp, "10:00:00")

    def test_first_message_without_data(self):
        s = ai_chat.ChatSession()
        m = s.add_user("What is a slot?")
        self.assertEqual((m.sent_text, m.with_data), ("What is a slot?", False))
        self.assertFalse(s.has_data)

    def test_failed_send_is_taken_back_and_error_is_display_only(self):
        s = ai_chat.ChatSession()
        s.add_user("Q1", data_text="DATA Q1", data_rows=5, data_stamp="t")
        text = s.fail_last("Google refused the request.")
        self.assertEqual(text, "Q1")
        self.assertFalse(s.started)                          # the retry will be the first message again
        self.assertEqual(s.turns(), [])
        self.assertEqual([m.role for m in s.messages], ["error"])
        self.assertEqual(s.data_stamp, "")
        s.add_user("Q1 again", data_text="DATA Q1 again", data_rows=5)
        self.assertTrue(s.messages[-1].with_data)            # data goes with the retried first message

    def test_error_after_an_answer_keeps_the_earlier_turns(self):
        s = ai_chat.ChatSession()
        s.add_user("Q1")
        s.add_reply(reply())
        s.add_user("Q2")
        s.fail_last("busy")
        self.assertEqual(s.turns(), [("user", "Q1"), ("model", "An answer")])

    def test_clear_starts_over(self):
        s = ai_chat.ChatSession()
        s.add_user("Q", data_text="D", data_stamp="x")
        s.clear()
        self.assertEqual((s.messages, s.started, s.data_stamp), ([], False, ""))

    def test_truncated_reply_gets_a_note(self):
        s = ai_chat.ChatSession()
        s.add_user("Q")
        self.assertIn("output limit", s.add_reply(reply(truncated=True)).note)


class SizeTests(unittest.TestCase):
    def session(self, chars):
        s = ai_chat.ChatSession(system_text="")
        s.add_user("x" * chars)
        return s

    def test_levels_with_a_known_limit(self):
        self.assertEqual(self.session(4000).size_status(10_000).level, "ok")          # 1,000 of 10,000
        st = self.session(32_000).size_status(10_000)                                 # 8,000 = 80%
        self.assertEqual((st.level, st.can_send), ("warn", True))
        self.assertIn("80%", st.text)
        st = self.session(41_000).size_status(10_000)
        self.assertEqual((st.level, st.can_send), ("over", False))

    def test_pending_text_counts(self):
        s = self.session(4000)
        self.assertEqual(s.size_status(10_000, pending="y" * 36_000).level, "over")

    def test_unknown_limit_only_warns_when_long(self):
        self.assertEqual(self.session(4000).size_status(0).level, "ok")
        st = self.session(500_000).size_status(0)
        self.assertEqual((st.level, st.can_send), ("warn", True))


class TranscriptAndFilesTests(unittest.TestCase):
    def test_transcript_has_both_sides_and_describes_the_data(self):
        s = ai_chat.ChatSession()
        s.add_user("Why?", data_text="DIGEST " + "x" * 50, data_rows=7)
        s.add_reply(reply("Because."))
        s.add_user("More?")
        s.fail_last("Google was busy.")
        t = s.transcript_text("gemini-2.5-flash", "3.1.0", datetime(2026, 12, 2, 11, 30, 0))
        for want in ("# TotalTrainTool AI chat transcript", "Model: gemini-2.5-flash", "## You", "Why?", "## AI",
                     "Because.", "## Problem", "Google was busy.", "7 event rows"):
            self.assertIn(want, t)
        self.assertNotIn("DIGEST xxxx", t)                   # the data itself is in the ai_prompts copy, not repeated

    def test_transcript_is_scrubbed(self):
        s = ai_chat.ChatSession()
        s.add_user("My PC is 192.168.7.5 and key AIza" + "B" * 30)
        t = s.transcript_text("m")
        self.assertNotIn("192.168.7.5", t)
        self.assertNotIn("AIza" + "B" * 30, t)

    def test_saved_copy_and_pruning(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "ai_prompts"
            first = ai_chat.save_sent_copy(folder, "RULES", "DATA+Q", 1, "gemini-x", True, datetime(2026, 1, 1, 10, 0, 0))
            self.assertEqual(first, "ttt_ai_prompt_20260101_100000_chat1.md")
            text = (folder / first).read_text(encoding="utf-8")
            self.assertIn("RULES", text)
            self.assertIn("DATA+Q", text)
            later = ai_chat.save_sent_copy(folder, "RULES", "follow up", 2, "gemini-x", False, datetime(2026, 1, 1, 10, 1, 0))
            self.assertNotIn("RULES", (folder / later).read_text(encoding="utf-8"))
            for i in range(ai_chat.MAX_SAVED_PROMPTS + 5):
                ai_chat.save_sent_copy(folder, "", "m", 3 + i, "m", False, datetime(2026, 2, 1, 0, i // 60, i % 60))
            self.assertEqual(len(list(folder.glob("ttt_ai_prompt_*.md"))), ai_chat.MAX_SAVED_PROMPTS)

    def test_transcript_file_name_and_pruning(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "ai_transcripts"
            for i in range(ai_chat.MAX_SAVED_TRANSCRIPTS + 3):
                name = ai_chat.save_transcript(folder, "text", datetime(2026, 3, 1, 0, 0, i))
                self.assertRegex(name, ai_chat.TRANSCRIPT_NAME)
            self.assertEqual(len(list(folder.glob("ttt_ai_chat_*.md"))), ai_chat.MAX_SAVED_TRANSCRIPTS)

    def test_unwritable_folder_raises_oserror(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / "file"
            blocker.write_text("x")
            with self.assertRaises(OSError):
                ai_chat.save_transcript(blocker / "sub", "t")


if __name__ == "__main__":
    unittest.main()
