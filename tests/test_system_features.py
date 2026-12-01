"""Tests for 2.0.8 features: disabled-by-default L2, API key loading, network parsing, tray status, boot command."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
import net_tools
import tray_app
import winstart

NETSH_IFACES = """
There is 2 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel AX201
    State                  : connected
    SSID                   : HomeNet
    Signal                 : 91%
    Profile                : HomeNet

    Name                   : Wi-Fi 2
    Description            : USB WiFi
    State                  : disconnected
"""

NETSH_SCAN = """
SSID 1 : HomeNet
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    Encryption              : CCMP
    BSSID 1                 : aa:bb:cc:dd:ee:01
         Signal             : 88%
    BSSID 2                 : aa:bb:cc:dd:ee:02
         Signal             : 95%
SSID 2 : Dtx1-LnServer_1234-7
    Authentication          : Open
    BSSID 1                 : 11:22:33:44:55:66
         Signal             : 60%
"""

PS_JSON = json.dumps({
    "adapters": [
        {"Name": "Wi-Fi", "InterfaceDescription": "Intel AX201", "Status": "Up", "PhysicalMediaType": "Native 802.11", "InterfaceIndex": 5},
        {"Name": "Ethernet", "InterfaceDescription": "Realtek GbE", "Status": "Up", "PhysicalMediaType": "802.3", "InterfaceIndex": 3},
    ],
    "ips": [{"InterfaceIndex": 3, "IPAddress": "192.168.1.20", "PrefixLength": 24},
            {"InterfaceIndex": 5, "IPAddress": "192.168.7.5", "PrefixLength": 24}],
    "gateways": [{"InterfaceIndex": 3, "Gateway": "192.168.1.1"}],
})


class DefaultsTests(unittest.TestCase):
    def test_layer2_defaults_to_disabled(self):
        c = config.AppConfig()
        self.assertEqual(c.l2_mode, "disabled")
        self.assertFalse(c.run_as_tray)
        self.assertFalse(c.run_at_boot)


class ApiKeyTests(unittest.TestCase):
    def test_env_var_wins(self):
        import log_submitter
        with mock.patch.dict(os.environ, {"TTT_STATICFORMS_KEY": "sf_envkey"}):
            self.assertEqual(log_submitter._load_api_key(), "sf_envkey")

    def test_missing_key_refuses_to_submit(self):
        import log_submitter
        ok, msg = log_submitter.submit_logs_to_staticforms("n", "e@x.y", "note", b"zip", "a.zip", api_key="")
        self.assertFalse(ok)
        self.assertIn("not configured", msg)


class NetToolsTests(unittest.TestCase):
    def test_parse_wlan_interfaces(self):
        r = net_tools.parse_wlan_interfaces(NETSH_IFACES)
        self.assertEqual(r["Wi-Fi"]["ssid"], "HomeNet")
        self.assertEqual(r["Wi-Fi"]["profile"], "HomeNet")
        self.assertEqual(r["Wi-Fi 2"]["state"], "disconnected")

    def test_parse_scan_strongest_first_and_security(self):
        nets = net_tools.parse_scan(NETSH_SCAN)
        self.assertEqual([n["ssid"] for n in nets], ["HomeNet", "Dtx1-LnServer_1234-7"])
        self.assertEqual(nets[0]["signal"], 95)
        self.assertTrue(nets[0]["secured"])
        self.assertFalse(nets[1]["secured"])

    def test_parse_adapters_orders_ethernet_first_with_ips(self):
        a = net_tools.parse_adapters(PS_JSON)
        self.assertEqual([x["kind"] for x in a], ["ethernet", "wifi"])
        self.assertEqual(a[0]["ips"], ["192.168.1.20/24"])
        self.assertEqual(a[0]["gateway"], "192.168.1.1")
        rows = net_tools.adapter_rows(a)
        self.assertEqual(rows[0]["type"], "Ethernet")

    def test_profile_xml_escapes_and_picks_scheme(self):
        x = net_tools.build_profile_xml('A&B<"', "p<w>&", "WPA2-Personal")
        self.assertIn("A&amp;B&lt;", x)
        self.assertIn("p&lt;w&gt;&amp;", x)
        self.assertIn("WPA2PSK", x)
        self.assertIn("<connectionMode>manual</connectionMode>", x)
        self.assertIn("WPA3SAE", net_tools.build_profile_xml("n", "pw", "WPA3-Personal"))
        self.assertIn("<authentication>open</authentication>", net_tools.build_profile_xml("n", "", "Open"))

    def test_join_secured_without_password_refused(self):
        with mock.patch.object(net_tools, "saved_profiles", return_value=[]):
            ok, msg = net_tools.join_wifi("Secure", "", "WPA2-Personal")
        self.assertFalse(ok)
        self.assertIn("password", msg.lower())

    def test_join_saved_profile_uses_connect_only(self):
        calls = []
        with mock.patch.object(net_tools, "saved_profiles", return_value=["Known"]), \
                mock.patch.object(net_tools, "_run", side_effect=lambda c, timeout=15.0: (calls.append(c) or (0, "ok"))):
            ok, _ = net_tools.join_wifi("Known", "", "WPA2-Personal", "Wi-Fi 2")
        self.assertTrue(ok)
        self.assertEqual(len(calls), 1)
        self.assertIn("name=Known", calls[0])

    def test_autoconnect_command(self):
        with mock.patch.object(net_tools, "_run", return_value=(0, "ok")) as run:
            ok, _ = net_tools.set_autoconnect("HomeNet", False, "Wi-Fi")
        self.assertTrue(ok)
        self.assertIn("connectionmode=manual", run.call_args[0][0])


class ScanDiagnosticsTests(unittest.TestCase):
    def test_location_block_is_explained(self):
        msg = net_tools.explain_empty_scan("Network shell commands need location permission to access WLAN information.", 0)
        self.assertIn("Location", msg)

    def test_empty_scan_returns_problem_text_not_silence(self):
        with mock.patch.object(net_tools, "_run", return_value=(0, "")):
            nets, err = net_tools.scan_wifi("Wi-Fi")
        self.assertEqual(nets, [])
        self.assertTrue(err)

    def test_retries_without_interface_name(self):
        outs = [(1, "The wireless interface name is invalid"), (0, NETSH_SCAN)]
        with mock.patch.object(net_tools, "_run", side_effect=lambda c, timeout=15.0: outs.pop(0)):
            nets, err = net_tools.scan_wifi("Bad Name")
        self.assertEqual(len(nets), 2)
        self.assertEqual(err, "")


class LnwiStatusTests(unittest.TestCase):
    @staticmethod
    def WIFI(ssid, ips):
        return [{"name": "Wi-Fi 2", "kind": "wifi", "ssid": ssid, "signal": "80%", "ips": ips}]

    def test_prefix(self):
        self.assertEqual(net_tools.lnwi_prefix("Dtx1-LnServer_XXXX-7"), "dtx1-lnserver")
        self.assertEqual(net_tools.lnwi_prefix("Dtx1-LnServer_1234-7"), "dtx1-lnserver_1234-7")
        self.assertEqual(net_tools.lnwi_prefix(""), "dtx1-lnserver")

    def test_green_when_joined_and_reachable(self):
        with mock.patch.object(net_tools, "_tcp_reachable", return_value=(True, "reachable")):
            r = net_tools.lnwi_status("Dtx1-LnServer_XXXX-7", "192.168.7.1", 12090,
                                      adapters=self.WIFI("Dtx1-LnServer_1234-7", ["192.168.7.5/24"]))
        self.assertEqual(r["color"], "green")
        self.assertEqual(r["ip"], "192.168.7.5")

    def test_orange_when_joined_but_silent(self):
        with mock.patch.object(net_tools, "_tcp_reachable", return_value=(False, "timed out")):
            r = net_tools.lnwi_status("Dtx1-LnServer_XXXX-7", "192.168.7.1", 12090,
                                      adapters=self.WIFI("Dtx1-LnServer_1234-7", ["192.168.7.5/24"]))
        self.assertEqual(r["color"], "orange")
        self.assertIn("timed out", r["detail"])

    def test_red_when_on_home_network(self):
        r = net_tools.lnwi_status("Dtx1-LnServer_XXXX-7", "192.168.7.1", 12090,
                                  adapters=self.WIFI("HomeNet", ["192.168.1.9/24"]))
        self.assertEqual(r["color"], "red")
        self.assertIn("HomeNet", r["detail"])

    def test_join_attempt_is_logged_without_password(self):
        with mock.patch.object(net_tools, "_join_wifi", return_value=(False, "bad key")), \
                self.assertLogs("totaltraintool", level="INFO") as cm:
            net_tools.join_wifi("Dtx1-LnServer_1234-7", "supersecret", "WPA2-Personal", "Wi-Fi 2")
        text = "\n".join(cm.output)
        self.assertIn("join attempt", text)
        self.assertIn("FAILED", text)
        self.assertNotIn("supersecret", text)


class TrayTests(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(tray_app.classify(None)[0], "red")
        self.assertEqual(tray_app.classify({"l2_ok": False, "l3_ok": True, "roster_ok": True, "l2": "Disabled"})[0], "red")
        self.assertEqual(tray_app.classify({"l2_ok": True, "l3_ok": False, "roster_ok": True})[0], "yellow")
        self.assertEqual(tray_app.classify({"l2_ok": True, "l3_ok": True, "roster_ok": False})[0], "yellow")
        self.assertEqual(tray_app.classify({"l2_ok": True, "l3_ok": True, "roster_ok": True})[0], "green")

    def test_boot_command_has_boot_flag_and_quotes_spaces(self):
        with mock.patch.object(winstart, "launch_command", return_value=["C:/Program Files/T/TotalTrainTool.exe", "--boot"]):
            self.assertEqual(winstart.boot_command(), '"C:/Program Files/T/TotalTrainTool.exe" --boot')

    def test_boot_noop_off_windows(self):
        if os.name != "nt":
            self.assertFalse(winstart.set_boot(True))
            self.assertTrue(winstart.single_instance())


if __name__ == "__main__":
    unittest.main()


class HousekeepingTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        import housekeeping
        self.hk = housekeeping
        self.dir = Path(tempfile.mkdtemp())
        base = 1_700_000_000
        self.specs = [("dcc_stream_20240101.csv", 400, base), ("dcc_alertlog_20240102.csv", 300, base + 10),
                      ("dcc_alerts_20240103_010101.csv", 200, base + 20), ("dcc_stream_20240104.csv", 500, base + 30),
                      ("dcc_session_20240105_000000.csv", 900, base + 40), ("notes.txt", 50, base)]
        for name, size, mt in self.specs:
            f = self.dir / name
            f.write_bytes(b"x" * size)
            os.utime(f, (mt, mt))

    def test_only_managed_files_listed_and_only_limit_files_counted(self):
        rows = self.hk.list_files(self.dir)
        names = [r["name"] for r in rows]
        self.assertNotIn("notes.txt", names)
        self.assertEqual(names[0], "dcc_stream_20240101.csv")               # oldest first
        self.assertEqual(self.hk.csv_usage(rows), 400 + 300 + 200 + 500)    # session export not counted

    def test_plan_trim_takes_oldest_until_under_limit_and_skips_in_use(self):
        open_file = self.dir / "dcc_stream_20240101.csv"
        rows = self.hk.list_files(self.dir, protect=[open_file])
        plan = [r["name"] for r in self.hk.plan_trim(rows, 1000)]
        self.assertEqual(plan, ["dcc_alertlog_20240102.csv", "dcc_alerts_20240103_010101.csv"])
        self.assertEqual(self.hk.plan_trim(rows, 5000), [])

    def test_delete_is_restricted_to_managed_files(self):
        res = self.hk.delete_files(self.dir, ["dcc_alerts_20240103_010101.csv", "notes.txt", "../evil.csv"])
        self.assertEqual([n for n, _ in res["deleted"]], ["dcc_alerts_20240103_010101.csv"])
        self.assertEqual(len(res["failed"]), 2)
        self.assertTrue((self.dir / "notes.txt").exists())

    def test_ai_prompt_and_report_copies_are_listed_deletable_and_not_counted(self):
        for sub, name in (("ai_prompts", "ttt_ai_prompt_20240106_000000_ab12cd34.md"),
                          ("ai_reports", "ttt_analysis_report_20240106_000000.docx")):
            (self.dir / sub).mkdir()
            (self.dir / sub / name).write_bytes(b"y" * 70)
        (self.dir / "ai_reports" / "other.docx").write_bytes(b"z")
        rows = self.hk.list_files(self.dir)
        by = {r["name"]: r for r in rows}
        self.assertEqual(by["ai_prompts/ttt_ai_prompt_20240106_000000_ab12cd34.md"]["kind"], "Gemini prompt copy")
        self.assertEqual(by["ai_reports/ttt_analysis_report_20240106_000000.docx"]["kind"], "Analysis report")
        self.assertNotIn("ai_reports/other.docx", by)
        self.assertEqual(self.hk.csv_usage(rows), 400 + 300 + 200 + 500)          # copies never count
        res = self.hk.delete_files(self.dir, ["ai_prompts/ttt_ai_prompt_20240106_000000_ab12cd34.md",
                                              "ai_reports/other.docx", "ai_reports/../notes.txt"])
        self.assertEqual(len(res["deleted"]), 1)
        self.assertEqual(len(res["failed"]), 2)
        self.assertTrue((self.dir / "notes.txt").exists())

    def test_location_text_shows_full_paths(self):
        txt = self.hk.location_text(self.dir)
        self.assertIn(str(self.dir.resolve()), txt)
        self.assertIn(str(self.dir.resolve() / "ai_prompts"), txt)
        self.assertIn("not created yet", txt)
        (self.dir / "ai_reports").mkdir()
        self.assertEqual(self.hk.location_text(self.dir).count("not created yet"), 1)

    def test_open_folder_creates_missing_folder_and_launches(self):
        seen = []
        orig = self.hk._launch
        self.hk._launch = seen.append
        try:
            target = self.dir / "ai_reports"
            self.assertEqual(self.hk.open_folder(target), "")
        finally:
            self.hk._launch = orig
        self.assertTrue(target.is_dir())
        self.assertEqual(seen, [target.resolve()])

    def test_open_folder_reports_errors(self):
        def boom(_p):
            raise OSError("no file manager")
        orig = self.hk._launch
        self.hk._launch = boom
        try:
            self.assertIn("no file manager", self.hk.open_folder(self.dir))
        finally:
            self.hk._launch = orig

    def test_local_host_detection(self):
        import localclient as ai_settings
        ai_settings._own["addrs"] = {"192.168.1.50"}
        try:
            for h in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1", "192.168.1.50"):
                self.assertTrue(ai_settings.is_local_host(h), h)
            for h in ("192.168.1.77", "10.0.0.5", "", None):
                self.assertFalse(ai_settings.is_local_host(h), h)
        finally:
            ai_settings._own["addrs"] = None

    def test_in_use_file_not_deleted(self):
        p = self.dir / "dcc_stream_20240104.csv"
        res = self.hk.delete_files(self.dir, [p.name], protect=[p])
        self.assertEqual(res["deleted"], [])
        self.assertTrue(p.exists())

    def test_stream_logger_does_not_autotrim_when_limit_set(self):
        import stream_logger
        sl = stream_logger.StreamLogger(lambda: self.dir, lambda: 1)
        sl.auto_trim_fn = lambda: False
        sl._after_open()
        self.assertEqual(len(list(self.dir.glob("dcc_*"))), 5)


class ForminitTests(unittest.TestCase):
    class _Resp:
        def __init__(self, status=200, body='{"success":true,"submission":{"hashId":"abc123"}}'):
            self.status, self._b = status, body.encode()

        def read(self):
            return self._b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def test_request_shape_header_and_fields(self):
        import log_submitter as ls
        cap = {}

        def fake(req, timeout=0):
            cap["req"] = req
            return self._Resp()
        with mock.patch.object(ls.urllib.request, "urlopen", side_effect=fake):
            ok, msg = ls.submit_logs_to_forminit("Dave", "d@example.com", "hi", b"ZIPDATA", "logs.zip",
                                                 ["a.csv"], ["n"], form_id="FORM1", api_key="sk_test")
        self.assertTrue(ok)
        self.assertIn("abc123", msg)
        req = cap["req"]
        self.assertEqual(req.full_url, "https://forminit.com/f/FORM1")
        self.assertEqual(req.get_header("X-api-key"), "sk_test")
        body = req.data
        for needle in (b"fi-sender-fullName", b"fi-sender-email", b"fi-text-message", b'name="fi-file-logs"; filename="logs.zip"', b"ZIPDATA"):
            self.assertIn(needle, body)

    def test_invalid_email_is_omitted(self):
        import log_submitter as ls
        cap = {}
        with mock.patch.object(ls.urllib.request, "urlopen", side_effect=lambda r, timeout=0: cap.setdefault("r", r) and self._Resp()):
            ls.submit_logs_to_forminit("D", "not-an-email", "", b"z", "l.zip", form_id="F", api_key="k")
        self.assertNotIn(b"fi-sender-email", cap["r"].data)

    def test_not_configured(self):
        import log_submitter as ls
        ok, msg = ls.submit_logs_to_forminit("D", "", "", b"z", "l.zip", form_id="", api_key="")
        self.assertFalse(ok)

    def test_fallback_to_staticforms_when_forminit_fails(self):
        import log_submitter as ls
        with mock.patch.object(ls, "FORMINIT_API_KEY", "k"), mock.patch.object(ls, "FORMINIT_FORM_ID", "f"), \
                mock.patch.object(ls, "STATICFORMS_API_KEY", "sf"), \
                mock.patch.object(ls, "submit_logs_to_forminit", return_value=(False, "Forminit HTTP 401")), \
                mock.patch.object(ls, "submit_logs_to_staticforms", return_value=(True, "ok")) as sf:
            ok, msg = ls.submit_logs("D", "", "", b"z", "l.zip")
        self.assertTrue(ok)
        self.assertIn("backup", msg)
        sf.assert_called_once()

    def test_large_zip_not_sent_to_backup(self):
        import log_submitter as ls
        big = b"x" * (ls.MAX_ZIP_BYTES + 1)
        with mock.patch.object(ls, "FORMINIT_API_KEY", "k"), mock.patch.object(ls, "FORMINIT_FORM_ID", "f"), \
                mock.patch.object(ls, "STATICFORMS_API_KEY", "sf"), \
                mock.patch.object(ls, "submit_logs_to_forminit", return_value=(False, "down")), \
                mock.patch.object(ls, "submit_logs_to_staticforms") as sf:
            ok, msg = ls.submit_logs("D", "", "", big, "l.zip")
        self.assertFalse(ok)
        sf.assert_not_called()
