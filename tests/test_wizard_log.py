"""Wizard event logging and the JMRI structure report: what is written, and what must never be."""
import logging
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import jmri_info
import wizard_log
from test_jmri_info import PROPS, make_profile


class FieldTests(unittest.TestCase):
    def test_safe_keeps_words_and_numbers_only(self) -> None:
        s = wizard_log.safe
        self.assertEqual([s("direct_usb"), s(1234), s(True), s(False), s(None), s(1.5), s(["l2", "l3"]), s([])],
                         ["direct_usb", "1234", "yes", "no", "-", "1.5", "l2,l3", "none"])
        for private in ("My Home Wi-Fi", r"C:\Users\Bob\JMRI", "192.168.1.20 ", "Bob's layout", "x" * 80):
            self.assertEqual(s(private), "<text>", private)

    def test_host_kind_never_returns_the_address(self) -> None:
        k = wizard_log.host_kind
        self.assertEqual([k("127.0.0.1"), k("localhost"), k("192.168.7.1"), k("192.168.1.20"), k("10.1.2.3"),
                          k("172.20.0.5"), k("172.40.0.5"), k("example.com"), k("")],
                         ["loopback", "loopback", "lnwi_default", "private_lan", "private_lan", "private_lan",
                          "other", "other", "empty"])

    def test_redact_replaces_folders_and_names(self) -> None:
        env = {"USERNAME": "Bobby", "COMPUTERNAME": "LAYOUTPC", "ProgramFiles": r"C:\Program Files",
               "LOCALAPPDATA": r"C:\Users\Bobby\AppData\Local"}
        text = (r"C:\Users\Bobby\JMRI\x  C:/Users/Bobby/JMRI/y  C:\Program Files\JMRI\DecoderPro.exe  "
                r"C:\Users\Bobby\AppData\Local\Programs  host LAYOUTPC user Bobby")
        out = wizard_log.redact_text(text, home=Path(r"C:\Users\Bobby"), env=env)
        for private in ("Bobby", "LAYOUTPC"):
            self.assertNotIn(private, out)
        self.assertIn(r"%USERPROFILE%\JMRI\x", out)
        self.assertIn("%USERPROFILE%/JMRI/y", out)
        self.assertIn(r"%ProgramFiles%\JMRI\DecoderPro.exe", out)
        self.assertIn(r"%LOCALAPPDATA%\Programs", out)

    def test_redact_does_not_mangle_short_names_or_words_that_contain_them(self) -> None:
        out = wizard_log.redact_text("ab and abc and Barbara", home=Path("/h/home/x"), env={"USERNAME": "Bar"})
        self.assertEqual(out, "ab and abc and Barbara")


class WizardLogTests(unittest.TestCase):
    def test_events_carry_session_and_only_safe_fields(self) -> None:
        wl = wizard_log.WizardLog()
        sid = wl.start()
        with self.assertLogs("totaltraintool", "INFO") as cm:
            wl.event("choice", field="l3_choice", value="lnwi", by="plan", ssid="Home Wi-Fi", n=3)
            wl.event("closed")
        self.assertRegex(cm.output[0], r"WIZARD\[%s \+\d+\.\ds\] choice: field=l3_choice value=lnwi by=plan ssid=<text> n=3" % sid)
        self.assertRegex(cm.output[1], r"WIZARD\[%s \+\d+\.\ds\] closed$" % sid)

    def test_sessions_are_numbered(self) -> None:
        a, b = wizard_log.WizardLog().start(), wizard_log.WizardLog().start()
        self.assertNotEqual(a, b)

    def test_exception_is_logged_with_trace_and_redaction(self) -> None:
        import os
        home = os.path.expanduser("~")
        wl = wizard_log.WizardLog()
        wl.start()
        try:
            raise ValueError("cannot read " + home)
        except ValueError as exc:
            with self.assertLogs("totaltraintool", "ERROR") as cm:
                wl.exception("scan_failed", exc)
        text = "\n".join(cm.output)
        self.assertIn("scan_failed: ValueError", text)
        self.assertIn("Traceback", text)
        if len(home) >= 4:
            self.assertNotIn(home, text)


SECRETS = ("SomeoneSecret", "Bobby", "My Secret Layout", "PrivatePanels")


class StructureReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / "Bobby"
        self.home.mkdir()
        self.profile = make_profile(self.home, "My Secret Layout.jmri")
        (self.home / "JMRI" / "PrivatePanels.xml").write_text("<x/>", encoding="utf-8")
        (self.home / "JMRI" / "DecoderProConfig3.properties").write_text(
            "autostart=true\nprofileName=My Secret Layout\n", encoding="utf-8")
        (self.profile / "profile" / "jmri-AA-BB-CC-11111111").mkdir()
        (self.profile / "profile" / "jmri-AA-BB-CC-11111111" / "profile.xml").write_text(
            '<auxiliary-configuration><connections><connection class="jmri.jmrix.loconet.pr3.ConnectionConfig" '
            'port="COM7" userName="Bobby LocoNet" manufacturer="Digitrax" systemPrefix="L"/></connections>'
            '</auxiliary-configuration>', encoding="utf-8")
        self.lines = jmri_info.diagnostic_lines(home=self.home, env={"USERNAME": "Bobby"}, program_dirs=[])
        self.text = "\n".join(self.lines)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_every_line_is_tagged(self) -> None:
        self.assertTrue(self.lines and all(l.startswith("JMRI FILES: ") for l in self.lines))

    def test_no_private_text_is_written(self) -> None:
        for secret in SECRETS:
            self.assertNotIn(secret, self.text)
        self.assertNotIn(str(self.home), self.text)
        self.assertNotIn("COM7", self.text)                      # connection details beyond the class are not copied

    def test_structure_needed_to_check_the_parser_is_there(self) -> None:
        for expect in ("<profile#1>.jmri", "<file.xml>", "DecoderProConfig3.properties", "last-used: profile#1",
                       "matched-as=folder-name-no-ext", "chosen-profile: #1 source=last-used",
                       "jmri-jmrix-loconet-loconetovertcp.port=1234", "jmri-web-server.port=12081",
                       "jmri-jmrit-roster.directory=preference:", "jmri-jmrit-roster.defaultOwner=<text:",
                       "WiThrottlePreferences@getPort=12091", "perform[class=x name=WiThrottleCreationAction",
                       "connection[class=ConnectionConfigXml", "jmri-<node>/",
                       "withrottle<-throttle/WiThrottlePreferences.xml:getPort", "loconet_tcp<-profile.properties:",
                       "started-by-jmri=withrottle,web", "connection=simulator", "locos=2"):
            self.assertIn(expect, self.text, expect)
        self.assertIn("connection[class=ConnectionConfig manufacturer=Digitrax systemPrefix=L]", self.text)

    def test_nothing_found_is_reported_not_raised(self) -> None:
        lines = jmri_info.diagnostic_lines(home=self.home / "nowhere", env={}, program_dirs=[])
        self.assertIn("0 profiles found", "\n".join(lines))

    def test_damaged_and_odd_files_never_raise(self) -> None:
        (self.profile / "profile" / "profile.xml").write_text("<<broken", encoding="utf-8")
        (self.profile / "throttle" / "WiThrottlePreferences.xml").write_bytes(b"\xff\xfe\x00junk")
        (self.profile / "profile" / "profile.properties").write_bytes(b"\x00\x01\x02")
        lines = jmri_info.diagnostic_lines(home=self.home, env={}, program_dirs=[])
        self.assertTrue(any("xml-parse-error" in l for l in lines))

    def test_report_is_capped(self) -> None:
        d = self.profile / "throttle"
        for i in range(60):
            (d / f"extra{i}.xml").write_text("<a/>", encoding="utf-8")
        for i in range(40):
            (self.profile / f"more{i}.properties").write_text("a=1\n", encoding="utf-8")
        lines = jmri_info.diagnostic_lines(home=self.home, env={}, program_dirs=[])
        self.assertLessEqual(len(lines), jmri_info.DIAG_MAX_LINES + 1)
        self.assertTrue(all(len(l) <= jmri_info.DIAG_MAX_LINE + 40 for l in lines))

    def test_program_folder_contents_are_listed(self) -> None:
        prog = Path(self._tmp.name) / "Program Files" / "JMRI"
        (prog / "lib").mkdir(parents=True)
        (prog / "DecoderPro.exe").write_text("x")
        text = "\n".join(jmri_info.diagnostic_lines(home=self.home, env={}, program_dirs=[prog]))
        self.assertIn("markers=DecoderPro.exe", text)
        self.assertIn("program-folder-contents: DecoderPro.exe lib/", text)

    def test_folder_variables_are_reported_with_paths_replaced(self) -> None:
        lines = jmri_info.diagnostic_lines(home=self.home, env={"JMRI_PREFSDIR": str(self.home / "JMRI"), "USERNAME": "Bobby"},
                                           program_dirs=[])
        text = "\n".join(lines)
        self.assertIn("JMRI_PREFSDIR=set:%JMRI_PREFSDIR%", text)
        self.assertNotIn("Bobby", text)


if __name__ == "__main__":
    unittest.main()
