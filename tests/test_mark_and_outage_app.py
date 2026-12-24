"""The app-level wiring: a marked problem reaches both CSV files, and a dropped link is timed."""
import asyncio
import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import app as app_module
except ImportError:                                  # NiceGUI not installed: the pure-logic tests still run
    raise unittest.SkipTest("NiceGUI is not installed")


class AppWiringTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        st = self.st = app_module.app_state
        self.saved = (st.cfg.log_dir, st.cfg.log_level, st.cfg.l2_mode)
        st.cfg.log_dir, st.cfg.log_level, st.cfg.l2_mode = self.tmp.name, "off", "loconet_over_tcp"
        st.stream_logger.set_enabled(True)

    async def asyncTearDown(self) -> None:
        st = self.st
        st.stream_logger.set_enabled(False)
        st.cfg.log_dir, st.cfg.log_level, st.cfg.l2_mode = self.saved
        self.tmp.cleanup()

    def rows(self, pattern: str):
        path = next(Path(self.tmp.name).glob(pattern))
        with path.open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    async def test_mark_is_written_even_with_message_logging_off(self) -> None:
        self.st.mark_problem("Stalled", "  yard  lead ")
        self.assertIn("PROBLEM MARKED: Stalled - yard lead", self.rows("dcc_stream_*.csv")[-1]["summary"])
        self.assertEqual(self.rows("dcc_alertlog_*.csv")[-1]["category"], "mark")

    async def test_dropped_link_is_timed_with_context(self) -> None:
        st = self.st
        st._set_l2_status("Connected (JMRI TCP 127.0.0.1:1234)")
        st._set_l2_status("Waiting for JMRI LocoNetOverTcp (trying every 5 s)")
        await asyncio.gather(*st._context_tasks)
        st._set_l2_status("Connected (JMRI TCP 127.0.0.1:1234)")
        st.stream_logger.flush()
        messages = [r["message"] for r in self.rows("dcc_alertlog_*.csv") if r["category"] == "outage"]
        self.assertEqual(messages[0], "Layer 2 connection lost")
        self.assertIn("Layer 2 drop: ", messages[1])
        self.assertIn("connection restored after", messages[2])


if __name__ == "__main__":
    unittest.main()
