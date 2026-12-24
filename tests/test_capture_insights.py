"""Stuck commands, refused requests, driven-together groups, outages, marked problems and the single-copy check."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import capture_insights as ci
import instance_lock


def raw(*b: int) -> str:
    return " ".join(f"{x:02X}" for x in b)


def slot_data(slot: int, addr: int, dirf: int = 0) -> str:
    return raw(0xE7, 0x0E, slot, 0x30, addr & 0x7F, 0, dirf, 7, 0, addr >> 7, 0, 0, 0, 0)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.out = []
        self.t = 0.0
        self.ins = ci.CaptureInsights(lambda sev, cat, key, msg, ref="": self.out.append((sev, cat, msg)),
                                      lambda s: f"slot {s}", lambda a: f"Loco {a}")

    def feed(self, packet: str, dt: float = 0.0) -> None:
        self.t += dt
        self.ins.on_packet(packet, self.t)
        self.ins.tick(self.t)

    def wait(self, seconds: float) -> None:
        self.t += seconds
        self.ins.tick(self.t)

    def said(self, category: str):
        return [m for _, c, m in self.out if c == category]


class StuckTests(Base):
    def test_stop_every_second_is_reported_once_then_ended(self) -> None:
        self.feed(slot_data(21, 680))
        for _ in range(30):
            self.feed(raw(0xA0, 21, 0, 0x4A), 1.0)
        self.assertEqual(len(self.said("stuck")), 1)
        self.assertIn("Loco 680 [slot 21] is being sent STOP", self.said("stuck")[0])
        self.wait(61)
        self.assertIn("30 times", self.said("stuck")[-1])

    def test_pauses_do_not_split_one_episode(self) -> None:
        for _ in range(4):
            for _ in range(40):
                self.feed(raw(0xA0, 5, 0, 0), 1.0)
            self.wait(11)
        self.assertEqual(len([m for m in self.said("stuck") if "ended" in m]), 0)

    def test_normal_throttle_refresh_and_repeated_speed_are_quiet(self) -> None:
        for _ in range(30):
            self.feed(raw(0xA0, 5, 0, 0), 50.0)
        for _ in range(30):
            self.feed(raw(0xA0, 6, 40, 0), 1.0)
        self.assertEqual(self.said("stuck"), [])


class RefusedTests(Base):
    def test_names_the_locomotive_and_counts_repeats(self) -> None:
        self.feed(slot_data(9, 3304))
        for _ in range(62):
            self.feed(raw(0xBA, 9, 9, 0x45), 1.0)
            self.feed(raw(0xB4, 0x3A, 0, 0x71))
        msgs = self.said("refused")
        self.assertEqual(len(msgs), 2)
        self.assertIn("Loco 3304 [slot 9]", msgs[0])
        self.assertIn("times since the last report", msgs[1])

    def test_accepted_reply_is_quiet(self) -> None:
        self.feed(raw(0xBA, 9, 9, 0x45))
        self.feed(raw(0xB4, 0x3A, 0x7F, 0))
        self.assertEqual(self.said("refused"), [])


class GroupTests(Base):
    def setUp(self) -> None:
        super().setUp()
        for slot, addr in ((1, 678), (2, 1827), (3, 1869)):
            self.feed(slot_data(slot, addr))

    def move(self, speed: int, slots=(1, 2, 3)) -> None:
        for s in slots:
            self.feed(raw(0xA0, s, speed, 0), 0.05)
        self.wait(1.0)

    def test_group_is_recorded_with_crawl_summary(self) -> None:
        for spd in (2, 3, 4, 5):
            self.move(spd)
        self.wait(5)
        self.assertIn("Driven together (group 1): Loco 678, Loco 1827, Loco 1869", self.said("consist")[0])
        self.ins.flush()
        self.assertIn("top speed step 5", self.said("consist")[-1])
        self.assertIn("crawl", self.said("consist")[-1])

    def test_unit_that_stops_following_is_flagged(self) -> None:
        for spd in (10, 12, 14, 16):
            self.move(spd)
        self.wait(5)
        for spd in (20, 24, 28, 30):
            self.move(spd, slots=(1, 2))
        self.wait(5)
        flagged = [m for s, c, m in self.out if c == "consist" and s == "warning"]
        self.assertEqual(len(flagged), 1)
        self.assertIn("no longer following: Loco 1869", flagged[0])

    def test_unrelated_locomotives_are_not_grouped(self) -> None:
        for spd in (10, 12, 14, 16):
            self.move(spd, slots=(1,))
        self.wait(5)
        self.assertEqual(self.said("consist"), [])

    def test_mixed_direction_is_noted(self) -> None:
        self.feed(raw(0xA1, 3, 0x20, 0))
        for spd in (10, 12, 14, 16):
            self.move(spd)
        self.wait(5)
        self.assertIn("reverse: Loco 1869", self.said("consist")[0])


class OutageTests(unittest.TestCase):
    def test_times_a_drop_but_not_a_server_that_was_never_there(self) -> None:
        out, t = [], [0.0]
        o = ci.OutageTracker(lambda sev, cat, key, msg, ref="": out.append(msg), lambda: t[0])
        self.assertFalse(o.status("Layer 2", "Waiting for JMRI (trying every 5 s)"))
        o.status("Layer 2", "Connected (JMRI TCP)")
        self.assertTrue(o.status("Layer 2", "Waiting for JMRI (trying every 5 s)"))
        self.assertFalse(o.status("Layer 2", "Waiting for JMRI (trying every 30 s)"))
        t[0] = 400.0
        o.status("Layer 2", "Connected (JMRI TCP)")
        self.assertEqual(out, ["Layer 2 connection lost", "Layer 2 connection restored after 6 min 40 s"])

    def test_user_stop_is_not_an_outage(self) -> None:
        out = []
        o = ci.OutageTracker(lambda *a, **k: out.append(a), lambda: 0.0)
        o.status("Layer 3", "Connected (x)")
        self.assertFalse(o.status("Layer 3", "Disconnected"))
        o.stop()
        self.assertEqual(out, [])

    def test_sleep_and_drop_context(self) -> None:
        s = ci.SleepDetector()
        self.assertEqual((s.tick(100.0), s.tick(100.5), s.tick(700.5)), (0.0, 0.0, 600.0))
        text = ci.drop_context("127.0.0.1", 12080, 600.0, probe=lambda h, p: False, java=lambda: False)
        self.assertIn("resumed after 10 min", text)
        self.assertIn("JMRI has closed", text)
        self.assertIn("not answering", text)
        self.assertIn("another device", ci.drop_context("192.168.7.1", 12080))


class SingleCopyTests(unittest.TestCase):
    def test_second_claim_is_refused_until_the_first_ends(self) -> None:
        with tempfile.TemporaryDirectory() as d, patch.object(instance_lock, "web_copy_running", return_value=False):
            path = Path(d) / "x.lock"
            first = instance_lock.claim(path=path, wait_s=0)
            self.assertIsNotNone(first)
            self.assertIsNone(instance_lock.claim(path=path, wait_s=0))
            first.close()
            again = instance_lock.claim(path=path, wait_s=0)
            self.assertIsNotNone(again)
            again.close()

    def test_a_copy_answering_on_the_web_port_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as d, patch.object(instance_lock, "web_copy_running", return_value=True):
            self.assertIsNone(instance_lock.claim(path=Path(d) / "x.lock", wait_s=0))


if __name__ == "__main__":
    unittest.main()
