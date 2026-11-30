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


if __name__ == "__main__":
    unittest.main()
