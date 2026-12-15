"""Tests for the Word report (ai_report.py, docx_writer.py): valid file, content, privacy scrub."""
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.dom import minidom

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ai_digest as ad
import ai_report as rep
from docx_writer import Doc
from test_ai_digest import FakeRoster, ev

EVENTS = ([ev("17:41:40.748", "POWER", "-", "Track Power ON (OPC_GPON)"),
           ev("17:41:48.810", "TRANSPOND", "4014", "Transponding: Loco 4014 EXITED Zone 3"),
           ev("17:41:50.300", "SPEED", "4014", "Slot 4: Speed -> Step 40")] * 1
          + [ev(f"17:41:{51 + i}.300", "SPEED", "4014", "Slot 4: Speed -> Step 40") for i in range(8)]
          + [ev("17:42:14.493", "SLOT", "4014", "Slot 4 NULL move on In-Use slot (STEAL / re-acquire)"),
             ev("17:42:15.000", "WITHROTTLE", "-", "Connected to 192.168.7.1:12090 from C:\\Users\\bob\\x.csv", True)])
ALERTS = [{"stamp": "2026-12-01 17:42:14", "last": "2026-12-01 17:42:14", "severity": "warning", "category": "steal",
           "message": "Loco 4014 steal <&>", "ref": "loco:4014", "count": 1, "new": True}]


def read_xml(path, part):
    with zipfile.ZipFile(path) as z:
        return z.read(part).decode("utf-8")


class ReportTests(unittest.TestCase):
    def build(self, evs=EVENTS, als=ALERTS, roster=None, include=True):
        d = ad.build_digest(evs, als, roster, "dcc_session_20261201_174214.csv", include)
        tmp = tempfile.mkdtemp()
        return rep.write_report(Path(tmp) / "r.docx", d, evs, als, roster, include, "3.0.0")

    def test_package_parts_are_well_formed_xml(self):
        p = self.build()
        with zipfile.ZipFile(p) as z:
            self.assertIsNone(z.testzip())
            for name in z.namelist():
                minidom.parseString(z.read(name))

    def test_header_summary_and_samples(self):
        xml = read_xml(self.build(), "word/document.xml")
        for text in ("About this data", "2026-12-01", "Summary of findings", "Alerts", "NULL move", "x9"):
            self.assertIn(text, xml)
        self.assertIn("&lt;&amp;&gt;", xml)                       # special characters are escaped

    def test_private_details_removed(self):
        xml = read_xml(self.build(), "word/document.xml")
        for bad in ("192.168.7.1", "C:\\Users", "bob"):
            self.assertNotIn(bad, xml)

    def test_roster_names_follow_switch(self):
        self.assertIn("UP 4014", read_xml(self.build(roster=FakeRoster(), include=True), "word/document.xml"))
        self.assertNotIn("UP 4014", read_xml(self.build(roster=FakeRoster(), include=False), "word/document.xml"))

    def test_empty_data_still_makes_a_file(self):
        xml = read_xml(self.build([], []), "word/document.xml")
        self.assertIn("No packet events", xml)

    def test_sample_is_not_the_whole_log(self):
        many = [ev(f"10:{i // 60:02d}:{i % 60:02d}.000", "SPEED", str(1000 + i), f"Slot: Speed -> Step {i % 100}")
                for i in range(600)]
        als = [{"stamp": "2026-12-01 10:05:00", "last": "2026-12-01 10:05:00", "severity": "warning", "category": "x",
                "message": "m", "ref": "", "count": 1, "new": True}]
        xml = read_xml(self.build(many, als), "word/document.xml")
        self.assertLess(xml.count("<w:tr>") + xml.count("<w:tr "), 200)

    def test_bold_markup(self):
        d = Doc("t")
        d.para("a **b** c")
        self.assertEqual(d.body[0].count("<w:b/>"), 1)


if __name__ == "__main__":
    unittest.main()


class ScreenViewTests(unittest.TestCase):
    def view(self, evs=EVENTS, als=ALERTS, roster=None, include=True):
        d = ad.build_digest(evs, als, roster, "dcc_session_20261201_174214.csv", include)
        return rep.screen_markdown(d, evs, als, roster, include)

    def test_sections_and_content(self):
        md = self.view()
        for text in ("Local analysis (on screen)", "Summary of findings", "#### Alerts", "2026-12-01", "NULL move",
                     "Around the most important alerts", "no AI was used"):
            self.assertIn(text, md)
        self.assertIn("| First seen |", md)

    def test_private_details_removed_and_pipes_safe(self):
        md = self.view()
        for bad in ("192.168.7.1", "C:\\Users", "bob"):
            self.assertNotIn(bad, md)
        self.assertEqual(rep._cell("a|b\nc"), "a/b c")

    def test_roster_names_follow_switch(self):
        self.assertIn("UP 4014", self.view(roster=FakeRoster(), include=True))
        self.assertNotIn("UP 4014", self.view(roster=FakeRoster(), include=False))

    def test_empty_data(self):
        md = self.view([], [])
        self.assertIn("No alerts in this data.", md)
        self.assertIn("No activity data was loaded.", md)

    def test_long_alert_list_is_shortened_and_points_to_the_report(self):
        many = [dict(ALERTS[0], stamp=f"2026-12-01 17:{i:02d}:00", message=f"m{i}") for i in range(30)]
        md = self.view(als=many)
        self.assertIn("more alert(s) are in the Word report", md)

    def test_alert_guidance_and_clues_appear_in_report_and_screen(self):
        evs = [
            ev("15:42:38.475", "SPEED", "6811", "Slot 4: Speed -> E-STOP"),
            ev("15:42:56.587", "SLOT", "6811", "Slot 4 Status -> [Common, 128-step, MU=None]"),
            ev("15:43:57.820", "WITHROTTLE", "-", "VN2.0"),
            ev("15:43:58.100", "SPEED", "6811", "Slot 4: Speed -> Step 10"),
        ]
        als = [
            {"stamp": "2026-12-15 15:42:56", "last": "2026-12-15 15:42:56", "severity": "warning",
             "category": "roster", "key": "cv29:6811:128",
             "message": "Penn Central 6811 (#6811): DCS52 slot is 128-step but roster CV29=32 indicates 14-step",
             "ref": "loco:6811", "count": 2, "new": True},
        ]
        md = self.view(evs=evs, als=als)
        self.assertIn("Likely causes & suggested fixes", md)
        self.assertIn("Likely cause:", md)
        self.assertIn("Suggested fix:", md)
        self.assertIn("Observed in surrounding events:", md)
        self.assertIn("E-STOP seen at 15:42:38.475", md)
        self.assertIn("Use eStop", md)

        d = ad.build_digest(evs, als, None, "dcc_session_20261215_154358.csv", True)
        tmp = tempfile.mkdtemp()
        p = rep.write_report(Path(tmp) / "g.docx", d, evs, als, None, True, "3.2.4")
        xml = read_xml(p, "word/document.xml")
        self.assertIn("Likely causes &amp; suggested fixes", xml)
        self.assertIn("Suggested fix:", xml)
