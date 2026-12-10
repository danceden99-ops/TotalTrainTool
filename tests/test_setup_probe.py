"""Unit tests for setup_probe (passive hardware/TCP/roster probing & directory browser)."""
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import setup_probe


class SetupProbeTests(unittest.TestCase):
    def test_probe_tcp_reachable_and_unreachable(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            ok, msg = setup_probe.probe_tcp("127.0.0.1", port, timeout=0.5)
            self.assertTrue(ok)
            self.assertEqual(msg, "Reachable")
        finally:
            srv.close()

        ok2, _ = setup_probe.probe_tcp("127.0.0.1", port, timeout=0.3)
        self.assertFalse(ok2)

    def test_probe_com_ports_sorts_usb_first_and_marks_in_use(self) -> None:
        fake_ports = [
            SimpleNamespace(device="COM1", description="Communications Port", manufacturer="", product="", vid=None, hwid="ACPI\\PNP0501"),
            SimpleNamespace(device="COM5", description="Digitrax USB Serial", manufacturer="Digitrax", product="PR4", vid=0x04D8, hwid="USB VID:PID=04D8:FF7E"),
        ]

        fake_serial = SimpleNamespace(
            Serial=lambda port, **kwargs: (_ for _ in ()).throw(PermissionError("Access is denied"))
            if port == "COM1"
            else SimpleNamespace(close=lambda: None),
            tools=SimpleNamespace(list_ports=SimpleNamespace(comports=lambda: fake_ports)),
        )

        with patch.dict(sys.modules, {"serial": fake_serial, "serial.tools": fake_serial.tools, "serial.tools.list_ports": fake_serial.tools.list_ports}):
            res = setup_probe.probe_com_ports(check_open=True)

        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["device"], "COM5")
        self.assertTrue(res[0]["is_digitrax"])
        self.assertTrue(res[0]["accessible"])
        self.assertIn("Digitrax", res[0]["status"])
        self.assertEqual(res[1]["device"], "COM1")
        self.assertFalse(res[1]["is_digitrax"])
        self.assertFalse(res[1]["accessible"])
        self.assertIn("Standard", res[1]["status"])

    def test_probe_loconet_over_tcp_verifies_banner_and_rejects_lm_studio(self) -> None:
        import threading

        # 1. Real LocoNetOverTcp greeting
        srv1 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv1.bind(("127.0.0.1", 0))
        srv1.listen(1)
        p1 = srv1.getsockname()[1]

        def serve_jmri():
            conn, _ = srv1.accept()
            conn.sendall(b"VERSION JMRI LocoNetOverTcp Server 1.0\r\n")
            conn.close()

        t1 = threading.Thread(target=serve_jmri, daemon=True)
        t1.start()
        try:
            ok, msg = setup_probe.probe_loconet_over_tcp("127.0.0.1", p1, timeout=0.8)
            self.assertTrue(ok)
            self.assertIn("Verified JMRI LocoNetOverTcp", msg)
        finally:
            srv1.close()

        # 2. Silent HTTP server (like LM Studio / Ollama on 1234)
        srv2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv2.bind(("127.0.0.1", 0))
        srv2.listen(1)
        p2 = srv2.getsockname()[1]

        def serve_silent():
            conn, _ = srv2.accept()
            import time
            time.sleep(0.9)
            conn.close()

        t2 = threading.Thread(target=serve_silent, daemon=True)
        t2.start()
        try:
            ok2, msg2 = setup_probe.probe_loconet_over_tcp("127.0.0.1", p2, timeout=0.5)
            self.assertFalse(ok2)
            self.assertIn("LM Studio", msg2)
        finally:
            srv2.close()

    def test_probe_jmri_web_roster(self) -> None:
        with patch("setup_probe.fetch_json_roster", return_value=[{"name": "Loco 1"}, {"name": "Loco 2"}]):
            ok, cnt, msg = setup_probe.probe_jmri_web_roster()
        self.assertTrue(ok)
        self.assertEqual(cnt, 2)
        self.assertIn("2 locos", msg)

        with patch("setup_probe.fetch_json_roster", side_effect=OSError("Connection refused")):
            ok2, cnt2, _ = setup_probe.probe_jmri_web_roster()
        self.assertFalse(ok2)
        self.assertEqual(cnt2, 0)

    def test_list_directory_entries_filters_roster_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "sub").mkdir()
            (d / "roster.xml").write_text("<roster/>", encoding="utf-8")
            (d / "export.roster").write_bytes(b"zip")
            (d / "notes.txt").write_text("ignore me", encoding="utf-8")

            target, entries = setup_probe.list_directory_entries(str(d))
            self.assertEqual(target, d)
            names = [e["name"] for e in entries]
            self.assertIn("sub", names)
            self.assertIn("roster.xml", names)
            self.assertIn("export.roster", names)
            self.assertNotIn("notes.txt", names)

    def test_probe_wifi_networks_prioritizes_lnwi_and_detects_single_uplink(self) -> None:
        net_out = "SSID 1 : HomeWiFi\nSSID 2 : Dtx1-LnServer_1234-7\n"
        wlan_if_out = "    Name                   : Wi-Fi\n    SSID                   : HomeWiFi\n"
        all_if_out = "Enabled        Disconnected   Dedicated        Ethernet\nEnabled        Connected      Dedicated        Wi-Fi\n"

        def fake_check_output(cmd, **kwargs):
            if cmd[:3] == ["netsh", "wlan", "show"] and cmd[3] == "networks":
                return net_out
            if cmd[:3] == ["netsh", "wlan", "show"] and cmd[3] == "interfaces":
                return wlan_if_out
            return all_if_out

        with patch("subprocess.check_output", side_effect=fake_check_output):
            info = setup_probe.probe_wifi_networks()

        self.assertEqual(info["ssids"], ["Dtx1-LnServer_1234-7", "HomeWiFi"])
        self.assertEqual(info["current_ssid"], "HomeWiFi")
        self.assertEqual(info["wifi_interfaces"], 1)
        self.assertFalse(info["ethernet_connected"])
        self.assertFalse(info["has_multiple_uplinks"])

    def test_firewall_rule_check_and_add(self) -> None:
        with patch("subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")):
            self.assertTrue(setup_probe.check_firewall_rule_exists())

        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[0] == "netsh":
                # First check: missing (1); after Start-Process RunAs: present (0)
                rc = 1 if len(calls) == 1 else 0
                return SimpleNamespace(returncode=rc, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("subprocess.run", side_effect=fake_run):
            ok, msg = setup_probe.add_firewall_rule(8080)
        self.assertTrue(ok)
        self.assertIn("8080", msg)
        self.assertTrue(any(c[0] == "powershell" and "-Verb RunAs" in " ".join(c) for c in calls))


def _serve_once(payload: bytes, hold: float = 0.0):
    """Tiny one-shot TCP server on a free port. Sends payload (if any) on connect, then waits `hold` seconds."""
    import threading
    import time
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def run() -> None:
        try:
            conn, _ = srv.accept()
            if payload:
                conn.sendall(payload)
            time.sleep(hold)
            conn.close()
        except Exception:
            pass
        finally:
            srv.close()

    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1]


class WiThrottleProbeTests(unittest.TestCase):
    def test_classify_banner(self) -> None:
        self.assertTrue(setup_probe.classify_withrottle_banner(["VN2.0", "HTJMRI"]))
        self.assertTrue(setup_probe.classify_withrottle_banner(["", "*10"]))
        self.assertFalse(setup_probe.classify_withrottle_banner(["HTTP/1.1 400 Bad Request"]))
        self.assertFalse(setup_probe.classify_withrottle_banner(["SSH-2.0-OpenSSH"]))
        self.assertFalse(setup_probe.classify_withrottle_banner(["HTTP/1.0 200 OK"]))
        self.assertFalse(setup_probe.classify_withrottle_banner(["VERSION 1"]))
        self.assertFalse(setup_probe.classify_withrottle_banner([]))

    def test_verified_withrottle_server(self) -> None:
        port = _serve_once(b"VN2.0\r\nHTJMRI\r\n*10\r\n", hold=0.5)
        r = setup_probe.probe_withrottle("127.0.0.1", port, banner_wait=1.0)
        self.assertTrue(r["ok"])
        self.assertTrue(r["listening"])

    def test_other_service_is_not_verified(self) -> None:
        port = _serve_once(b"SSH-2.0-OpenSSH_9.0\r\n", hold=0.5)
        r = setup_probe.probe_withrottle("127.0.0.1", port, banner_wait=1.0)
        self.assertFalse(r["ok"])
        self.assertTrue(r["listening"])

    def test_silent_listener_is_not_verified(self) -> None:
        port = _serve_once(b"", hold=1.0)
        r = setup_probe.probe_withrottle("127.0.0.1", port, banner_wait=0.3)
        self.assertFalse(r["ok"])
        self.assertTrue(r["listening"])
        self.assertIn("no WiThrottle greeting", r["msg"])

    def test_closed_at_once_mentions_limit(self) -> None:
        port = _serve_once(b"", hold=0.0)
        r = setup_probe.probe_withrottle("127.0.0.1", port, banner_wait=1.0)
        self.assertFalse(r["ok"])
        self.assertTrue(r["listening"])
        self.assertIn("4-device limit", r["msg"])

    def test_nothing_listening(self) -> None:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        r = setup_probe.probe_withrottle("127.0.0.1", port, connect_timeout=0.3)
        self.assertEqual((r["ok"], r["listening"]), (False, False))

    def test_empty_web_roster_is_flagged(self) -> None:
        with patch.object(setup_probe, "fetch_json_roster", return_value=[]):
            ok, count, msg = setup_probe.probe_jmri_web_roster()
        self.assertEqual((ok, count), (True, 0))
        self.assertIn("EMPTY", msg)
        with patch.object(setup_probe, "fetch_json_roster", return_value=[{}, {}]):
            ok, count, msg = setup_probe.probe_jmri_web_roster()
        self.assertEqual((ok, count, msg), (True, 2, "Reachable (2 locos)"))

    def test_log_summary_web_states(self) -> None:
        base = {"com_ports": [], "roster_paths": []}
        self.assertIn("jmri_web=reachable-empty", setup_probe.probe_log_summary({**base, "web_roster": {"ok": True, "count": 0}}))
        self.assertIn("jmri_web=reachable ", setup_probe.probe_log_summary({**base, "web_roster": {"ok": True, "count": 3}}))
        self.assertIn("jmri_web=not-found", setup_probe.probe_log_summary({**base, "web_roster": {"ok": False}}))

    def test_log_summary_is_privacy_safe(self) -> None:
        res = {
            "com_ports": [{"device": "COM5", "is_digitrax": True, "accessible": True}],
            "jmri_tcp": {"ok": False}, "lnwi": {"ok": False, "listening": False},
            "jmri_wt": {"ok": True, "listening": True},
            "roster_paths": [r"C:\\Users\\someone\\JMRI"], "web_roster": {"ok": False, "msg": "http://secret"},
            "wifi": {"ssids": ["HomeWiFi"], "current_ssid": "HomeWiFi"}, "firewall_8080": True,
        }
        line = setup_probe.probe_log_summary(res)
        for text in ("COM5", "someone", "HomeWiFi", "secret"):
            self.assertNotIn(text, line)
        self.assertIn("jmri_withrottle=verified", line)
        self.assertIn("lnwi=not-found", line)
        self.assertIn("local_files=1", line)


class ProbeAllDefaultPortTests(unittest.TestCase):
    """probe_all tries the port JMRI's files name, then JMRI's default, so a misread file cannot hide a server."""

    def run_probe_all(self, ports, answering):
        import jmri_info
        info = jmri_info.JmriInfo(installed=True, profile_found=True)
        info.ports = dict(ports)

        def l2(host, port, timeout=0.8):
            return (True, "Verified") if ("l2", port) in answering else (False, "Not listening")

        def wt(host, port=12090, **kw):
            if host == "127.0.0.1" and ("l3", port) in answering:
                return {"ok": True, "listening": True, "msg": "Verified WiThrottle server"}
            return {"ok": False, "listening": False, "msg": "Not listening"}

        def web(url, timeout=1.0):
            port = int(url.split(":")[2].split("/")[0])
            return (True, 2, "Reachable (2 locos)") if ("web", port) in answering else (False, 0, "refused")

        with patch.object(jmri_info, "scan", return_value=info), \
             patch.object(setup_probe, "probe_com_ports", return_value=[]), \
             patch.object(setup_probe, "probe_loconet_over_tcp", side_effect=l2), \
             patch.object(setup_probe, "probe_withrottle", side_effect=wt), \
             patch.object(setup_probe, "probe_jmri_web_roster", side_effect=web), \
             patch.object(setup_probe, "autodetect_roster_paths", return_value=[]), \
             patch.object(setup_probe, "probe_wifi_networks", return_value={}), \
             patch.object(setup_probe, "check_firewall_rule_exists", return_value=False):
            return setup_probe.probe_all()

    def test_default_ports_are_found_when_files_name_other_ports(self) -> None:
        res = self.run_probe_all({"loconet_tcp": 1300, "withrottle": 12300, "web": 12380},
                                 {("l2", 1234), ("l3", 12090), ("web", 12080)})
        self.assertTrue(res["jmri_tcp"]["ok"] and res["jmri_wt"]["ok"] and res["web_roster"]["ok"])
        self.assertEqual((res["jmri_tcp"]["port"], res["jmri_wt"]["port"], res["web_roster"]["port"]), (1234, 12090, 12080))
        self.assertTrue(res["web_roster"]["url"].endswith(":12080/json/roster"))

    def test_configured_port_wins_when_it_answers(self) -> None:
        res = self.run_probe_all({"loconet_tcp": 1300, "withrottle": 12300, "web": 12380},
                                 {("l2", 1300), ("l2", 1234), ("l3", 12300), ("web", 12380)})
        self.assertEqual((res["jmri_tcp"]["port"], res["jmri_wt"]["port"], res["web_roster"]["port"]), (1300, 12300, 12380))

    def test_nothing_answering_reports_the_configured_ports(self) -> None:
        res = self.run_probe_all({"loconet_tcp": 1300, "withrottle": 12300, "web": 12380}, set())
        self.assertFalse(res["jmri_tcp"]["ok"] or res["jmri_wt"]["ok"] or res["web_roster"]["ok"])
        self.assertEqual((res["jmri_tcp"]["port"], res["jmri_wt"]["port"], res["web_roster"]["port"]), (1300, 12300, 12380))

    def test_default_ports_probed_once_when_files_agree(self) -> None:
        import setup_probe as sp
        self.assertEqual(sp._ports_to_try(1234, 1234), [1234])
        self.assertEqual(sp._ports_to_try(1300, 1234), [1300, 1234])


class ScanSpeedTests(unittest.TestCase):
    """The first real log showed a 14 s scan: four COM ports opened one by one (10 s) and the network probes in a row."""

    def test_a_slow_com_port_cannot_hold_up_the_scan(self) -> None:
        import threading
        import time
        release = threading.Event()
        fake_ports = [
            SimpleNamespace(device="COM9", description="Bluetooth link", manufacturer="", product="", vid=None, hwid="BTHENUM"),
            SimpleNamespace(device="COM5", description="Digitrax USB Serial", manufacturer="Digitrax", product="PR4", vid=0x04D8, hwid="USB VID:PID=04D8"),
        ]

        def opener(port, **kw):
            if port == "COM9":
                release.wait(1.5)                                   # a virtual port that takes its time
            return SimpleNamespace(close=lambda: None)

        fake_serial = SimpleNamespace(Serial=opener,
                                      tools=SimpleNamespace(list_ports=SimpleNamespace(comports=lambda: fake_ports)))
        mods = {"serial": fake_serial, "serial.tools": fake_serial.tools, "serial.tools.list_ports": fake_serial.tools.list_ports}
        with patch.dict(sys.modules, mods), patch.object(setup_probe, "COM_OPEN_TIMEOUT", 0.3):
            t0 = time.monotonic()
            res = setup_probe.probe_com_ports(check_open=True)
            took = time.monotonic() - t0
        release.set()
        self.assertLess(took, 1.0)
        by = {r["device"]: r for r in res}
        self.assertTrue(by["COM5"]["accessible"] and not by["COM5"]["timed_out"])
        self.assertTrue(by["COM9"]["timed_out"] and not by["COM9"]["accessible"])
        self.assertGreaterEqual(by["COM9"]["open_ms"], 250)
        self.assertEqual(res[0]["device"], "COM5")                  # Digitrax still sorts first

    def test_a_timed_out_digitrax_port_is_not_offered_as_available(self) -> None:
        import threading
        release = threading.Event()
        fake_ports = [SimpleNamespace(device="COM5", description="Digitrax USB Serial", manufacturer="Digitrax", product="PR4",
                                      vid=0x04D8, hwid="USB VID:PID=04D8")]
        fake_serial = SimpleNamespace(Serial=lambda port, **kw: (release.wait(1.0), SimpleNamespace(close=lambda: None))[1],
                                      tools=SimpleNamespace(list_ports=SimpleNamespace(comports=lambda: fake_ports)))
        mods = {"serial": fake_serial, "serial.tools": fake_serial.tools, "serial.tools.list_ports": fake_serial.tools.list_ports}
        with patch.dict(sys.modules, mods), patch.object(setup_probe, "COM_OPEN_TIMEOUT", 0.2):
            res = setup_probe.probe_com_ports(check_open=True)
        release.set()
        self.assertFalse(res[0]["accessible"])
        self.assertIn("Did not respond", res[0]["status"])

    def test_probe_all_runs_the_independent_probes_together(self) -> None:
        import time
        import jmri_info

        def slow(value):
            def f(*a, **k):
                time.sleep(0.4)
                return value
            return f

        info = jmri_info.JmriInfo(installed=True, profile_found=True)
        with patch.object(jmri_info, "scan", return_value=info), \
             patch.object(setup_probe, "probe_com_ports", slow([])), \
             patch.object(setup_probe, "probe_loconet_over_tcp", slow((False, "Not listening"))), \
             patch.object(setup_probe, "probe_withrottle", slow({"ok": False, "listening": False, "msg": "Not listening"})), \
             patch.object(setup_probe, "probe_jmri_web_roster", slow((False, 0, "refused"))), \
             patch.object(setup_probe, "autodetect_roster_paths", slow([])), \
             patch.object(setup_probe, "probe_wifi_networks", slow({})), \
             patch.object(setup_probe, "check_firewall_rule_exists", slow(False)):
            t0 = time.monotonic()
            res = setup_probe.probe_all()
            took = time.monotonic() - t0
        self.assertLess(took, 1.3)                                  # one after another it would be over 3 s
        for key in ("jmri_files", "com", "l2_tcp", "l3_jmri", "web_roster", "lnwi", "roster_files", "wifi", "firewall",
                    "probes_total"):
            self.assertIn(key, res["timings"])
        self.assertLess(res["timings"]["probes_total"], 1300)
        self.assertEqual(res["jmri_wt"]["port"], 12090)             # shapes the wizard reads are unchanged
        self.assertEqual(res["web_roster"]["url"], "http://127.0.0.1:12080/json/roster")


if __name__ == "__main__":
    unittest.main()
