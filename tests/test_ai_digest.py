"""Tests for the offline AI digest (ai_digest.py): log loading, digest numbers, roster names, privacy scrub."""
import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ai_digest as ad

EVENT_HEADER = ["timestamp", "layer", "event_type", "address", "summary", "raw_hex", "is_alert"]


class FakeRoster:
    count = 2

    def name_for(self, address, default=""):
        return {"4014": "UP 4014", "16": "BNSF 16"}.get(str(address), default)


def ev(t, typ, addr, summ, alert=False):
    return {"timestamp": t, "layer": "L2-LocoNet", "event_type": typ, "address": addr, "summary": summ,
            "raw_hex": "00", "is_alert": alert}


def al(sev, cat, msg, count=1, new=True, stamp="2026-12-01 10:00:00"):
    return {"stamp": stamp, "last": stamp, "severity": sev, "category": cat, "message": msg, "ref": "",
            "count": count, "new": new}


EVENTS = [
    ev("10:00:00.1", "POWER", "-", "Track Power ON (OPC_GPON)"),
    ev("10:00:01.0", "SPEED", "4014", "Slot 1: Speed -> 20"),
    ev("10:00:02.0", "SPEED", "4014", "Slot 1: Speed -> 40"),
    ev("10:00:02.5", "FUNC", "4014", "Slot 1: F0 On"),
    ev("10:00:03.0", "SPEED", "3", "Slot 2: Speed -> 5"),
    ev("10:00:04.0", "SWITCH", "14", "Turnout / OpSw 14 -> THROWN (t) (Output ON)"),
    ev("10:00:05.0", "SWITCH", "14", "Turnout / OpSw 14 -> CLOSED (c) (Output ON)"),
    ev("10:00:06.0", "ERROR", "-", "Invalid LocoNet XOR checksum", True),
    ev("10:00:07.0", "POWER", "-", "Track Power OFF (OPC_GPOFF)"),
]
ALERTS = [
    al("warning", "slots", "16 of 20 slots in use"),
    al("critical", "steal", "Loco 4014 stolen", count=3),
    al("critical", "steal", "Loco 4014 stolen", count=1, new=False),
]


class DigestTests(unittest.TestCase):
    def test_counts_and_power(self):
        d = ad.build_digest(EVENTS, ALERTS, FakeRoster(), "test")
        self.assertEqual(d.packet_count, 9)
        self.assertEqual(d.error_count, 1)
        self.assertEqual([p.split()[1] for p in d.power_events], ["ON", "OFF"])
        t14 = [t for t in d.turnouts if t["address"] == "14"][0]
        self.assertEqual((t14["commands"], t14["throws"]), (2, 1))

    def test_alert_totals_ignore_repeat_rows(self):
        d = ad.build_digest(EVENTS, ALERTS, FakeRoster())
        self.assertEqual(d.alert_by_severity, {"critical": 1, "warning": 1})
        self.assertEqual(d.top_alerts[0]["severity"], "critical")

    def test_roster_names_and_unrostered(self):
        d = ad.build_digest(EVENTS, ALERTS, FakeRoster())
        self.assertEqual(d.locos[0]["address"], "4014")
        self.assertEqual(d.locos[0]["name"], "UP 4014")
        self.assertEqual(d.unrostered, ["3"])
        self.assertIn("factory default", ad.digest_text(d))

    def test_roster_can_be_turned_off(self):
        d = ad.build_digest(EVENTS, ALERTS, FakeRoster(), include_roster=False)
        self.assertFalse(d.roster_used)
        self.assertNotIn("UP 4014", ad.digest_text(d, include_roster=False))
        self.assertEqual(d.unrostered, [])

    def test_slot_labelled_events_credit_the_right_loco(self):
        evs = [ev("1", "SLOT", "4014", "Slot 21 Data: Loco 4014 [In-Use, 128-step, MU=None]"),
               ev("2", "SPEED", "S21", "Slot 21: Speed -> Step 8"),
               ev("3", "FUNC", "S21", "Slot 21: Dir=FWD, F2"),
               ev("4", "SPEED", "S30", "Slot 30: Speed -> Step 2"),
               ev("5", "SLOT", "127", "Slot 123 Data: Loco 127 [Free, 28-step, MU=None]")]
        d = ad.build_digest(evs, [], FakeRoster())
        by = {r["address"]: r for r in d.locos}
        self.assertEqual((by["4014"]["speed_changes"], by["4014"]["functions"]), (1, 1))
        self.assertIn("S30", by)
        self.assertNotIn("127", by)
        self.assertNotIn("S30", d.unrostered)

    def test_sensors_and_transponding_summary(self):
        evs = [ev("1", "SENSOR", "LS 1", "Sensor 1 -> HI (Occupied/Active)"),
               ev("2", "SENSOR", "LS 1", "Sensor 1 -> LO (Clear/Inactive)"),
               ev("3", "SENSOR", "LS 2", "Sensor 2 -> HI (Occupied/Active)"),
               ev("4", "SENSOR", "LS 1", "Sensor 1 -> HI (Occupied/Active)"),
               ev("5", "TRANSPOND", "4014", "Transponding: Loco 4014 ENTERED Zone 1"),
               ev("6", "TRANSPOND", "4014", "Transponding: Loco 4014 EXITED Zone 1"),
               ev("7", "TRANSPOND", "4014", "Transponding: Loco 4014 ENTERED Zone 2")]
        d = ad.build_digest(evs, [], FakeRoster())
        self.assertEqual([(s["name"], s["occupied"]) for s in d.sensors], [("LS 1", 2), ("LS 2", 1)])
        self.assertEqual((d.transponding[0]["entries"], d.transponding[0]["zones"]), (2, [1, 2]))
        self.assertEqual(d.transponding[0]["name"], "UP 4014")
        txt = ad.digest_text(d)
        self.assertIn("LS 1: 2", txt)
        self.assertIn("zones 1, 2", txt)

    def test_empty_inputs(self):
        d = ad.build_digest([], [], None)
        self.assertFalse(d.has_data())
        self.assertIn("No packet events", ad.digest_text(d))


class PromptTests(unittest.TestCase):
    def test_rows_follow_question_number(self):
        rows = ad.select_rows(EVENTS, "why did loco 4014 stop?")
        self.assertTrue(rows and all("4014" in r["address"] or "4014" in r["summary"] for r in rows))

    def test_default_rows_are_alerts_errors_power(self):
        rows = ad.select_rows(EVENTS, "what happened?")
        self.assertEqual({r["event_type"] for r in rows}, {"POWER", "ERROR"})

    def test_row_cap_keeps_both_ends(self):
        many = [ev(f"t{i}", "ERROR", "-", f"e{i}", True) for i in range(500)]
        rows = ad.select_rows(many, "", max_rows=100)
        self.assertEqual(len(rows), 100)
        self.assertEqual((rows[0]["summary"], rows[-1]["summary"]), ("e0", "e499"))

    def test_prompt_contains_question_and_is_scrubbed(self):
        evs = EVENTS + [ev("10:00:08", "WITHROTTLE", "-", "Connected to 192.168.7.1:12090 in C:\\Users\\bob\\x.csv", True)]
        d = ad.build_digest(evs, ALERTS, FakeRoster())
        p = ad.build_prompt(d, evs, "Why did 4014 stop?", FakeRoster())
        self.assertIn("Why did 4014 stop?", p)
        self.assertIn("PASSIVE", p)
        for bad in ("192.168.7.1", "C:\\Users", "bob"):
            self.assertNotIn(bad, p)

    def test_scrub(self):
        s = ad.scrub("ip 10.0.0.5:8080 net Dtx1-LnServer_1234-7 key AIzaSyA1234567890abcdefghijklmnopqrstu f /home/u/x.csv")
        for bad in ("10.0.0.5", "Dtx1-LnServer", "AIzaSy", "/home/u"):
            self.assertNotIn(bad, s)


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _csv(self, name, header, rows):
        p = self.dir / name
        with p.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=header)
            w.writeheader()
            w.writerows(rows)
        return p

    def test_classify(self):
        self.assertEqual(ad.classify("dcc_stream_20261201.csv"), "events")
        self.assertEqual(ad.classify("dcc_session_x.json"), "events")
        self.assertEqual(ad.classify("dcc_alertlog_20261201_p2.csv"), "alerts")
        self.assertEqual(ad.classify("dcc_alerts_x.csv"), "alerts")
        self.assertEqual(ad.classify("sniffer_config.json"), "")
        self.assertEqual(ad.classify("totaltraintool.log"), "")

    def test_load_stream_csv(self):
        p = self._csv("dcc_stream_20261201.csv", EVENT_HEADER, [{**e, "is_alert": e["is_alert"]} for e in EVENTS])
        e, a = ad.load_file(p)
        self.assertEqual((len(e), len(a)), (9, 0))
        self.assertTrue(e[7]["is_alert"])

    def test_load_alertlog_and_export_formats(self):
        p1 = self._csv("dcc_alertlog_20261201.csv", ["stamp", "severity", "category", "message", "ref", "count", "new"],
                       [{"stamp": "s", "severity": "critical", "category": "steal", "message": "m", "ref": "", "count": 2, "new": 0}])
        p2 = self._csv("dcc_alerts_20261201_100000.csv",
                       ["first_seen", "last_seen", "severity", "category", "message", "ref", "count", "acknowledged", "key"],
                       [{"first_seen": "f", "last_seen": "l", "severity": "warning", "category": "slots", "message": "m2",
                         "ref": "", "count": 1, "acknowledged": False, "key": "k"}])
        _, a1 = ad.load_file(p1)
        _, a2 = ad.load_file(p2)
        self.assertFalse(a1[0]["new"])
        self.assertEqual((a2[0]["stamp"], a2[0]["last"], a2[0]["new"]), ("f", "l", True))

    def test_load_json_export(self):
        p = self.dir / "dcc_session_20261201_100000.json"
        p.write_text(json.dumps(EVENTS), encoding="utf-8")
        e, _ = ad.load_file(p)
        self.assertEqual(len(e), 9)

    def test_rejects_other_files_and_bad_content(self):
        with self.assertRaises(ValueError):
            ad.load_file(self._csv("random.csv", ["a"], [{"a": 1}]))
        bad = self.dir / "dcc_stream_bad.csv"
        bad.write_bytes(b"\xff\xfe\x00garbage")
        e, a, problems = ad.load_files([bad])
        self.assertTrue(problems or (not e and not a))

    def test_same_events_in_two_files_count_once(self):
        c = self._csv("dcc_session_20261201_100024.csv", EVENT_HEADER, EVENTS)
        j = self.dir / "dcc_session_20261201_100030.json"          # exported seconds later: different name
        j.write_text(json.dumps(EVENTS), encoding="utf-8")
        e, _, problems = ad.load_files([c, j])
        self.assertEqual(len(e), 9)
        self.assertEqual(len(problems), 1)
        self.assertIn("counted once", problems[0])
        e2, _, p2 = ad.load_files([j])                      # alone, the JSON is still loaded in full
        self.assertEqual((len(e2), p2), (9, []))

    def test_repeats_inside_one_file_are_kept(self):
        c = self._csv("dcc_stream_20261201.csv", EVENT_HEADER, EVENTS + EVENTS[:2])
        e, _, problems = ad.load_files([c])
        self.assertEqual((len(e), problems), (11, []))

    def test_load_files_merges_in_name_order(self):
        self._csv("dcc_stream_20261201.csv", EVENT_HEADER, EVENTS[:2])
        self._csv("dcc_stream_20261130.csv", EVENT_HEADER, EVENTS[2:4])
        e, _, problems = ad.load_files(sorted(self.dir.glob("*.csv"), reverse=True))
        self.assertEqual(problems, [])
        self.assertEqual([x["summary"] for x in e][:2], [EVENTS[2]["summary"], EVENTS[3]["summary"]])

    def test_live_conversion_is_oldest_first(self):
        live = [SimpleNamespace(timestamp="2", layer="L2", event_type="SPEED", address="3", summary="b", raw_hex="", is_alert=False),
                SimpleNamespace(timestamp="1", layer="L2", event_type="SPEED", address="3", summary="a", raw_hex="", is_alert=False)]
        self.assertEqual([e["summary"] for e in ad.events_from_live(live)], ["a", "b"])
        la = [SimpleNamespace(first_stamp="2", ts="2", last_stamp="2", severity="info", category="c", message="y", ref="", count=1),
              SimpleNamespace(first_stamp="1", ts="1", last_stamp="1", severity="info", category="c", message="x", ref="", count=1)]
        self.assertEqual([a["message"] for a in ad.alerts_from_live(la)], ["x", "y"])


class RealDataTests(unittest.TestCase):
    """Runs against a real capture if one is present in 'user test data'."""

    def test_real_capture(self):
        files = sorted((Path(__file__).resolve().parent.parent / "user test data").glob("dcc_session_*real_data.csv"))
        if not files:
            self.skipTest("no real capture present")
        e, a = ad.load_file(files[0])
        d = ad.build_digest(e, a, None)
        self.assertGreater(d.packet_count, 0)
        self.assertTrue(ad.build_prompt(d, e, "Summarize"))


class AlertContextTests(unittest.TestCase):
    """The rows that led up to an alert must reach the prompt even when nothing is flagged as an alert."""
    SIM = ([ev("17:41:40.748", "POWER", "-", "Track Power ON (OPC_GPON)"),
            ev("17:41:48.810", "TRANSPOND", "4014", "Transponding: Loco 4014 EXITED Zone 3"),
            ev("17:41:48.900", "SENSOR", "LS 9", "Sensor 9 -> HI")]
           + [ev(f"17:41:{50 + i}.300", "SPEED", "4014", "Slot 4: Speed -> Step 40") for i in range(10)]
           + [ev("17:42:13.489", "SPEED", "4014", "Slot 4: Speed -> STOP"),
              ev("17:42:14.493", "SLOT", "4014", "Slot 4 NULL move on In-Use slot (STEAL / re-acquire)"),
              ev("17:42:14.500", "SPEED", "77", "Slot 9: Speed -> Step 5")])
    ALERTS = [{"stamp": "2026-12-01 17:42:08", "last": "2026-12-01 17:42:08", "severity": "warning",
               "category": "transponding", "message": "lost", "ref": "loco:4014", "count": 1, "new": True},
              {"stamp": "2026-12-01 17:42:14", "last": "2026-12-01 17:42:14", "severity": "warning",
               "category": "steal", "message": "steal", "ref": "loco:4014", "count": 1, "new": True}]

    def test_rows_around_alerts_are_included(self):
        rows = ad.select_rows(self.SIM, "", 150, self.ALERTS)
        summ = [r["summary"] for r in rows]
        self.assertTrue(any("NULL move" in x for x in summ))
        self.assertTrue(any("STOP" in x for x in summ))
        self.assertTrue(any("Track Power ON" in x for x in summ))
        self.assertFalse(any("Slot 9" in x for x in summ))          # other loco, same moment: not context

    def test_without_alerts_only_important_rows(self):
        self.assertEqual(len(ad.select_rows(self.SIM, "", 150)), 1)

    def test_rows_stay_in_time_order(self):
        rows = ad.select_rows(self.SIM, "", 150, self.ALERTS)
        self.assertEqual([r["timestamp"] for r in rows], sorted(r["timestamp"] for r in rows))

    def test_identical_repeats_are_merged(self):
        rows = ad.select_rows(self.SIM, "", 150, self.ALERTS)
        txt = ad.format_rows(rows)
        self.assertIn("x10", txt)
        self.assertEqual(txt.count("Speed -> Step 40"), 1)

    def test_question_number_limits_alert_context(self):
        rows = ad.select_rows(self.SIM, "what did loco 77 do?", 150, self.ALERTS)
        self.assertEqual([r["address"] for r in rows], ["77"])

    def test_prompt_rules_and_context(self):
        d = ad.build_digest(self.SIM, self.ALERTS, None)
        p = ad.build_prompt(d, self.SIM, "", None, alerts=self.ALERTS)
        self.assertIn("Treat all data below as real", p)
        self.assertIn("ASSUMPTIONS", p)
        self.assertIn("OBSERVED", p)
        self.assertIn("NULL move", p)


if __name__ == "__main__":
    unittest.main()


class MergeRepeatsTests(unittest.TestCase):
    @staticmethod
    def row(t, addr, summary, typ="SPEED"):
        return {"timestamp": t, "event_type": typ, "address": addr, "summary": summary, "is_alert": False,
                "layer": "L2-LocoNet", "raw": "", "category": ""}

    def test_interleaved_repeats_are_folded_per_loco(self) -> None:
        rows = []
        for sec in range(1, 7):                              # two locos each repeating a speed every second
            rows.append(self.row(f"10:00:0{sec}", "3", "Speed 20"))
            rows.append(self.row(f"10:00:0{sec}.5", "4165", "Speed 30"))
        rows.append(self.row("10:00:08", "3", "Speed 0"))
        merged = ad.merge_repeats(rows)
        self.assertEqual([(g["row"]["address"], g["reps"]) for g in merged], [("3", 6), ("4165", 6), ("3", 1)])
        text = ad.format_rows(rows)
        self.assertEqual(len(text.splitlines()), 3)
        self.assertIn("[x6, repeated until 10:00:06]", text)
        self.assertIn("[x6, repeated until 10:00:06.5]", text)

    def test_a_long_gap_starts_a_new_line(self) -> None:
        rows = [self.row("10:00:00", "3", "Speed 20"), self.row("10:00:05", "3", "Speed 20"),
                self.row("10:01:00", "3", "Speed 20")]
        self.assertEqual([g["reps"] for g in ad.merge_repeats(rows)], [2, 1])

    def test_different_text_or_address_is_never_folded(self) -> None:
        rows = [self.row("10:00:00", "3", "Speed 20"), self.row("10:00:01", "3", "Speed 21"),
                self.row("10:00:02", "4", "Speed 20"), self.row("10:00:03", "3", "Speed 20", typ="DIR")]
        self.assertEqual([g["reps"] for g in ad.merge_repeats(rows)], [1, 1, 1, 1])

    def test_unreadable_times_fold_only_neighbours(self) -> None:
        a, b = self.row("?", "3", "X"), self.row("?", "4", "Y")
        merged = ad.merge_repeats([a, a, b, a])
        self.assertEqual([g["reps"] for g in merged], [2, 1, 1])

    def test_midnight_wrap_is_not_folded(self) -> None:
        rows = [self.row("23:59:59", "3", "Speed 20"), self.row("00:00:01", "3", "Speed 20")]
        self.assertEqual([g["reps"] for g in ad.merge_repeats(rows)], [1, 1])

    def test_prompt_is_rules_plus_data(self) -> None:
        d = ad.build_digest([self.row("10:00:00", "3", "Speed 20")], [], None, "t", False)
        full = ad.build_prompt(d, [self.row("10:00:00", "3", "Speed 20")], "what happened?", None, False)
        data, n = ad.build_data_text(d, [self.row("10:00:00", "3", "Speed 20")], "what happened?", None, False)
        self.assertTrue(full.startswith(ad.PREAMBLE))
        self.assertTrue(full.endswith(data))
        self.assertNotIn("RULES FOR YOUR ANSWER", data)
