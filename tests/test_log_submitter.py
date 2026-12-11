"""Unit tests for log_submitter (sanitization, zip size capping, and StaticForms POST)."""
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import log_submitter


class _FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class LogSubmitterTests(unittest.TestCase):
    def test_find_recent_capture_and_log_files_empty_and_sorted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self.assertEqual(log_submitter.find_recent_capture_and_log_files(d), [])
            self.assertEqual(log_submitter.find_recent_capture_and_log_files(d / "missing"), [])

            old_f = d / "old.csv"
            new_f = d / "new.json"
            empty_f = d / "empty.csv"
            other_f = d / "ignore.png"
            old_f.write_text("a,b\n1,2\n", encoding="utf-8")
            new_f.write_text('[{"a": 1}]', encoding="utf-8")
            empty_f.write_text("", encoding="utf-8")
            other_f.write_bytes(b"png")
            os.utime(old_f, (1000, 1000))
            os.utime(new_f, (2000, 2000))

            found = log_submitter.find_recent_capture_and_log_files(d)
            self.assertEqual([p.name for p in found], ["new.json", "old.csv"])

    def test_program_log_and_backups_come_first(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for name, mt in (("totaltraintool.log", 100), ("totaltraintool.log.1", 90),
                             ("totaltraintool.log.2", 80), ("big.csv", 5000), ("new.json", 6000)):
                f = d / name
                f.write_text("x\n", encoding="utf-8")
                os.utime(f, (mt, mt))
            (d / "ai_prompts").mkdir()
            (d / "ai_prompts" / "p.md").write_text("x", encoding="utf-8")
            found = [p.name for p in log_submitter.find_recent_capture_and_log_files(d)]
            self.assertEqual(found, ["totaltraintool.log", "totaltraintool.log.1",
                                     "totaltraintool.log.2", "new.json", "big.csv"])

    def test_sanitize_config_redacts_wifi_passwords(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "sniffer_config.json"
            cfg_path.write_text(
                json.dumps({
                    "l2_mode": "direct_usb",
                    "com_port": "COM4",
                    "wifi_password": "my_secret_wifi_pw",
                    "wpa2_key": "digitrax1234",
                    "nested": {"lnwi_password": "abc", "host": "192.168.7.1"},
                }),
                encoding="utf-8",
            )
            raw = log_submitter.load_sanitized_config_bytes(cfg_path)
            parsed = json.loads(raw.decode("utf-8"))
            self.assertEqual(parsed["com_port"], "COM4")
            self.assertEqual(parsed["wifi_password"], "***REDACTED***")
            self.assertEqual(parsed["wpa2_key"], "***REDACTED***")
            self.assertEqual(parsed["nested"]["lnwi_password"], "***REDACTED***")
            self.assertEqual(parsed["nested"]["host"], "192.168.7.1")

    def test_build_submission_zip_trims_to_max_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            big_csv = d / "dcc_stream_20261130.csv"
            # Generate incompressible-ish rows so zip exceeds a small 8 KB cap
            rows = ["timestamp,layer,event_type,address,summary,raw_hex,is_alert\n"]
            for i in range(1500):
                rows.append(f"09:00:{i:04d},L2,SPEED,{i},Msg {os.urandom(12).hex()},A0 01 {i % 99:02X},False\n")
            big_csv.write_text("".join(rows), encoding="utf-8")

            cap = 8 * 1024
            zip_bytes, included, notes = log_submitter.build_submission_zip(
                [big_csv], config_path=None, fallback_cfg={"l2_mode": "simulator"}, max_bytes=cap
            )
            self.assertLessEqual(len(zip_bytes), cap)
            self.assertTrue(any("trimmed" in x for x in included))
            self.assertTrue(any("Trimmed" in n for n in notes))

            with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                names = set(zf.namelist())
                self.assertIn("sniffer_config.json", names)
                self.assertIn("dcc_stream_20261130.csv", names)
                csv_text = zf.read("dcc_stream_20261130.csv").decode("utf-8")
                self.assertTrue(csv_text.startswith("timestamp,layer,event_type"))
                self.assertIn("TRIMMED TO FIT", csv_text)

    def test_submit_logs_to_staticforms_multipart(self) -> None:
        captured = {}

        def fake_urlopen(req, timeout=30.0):
            captured["url"] = req.full_url
            captured["content_type"] = req.get_header("Content-type")
            captured["body"] = req.data
            return _FakeResponse(200, b'{"success": true}')

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            ok, msg = log_submitter.submit_logs_to_staticforms(
                name="Alice",
                email="alice@example.com",
                note="Loco 3 stalled",
                zip_bytes=b"PK\x03\x04dummyzip",
                zip_filename="logs.zip",
                included_files=["dcc_session.csv"],
                api_key="test-key",                  # the real key lives in _secrets.py, which only the release build has
            )
        self.assertTrue(ok)
        self.assertIn("successfully", msg)
        self.assertEqual(captured["url"], log_submitter.STATICFORMS_URL)
        self.assertIn("multipart/form-data; boundary=", captured["content_type"])
        self.assertIn(b'name="apiKey"', captured["body"])
        self.assertIn(log_submitter.STATICFORMS_API_KEY.encode("utf-8"), captured["body"])
        self.assertIn(b'name="subject"', captured["body"])
        self.assertIn(b"mr mass submission", captured["body"])
        self.assertIn(b'filename="logs.zip"', captured["body"])
        self.assertIn(b"Loco 3 stalled", captured["body"])

    def test_check_connectivity_detects_internet_and_withrottle(self) -> None:
        class _DummySock:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_connect(addr, timeout=2.0):
            host, _port = addr
            if host == "192.168.7.1":
                return _DummySock()
            raise OSError("Network unreachable")

        with patch("socket.create_connection", side_effect=fake_connect):
            internet_ok, lnwi_ok = log_submitter.check_connectivity()
        self.assertFalse(internet_ok)
        self.assertTrue(lnwi_ok)

        def fake_connect_internet(addr, timeout=2.0):
            host, _port = addr
            if host == log_submitter.STATICFORMS_HOST:
                return _DummySock()
            raise OSError("No LNWI")

        with patch("socket.create_connection", side_effect=fake_connect_internet):
            internet_ok2, lnwi_ok2 = log_submitter.check_connectivity()
        self.assertTrue(internet_ok2)
        self.assertFalse(lnwi_ok2)

    def test_program_logger_writes_startup_and_submit_snapshot(self) -> None:
        import logging
        from types import SimpleNamespace

        logger = logging.getLogger("totaltraintool")
        old_handlers = list(logger.handlers)
        for h in old_handlers:
            logger.removeHandler(h)

        try:
            with tempfile.TemporaryDirectory() as td:
                d = Path(td)
                cfg = SimpleNamespace(
                    l2_mode="simulator",
                    l3_enabled=True,
                    withrottle_host="192.168.7.1",
                    withrottle_port=12090,
                    log_level="verbose",
                    continuous_logging=True,
                    auto_export_on_reset=True,
                    max_log_file_mb=10.0,
                    max_log_messages=2000,
                    log_dir=str(d),
                )
                log_submitter.init_program_logger(d)
                log_submitter.log_program_event(
                    "PROGRAM START", cfg, "Simulator", {"status": "Disabled"}, 0, 0
                )
                log_submitter.log_program_event(
                    "USER SUBMIT LOGS", cfg, "Connected (Simulator Mode)", {"status": "Connected"}, 42, 1
                )

                log_file = d / log_submitter.PROGRAM_LOG_FILENAME
                self.assertTrue(log_file.exists())
                text = log_file.read_text(encoding="utf-8")
                self.assertIn("PROGRAM START", text)
                self.assertIn("USER SUBMIT LOGS", text)
                self.assertIn("App Version (GitHub Tag): v", text)
                self.assertIn("OS / Windows Version:", text)
                self.assertIn("Layer 2 Mode: simulator", text)
                self.assertIn("Layer 3 Enabled: True | Status: Connected", text)
                self.assertIn("Logging Config: level=verbose", text)

                for h in list(logger.handlers):
                    h.close()
                    logger.removeHandler(h)
        finally:
            for h in old_handlers:
                logger.addHandler(h)


if __name__ == "__main__":
    unittest.main()
