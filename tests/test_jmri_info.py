"""JMRI detection: fake profile folders only; nothing here touches a real JMRI install."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import jmri_info
import retry_policy

PROPS = """#JMRI Preferences
jmri-jmrix-loconet-loconetovertcp.port=1234
jmri-jmrit-roster.defaultOwner=SomeoneSecret
jmri-jmrit-roster.directory=preference\\:
jmri-web-server.port=12081
"""
XML_TMPL = """<?xml version="1.0" encoding="UTF-8"?>
<auxiliary-configuration xmlns="http://www.netbeans.org/ns/auxiliary-configuration/1">
 <connections xmlns="http://jmri.org/xml/schema/auxiliary-configuration/connections-2-9-6.xsd">
  <connection xmlns="" class="{cls}" disabled="{dis}" manufacturer="Digitrax" systemPrefix="L" userName="LocoNet"/>
 </connections>
 <startup xmlns="http://jmri.org/xml/schema/auxiliary-configuration/startup-4-3-5.xsd">
  <perform xmlns="" class="x" enabled="yes" name="jmri.jmrit.withrottle.WiThrottleCreationAction" type="Action"/>
  <perform xmlns="" class="x" enabled="no" name="jmri.jmrix.loconet.loconetovertcp.LnTcpServerAction" type="Action"/>
  <perform xmlns="" class="x" enabled="yes" name="jmri.web.server.WebServerAction" type="Action"/>
 </startup>
</auxiliary-configuration>"""
ROSTER = '<roster-config><roster><locomotive id="A"/><locomotive id="B"/></roster></roster-config>'


def make_profile(home: Path, name="My.jmri", cls="jmri.jmrix.loconet.hexfile.configurexml.ConnectionConfigXml",
                 dis="no", roster=ROSTER, wt_port="12091") -> Path:
    p = home / "JMRI" / name
    (p / "profile").mkdir(parents=True)
    (p / "throttle").mkdir()
    (p / "profile" / "profile.properties").write_text(PROPS, encoding="utf-8")
    (p / "profile" / "profile.xml").write_text(XML_TMPL.format(cls=cls, dis=dis), encoding="utf-8")
    (p / "throttle" / "WiThrottlePreferences.xml").write_text(
        f'<withrottle-prefs><WiThrottlePreferences getPort="{wt_port}" /></withrottle-prefs>', encoding="utf-8")
    if roster is not None:
        (p / "roster.xml").write_text(roster, encoding="utf-8")
    return p


class ProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_reads_ports_servers_connection_and_roster(self) -> None:
        make_profile(self.home)
        info = jmri_info.scan(home=self.home, program_dirs=[])
        self.assertTrue(info.profile_found)
        self.assertFalse(info.installed)
        self.assertEqual(info.ports, {"loconet_tcp": 1234, "withrottle": 12091, "web": 12081})
        self.assertEqual(info.servers_configured, ["withrottle", "web"])      # the disabled start-up item is ignored
        self.assertEqual(info.connection_kind, "simulator")
        self.assertEqual(info.roster_count, 2)

    def test_connection_kinds(self) -> None:
        self.assertEqual(jmri_info.classify_connection("jmri.jmrix.loconet.locobuffer.ConnectionConfig"), "hardware")
        self.assertEqual(jmri_info.classify_connection("jmri.jmrix.loconet.loconetovertcp.ConnectionConfig"), "network")
        self.assertEqual(jmri_info.classify_connection("jmri.jmrix.lenz.xnetsimulator.X"), "other")
        make_profile(self.home, cls="jmri.jmrix.loconet.pr4.ConnectionConfigXml", dis="yes")
        info = jmri_info.scan(home=self.home, program_dirs=[])
        self.assertEqual(info.connection_kind, "hardware")
        self.assertTrue(info.connection_disabled)

    def test_newest_profile_wins(self) -> None:
        old = make_profile(self.home, "Old.jmri")
        new = make_profile(self.home, "New.jmri", roster="<roster-config/>")
        os.utime(old / "profile" / "profile.properties", (time.time() - 1000, time.time() - 1000))
        info = jmri_info.scan(home=self.home, program_dirs=[])
        self.assertTrue(info.profile_dir.endswith("New.jmri"))
        self.assertEqual(info.roster_count, 0)

    def test_defaults_when_nothing_found_and_never_raises(self) -> None:
        info = jmri_info.scan(home=self.home / "missing", program_dirs=[])
        self.assertFalse(info.present)
        self.assertEqual(info.ports, jmri_info.DEFAULT_PORTS)
        self.assertEqual(info.connection_kind, "unknown")

    def test_damaged_files_are_tolerated(self) -> None:
        p = make_profile(self.home)
        (p / "profile" / "profile.xml").write_text("<not xml", encoding="utf-8")
        (p / "throttle" / "WiThrottlePreferences.xml").write_text("garbage", encoding="utf-8")
        info = jmri_info.scan(home=self.home, program_dirs=[])
        self.assertTrue(info.profile_found)
        self.assertEqual(info.ports["withrottle"], 12090)
        self.assertEqual(info.servers_configured, [])

    def test_missing_roster_is_unknown_and_empty_roster_is_zero(self) -> None:
        make_profile(self.home, roster=None)
        self.assertIsNone(jmri_info.scan(home=self.home, program_dirs=[]).roster_count)

    def test_finds_program_folder(self) -> None:
        prog = self.home / "Program Files" / "JMRI"
        prog.mkdir(parents=True)
        self.assertEqual(jmri_info.find_install([prog]), "")           # an empty folder is not JMRI
        (prog / "DecoderPro.exe").write_text("x")
        self.assertEqual(jmri_info.find_install([prog]), str(prog))

    def test_properties_parser_handles_escapes(self) -> None:
        d = jmri_info.parse_properties("# c\nkey=a\\:b\nother : value\n!x=y\n")
        self.assertEqual(d, {"key": "a:b", "other": "value"})

    def test_log_summary_has_no_names_or_paths(self) -> None:
        make_profile(self.home)
        info = jmri_info.scan(home=self.home, program_dirs=[])
        line = jmri_info.log_summary(info)
        for text in ("SomeoneSecret", str(self.home), "My.jmri"):
            self.assertNotIn(text, line)
        self.assertIn("servers_started_by_jmri=withrottle,web", line)
        self.assertIn("jmri_connection=simulator", line)
        self.assertIn("roster_locos=2", line)


class AdviceTests(unittest.TestCase):
    def info(self, **kw) -> jmri_info.JmriInfo:
        base = dict(installed=True, profile_found=True)
        base.update(kw)
        return jmri_info.JmriInfo(**base)

    def texts(self, items, where=None):
        return " ".join(a.text for a in items if where is None or a.where == where)

    def test_no_jmri_means_no_advice(self) -> None:
        self.assertEqual(jmri_info.build_advice(jmri_info.JmriInfo(), {}), [])

    def test_always_tells_user_to_start_jmri_first(self) -> None:
        items = jmri_info.build_advice(self.info(), {})
        self.assertIn("start JMRI before you start TotalTrainTool", self.texts(items, "l2"))
        self.assertIn("does not look like it is running", self.texts(items, "general"))

    def test_configured_but_not_running(self) -> None:
        info = self.info()
        info.configured.update(loconet_tcp=True, withrottle=True, web=True)
        items = jmri_info.build_advice(info, {})
        self.assertIn("set to start its LocoNetOverTcp server (port 1234) but it is not answering", self.texts(items, "l2"))
        self.assertIn("set to start its WiThrottle server (port 12090) but it is not answering", self.texts(items, "l3"))
        self.assertIn("web server (port 12080) but it is not answering", self.texts(items, "roster"))

    def test_running_servers_are_recommended(self) -> None:
        probe = {"jmri_tcp": {"ok": True}, "jmri_wt": {"ok": True}, "web_roster": {"ok": True}}
        items = jmri_info.build_advice(self.info(roster_count=3), probe)
        self.assertIn("LocoNetOverTcp server is running", self.texts(items, "l2"))
        self.assertIn("WiThrottle server is running", self.texts(items, "l3"))
        self.assertIn("3 locomotives", self.texts(items, "roster"))
        self.assertNotIn("does not look like it is running", self.texts(items))

    def test_not_configured_suggests_starting_it(self) -> None:
        items = jmri_info.build_advice(self.info(), {"jmri_tcp": {"ok": False}})
        self.assertIn("not set to start its LocoNetOverTcp server", self.texts(items, "l2"))
        self.assertIn("not set to start its WiThrottle server", self.texts(items, "l3"))

    def test_simulator_empty_roster_and_usb_in_use(self) -> None:
        probe = {"jmri_tcp": {"ok": True}, "com_ports": [{"is_digitrax": True, "status": "Digitrax / LocoNet USB (In use, e.g. JMRI)"}]}
        items = jmri_info.build_advice(self.info(connection_kind="simulator", roster_count=0), probe)
        self.assertIn("built-in simulator", self.texts(items, "l2"))
        self.assertIn("already in use", self.texts(items, "l2"))
        self.assertIn("no locomotives yet", self.texts(items, "roster"))

    def test_other_connection_is_flagged(self) -> None:
        items = jmri_info.build_advice(self.info(connection_kind="other"), {})
        self.assertIn("not a LocoNet connection", self.texts(items, "l2"))


class UsbNoServersWarningTests(unittest.TestCase):
    def warned(self, items, where) -> bool:
        return any(a.where == where and a.level == "warn" and a.text.startswith("WARNING: JMRI here is set up to use the DCS52")
                   for a in items)

    def test_warns_when_jmri_uses_usb_and_no_servers_are_on(self) -> None:
        info = jmri_info.JmriInfo(installed=True, profile_found=True, connection_kind="hardware")
        items = jmri_info.build_advice(info, {})
        self.assertTrue(self.warned(items, "l2") and self.warned(items, "l3"))
        self.assertIn("let JMRI start first", items[[a.where for a in items].index("l2")].text)

    def test_no_warning_when_a_server_is_configured_or_running(self) -> None:
        info = jmri_info.JmriInfo(installed=True, profile_found=True, connection_kind="hardware")
        info.configured["withrottle"] = True
        self.assertFalse(self.warned(jmri_info.build_advice(info, {}), "l2"))
        bare = jmri_info.JmriInfo(installed=True, profile_found=True, connection_kind="hardware")
        self.assertFalse(self.warned(jmri_info.build_advice(bare, {"jmri_tcp": {"ok": True}}), "l2"))

    def test_no_warning_for_simulator_network_or_missing_jmri(self) -> None:
        for kind in ("simulator", "network", "other", "none", "unknown"):
            info = jmri_info.JmriInfo(installed=True, profile_found=True, connection_kind=kind)
            self.assertFalse(self.warned(jmri_info.build_advice(info, {}), "l2"), kind)
        self.assertEqual(jmri_info.build_advice(jmri_info.JmriInfo(connection_kind="hardware"), {}), [])

    def test_web_server_alone_does_not_count_as_a_layer_2_or_3_server(self) -> None:
        info = jmri_info.JmriInfo(installed=True, profile_found=True, connection_kind="hardware")
        info.configured["web"] = True
        self.assertTrue(self.warned(jmri_info.build_advice(info, {"web_roster": {"ok": True}}), "l2"))


class AdviceLoggingTests(unittest.TestCase):
    def test_every_advice_item_has_a_log_code(self) -> None:
        info = jmri_info.JmriInfo(installed=True, profile_found=True, connection_kind="hardware", roster_count=0)
        info.configured.update(loconet_tcp=True, withrottle=True, web=True)
        for probe in ({}, {"jmri_tcp": {"ok": True}, "jmri_wt": {"ok": True}, "web_roster": {"ok": True}}):
            for a in jmri_info.build_advice(info, probe):
                self.assertTrue(a.code, a.text)

    def test_advice_line_lists_warning_codes_only(self) -> None:
        info = jmri_info.JmriInfo(installed=True, profile_found=True, connection_kind="hardware")
        line = jmri_info.advice_log_line(jmri_info.build_advice(info, {}))
        self.assertIn("usb_and_no_servers", line.split("| notes=")[0])
        self.assertIn("jmri_not_running", line)
        self.assertNotIn("WARNING", line)                      # codes only, never the message text

    def test_summary_includes_ports(self) -> None:
        self.assertIn("ports=1234/12090/12080", jmri_info.log_summary(jmri_info.JmriInfo()))


class BootDelayTests(unittest.TestCase):
    def test_clamp(self) -> None:
        c = retry_policy.clamp_boot_delay
        self.assertEqual([c(0), c(30), c("45"), c(30.9), c(-5), c(5000), c(None), c("abc"), c("")], [0, 30, 45, 30, 0, 600, 0, 0, 0])


class WindowsLocationTests(unittest.TestCase):
    """Where a Windows JMRI install and its profiles may be, using fake folders and a fake environment."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def program(self, folder: Path, marker="DecoderPro.exe") -> Path:
        folder.mkdir(parents=True)
        (folder / marker).write_text("x")
        return folder

    def test_versioned_program_folders_newest_wins(self) -> None:
        pf = self.root / "Program Files"
        self.program(pf / "JMRI" / "JMRI 5.9")
        newest = self.program(pf / "JMRI" / "JMRI 5.10")
        env = {"ProgramFiles": str(pf), "ProgramFiles(x86)": str(self.root / "none"), "ProgramW6432": ""}
        self.assertEqual(jmri_info.find_install(jmri_info._program_candidates(env)), str(newest))

    def test_program_folder_directly_under_jmri_still_found(self) -> None:
        pf = self.root / "Program Files"
        direct = self.program(pf / "JMRI", "PanelPro.exe")
        env = {"ProgramFiles": str(pf), "ProgramFiles(x86)": "", "ProgramW6432": ""}
        self.assertEqual(jmri_info.find_install(jmri_info._program_candidates(env)), str(direct))

    def test_jmri_home_and_local_programs_folders(self) -> None:
        home_dir = self.program(self.root / "elsewhere" / "JMRI")
        env = {"JMRI_HOME": str(home_dir), "ProgramFiles": "", "ProgramFiles(x86)": ""}
        self.assertEqual(jmri_info.find_install(jmri_info._program_candidates(env)), str(home_dir))
        per_user = self.program(self.root / "Local" / "Programs" / "JMRI", "jmri.jar")
        env2 = {"LOCALAPPDATA": str(self.root / "Local"), "ProgramFiles": str(self.root / "n"), "ProgramFiles(x86)": ""}
        self.assertEqual(jmri_info.find_install(jmri_info._program_candidates(env2)), str(per_user))

    def test_no_jmri_anywhere(self) -> None:
        env = {"ProgramFiles": str(self.root / "a"), "ProgramFiles(x86)": str(self.root / "b")}
        self.assertEqual(jmri_info.find_install(jmri_info._program_candidates(env)), "")

    def test_prefsdir_and_userhome_variables_are_honoured(self) -> None:
        prefs = self.root / "MyPrefs"
        make_profile(prefs.parent, "Odd.jmri")                                 # makes <parent>/JMRI/Odd.jmri
        (prefs.parent / "JMRI").rename(prefs)
        info = jmri_info.scan(home=self.home, program_dirs=[], env={"JMRI_PREFSDIR": str(prefs)})
        self.assertTrue(info.profile_dir.endswith("Odd.jmri"))
        other = self.root / "OtherHome"
        make_profile(other, "Moved.jmri")
        info2 = jmri_info.scan(home=self.home, program_dirs=[], env={"JMRI_USERHOME": str(other)})
        self.assertTrue(info2.profile_dir.endswith("Moved.jmri"))

    def test_profiles_xml_finds_profile_stored_elsewhere(self) -> None:
        far = self.root / "Dropbox" / "Layout.jmri"
        (far / "profile").mkdir(parents=True)
        (far / "profile" / "profile.properties").write_text(PROPS, encoding="utf-8")
        (self.home / "JMRI").mkdir()
        (self.home / "JMRI" / "profiles.xml").write_text(
            f'<profiles><profile name="Layout" path="{far}"/></profiles>', encoding="utf-8")
        info = jmri_info.scan(home=self.home, program_dirs=[], env={})
        self.assertEqual(info.profile_dir, str(far))

    def test_profiles_xml_search_path_element(self) -> None:
        shared = self.root / "Shared"
        make_profile(self.root / "Shared_parent", "InShared.jmri")
        (self.root / "Shared_parent" / "JMRI").rename(shared)
        (self.home / "JMRI").mkdir()
        (self.home / "JMRI" / "profiles.xml").write_text(
            f"<profiles><searchPaths><path default='true'>{shared}</path></searchPaths></profiles>", encoding="utf-8")
        self.assertTrue(jmri_info.scan(home=self.home, program_dirs=[], env={}).profile_dir.endswith("InShared.jmri"))

    def test_damaged_profiles_xml_is_ignored(self) -> None:
        make_profile(self.home)
        (self.home / "JMRI" / "profiles.xml").write_text("<<not xml", encoding="utf-8")
        self.assertTrue(jmri_info.scan(home=self.home, program_dirs=[], env={}).profile_found)

    def test_last_used_profile_beats_newest(self) -> None:
        used = make_profile(self.home, "Layout.jmri")
        newer = make_profile(self.home, "Scratch.jmri", roster="<roster-config/>")
        os.utime(used / "profile" / "profile.properties", (time.time() - 5000, time.time() - 5000))
        (self.home / "JMRI" / "DecoderProConfig3.properties").write_text(
            "#DecoderPro\nautostart=true\nprofileName=Layout\n", encoding="utf-8")
        info = jmri_info.scan(home=self.home, program_dirs=[], env={})
        self.assertEqual(info.profile_dir, str(used))
        self.assertEqual(info.profile_source, "last-used")
        self.assertEqual(info.roster_count, 2)
        self.assertNotEqual(info.profile_dir, str(newer))
        self.assertIn("profile=found(last-used)", jmri_info.log_summary(info))

    def test_last_used_by_full_path_and_identity(self) -> None:
        used = make_profile(self.home, "Layout.jmri")
        (used / "profile" / "profile.properties").write_text(PROPS + "id=Layout.1a2b3c4d\n", encoding="utf-8")
        make_profile(self.home, "Scratch.jmri")
        cfg = self.home / "JMRI" / "PanelProConfig2.properties"
        cfg.write_text("lastProfile=Layout.1a2b3c4d\n", encoding="utf-8")
        self.assertEqual(jmri_info.scan(home=self.home, program_dirs=[], env={}).profile_dir, str(used))
        cfg.write_text(f"lastProfile={used}\n".replace("\\", "\\\\"), encoding="utf-8")
        self.assertEqual(jmri_info.scan(home=self.home, program_dirs=[], env={}).profile_dir, str(used))

    def test_unmatched_app_config_falls_back_to_newest(self) -> None:
        make_profile(self.home, "Only.jmri")
        (self.home / "JMRI" / "DecoderProConfig3.properties").write_text("profileName=Gone\n", encoding="utf-8")
        info = jmri_info.scan(home=self.home, program_dirs=[], env={})
        self.assertTrue(info.profile_dir.endswith("Only.jmri"))
        self.assertEqual(info.profile_source, "newest")

    def test_nothing_found_gives_no_source(self) -> None:
        info = jmri_info.scan(home=self.home / "missing", program_dirs=[], env={})
        self.assertEqual((info.profile_dir, info.profile_source), ("", ""))


def probe(l2=False, l3=False, web=False, count=3, **extra):
    d = {"jmri_tcp": {"ok": l2, "port": 1234}, "jmri_wt": {"ok": l3, "port": 12090},
         "web_roster": {"ok": web, "port": 12080, "count": count if web else 0}}
    d.update(extra)
    return d


class PreferredSetupTests(unittest.TestCase):
    def info(self, **kw) -> jmri_info.JmriInfo:
        base = dict(installed=True, profile_found=True)
        base.update(kw)
        return jmri_info.JmriInfo(**base)

    def states(self, status) -> dict:
        return {s.key: s.state for s in status.services}

    def test_everything_served_by_jmri(self) -> None:
        st = jmri_info.preferred_setup_status(self.info(), probe(True, True, True))
        self.assertTrue(st.all_ok and st.jmri_running)
        self.assertEqual(self.states(st), {"l2": "ok", "l3": "ok", "roster": "ok"})
        self.assertIn("3 locomotives", st.get("roster").detail)

    def test_nothing_enabled(self) -> None:
        st = jmri_info.preferred_setup_status(self.info(), probe())
        self.assertFalse(st.all_ok or st.jmri_running)
        self.assertEqual(set(self.states(st).values()), {"not_enabled"})
        self.assertIn("LocoNet > Start LocoNetOverTCP Server", st.get("l2").detail)
        self.assertIn("Tools > Throttles > Start WiThrottle", st.get("l3").detail)
        self.assertIn("Tools > Start JMRI Web Server", st.get("roster").detail)
        self.assertIn("Start Web Server", st.get("roster").detail)

    def test_configured_but_not_answering_is_distinct(self) -> None:
        info = self.info()
        info.configured.update(loconet_tcp=True, web=True)
        st = jmri_info.preferred_setup_status(info, probe())
        self.assertEqual(self.states(st), {"l2": "not_answering", "l3": "not_enabled", "roster": "not_answering"})
        self.assertIn("not answering", st.get("l2").detail)

    def test_partial_and_empty_roster(self) -> None:
        st = jmri_info.preferred_setup_status(self.info(), probe(l2=True, web=True, count=0))
        self.assertEqual(self.states(st), {"l2": "ok", "l3": "not_enabled", "roster": "empty"})
        self.assertTrue(st.jmri_running)                                      # something answered
        self.assertEqual([s.key for s in st.working], ["l2"])
        self.assertEqual([s.key for s in st.failing], ["l3", "roster"])
        self.assertIn("no locomotives", st.get("roster").detail)

    def test_jmri_not_found(self) -> None:
        st = jmri_info.preferred_setup_status(jmri_info.JmriInfo(), probe())
        self.assertEqual(set(self.states(st).values()), {"no_jmri"})
        self.assertFalse(st.jmri_present)

    def test_ports_come_from_the_probe_that_answered(self) -> None:
        p = probe(True, True, True)
        p["jmri_tcp"]["port"] = 1240
        self.assertEqual(jmri_info.preferred_setup_status(self.info(), p).get("l2").port, 1240)

    def test_empty_probe_never_raises(self) -> None:
        st = jmri_info.preferred_setup_status(self.info(), {})
        self.assertEqual(len(st.services), 3)
        self.assertFalse(st.all_ok)

    def test_log_line_is_state_words_only(self) -> None:
        st = jmri_info.preferred_setup_status(self.info(), probe(l2=True))
        line = jmri_info.preferred_log_line(st, "quit")
        self.assertEqual(line, "PREFERRED SETUP: l2=ok l3=not_enabled roster=not_enabled all_ok=no choice=quit")
        for s in st.services:
            self.assertTrue(s.code)


class DirectAttachPlanTests(unittest.TestCase):
    DIGITRAX_FREE = {"device": "COM5", "is_digitrax": True, "accessible": True}
    DIGITRAX_BUSY = {"device": "COM5", "is_digitrax": True, "accessible": False}

    def plan(self, p, info=None):
        info = info or jmri_info.JmriInfo(installed=True, profile_found=True)
        st = jmri_info.preferred_setup_status(info, p)
        return jmri_info.direct_attach_plan(st, p)

    def test_nothing_served_selects_usb_and_lnwi(self) -> None:
        plan = self.plan(probe(com_ports=[self.DIGITRAX_FREE], lnwi={"ok": True}))
        self.assertEqual((plan.l2_mode, plan.l3_choice), ("direct_usb", "lnwi"))
        text = " ".join(plan.notes)
        self.assertIn("COM5", text)
        self.assertIn("LNWI answered", text)
        self.assertIn("Roster:", text)

    def test_usb_in_use_by_jmri_is_not_selected(self) -> None:
        plan = self.plan(probe(com_ports=[self.DIGITRAX_BUSY]))
        self.assertIsNone(plan.l2_mode)
        self.assertIn("already in use", " ".join(plan.notes))

    def test_no_digitrax_port_found(self) -> None:
        plan = self.plan(probe(com_ports=[{"device": "COM1", "is_digitrax": False, "accessible": True}]))
        self.assertIsNone(plan.l2_mode)
        self.assertIn("no Digitrax USB port was found", " ".join(plan.notes))

    def test_lnwi_not_reachable_warns_about_single_wifi(self) -> None:
        plan = self.plan(probe(com_ports=[self.DIGITRAX_FREE], lnwi={"ok": False}))
        self.assertEqual(plan.l3_choice, "lnwi")
        self.assertIn("disconnects it from your home network", " ".join(plan.notes))

    def test_only_the_missing_layers_change(self) -> None:
        plan = self.plan(probe(l2=True, web=True, com_ports=[self.DIGITRAX_FREE]))
        self.assertEqual((plan.l2_mode, plan.l3_choice), (None, "lnwi"))
        plan2 = self.plan(probe(l2=True, l3=True, web=True))
        self.assertEqual((plan2.l2_mode, plan2.l3_choice, plan2.notes), (None, None, []))


if __name__ == "__main__":
    unittest.main()


class PortBusyTests(unittest.TestCase):
    def test_other_program_on_l2_port_is_named(self):
        info = jmri_info.JmriInfo(installed=True, configured={"loconet_tcp": True},
                                  ports={"loconet_tcp": 1234, "withrottle": 12090, "web": 12080})
        probe = {"jmri_tcp": {"ok": False, "port": 1234, "msg": "Port open, but no LocoNetOverTcp VERSION banner received"}}
        st = jmri_info.preferred_setup_status(info, probe)
        l2 = [s for s in st.services if s.key == "l2"][0]
        self.assertEqual(l2.state, "port_busy")
        self.assertIn("LM Studio", l2.detail)
        self.assertIn("1234", l2.detail)
