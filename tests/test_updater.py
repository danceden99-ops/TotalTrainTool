"""Unit tests for updater (version parsing, GitHub release fetching, PE download check, restart helper)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import updater


class _FakeHttpResp:
    def __init__(self, payload: bytes, headers=None) -> None:
        self._payload = payload
        self._pos = 0
        self.headers = headers or {"Content-Length": str(len(payload))}

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            out = self._payload[self._pos :]
            self._pos = len(self._payload)
            return out
        out = self._payload[self._pos : self._pos + n]
        self._pos += len(out)
        return out

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class UpdaterTests(unittest.TestCase):
    def test_parse_and_compare_versions(self) -> None:
        self.assertEqual(updater.parse_version("v3.1.1"), (3, 1, 1))
        self.assertEqual(updater.parse_version("3.2.0"), (3, 2, 0))
        self.assertTrue(updater.is_newer_version("v3.1.2", "3.1.1"))
        self.assertTrue(updater.is_newer_version("v3.2.0", "3.1.9"))
        self.assertFalse(updater.is_newer_version("v3.1.1", "3.1.1"))
        self.assertFalse(updater.is_newer_version("v3.0.9", "3.1.1"))

    def test_fetch_github_releases_filters_drafts_and_flags_newer(self) -> None:
        sample = [
            {
                "tag_name": "v3.2.0",
                "name": "v3.2.0",
                "published_at": "2026-12-09T10:00:00Z",
                "body": "New release",
                "draft": False,
                "prerelease": False,
                "assets": [
                    {"name": "Guide.pdf", "browser_download_url": "https://x/guide.pdf", "size": 100},
                    {"name": "TotalTrainTool.exe", "browser_download_url": "https://x/ttt.exe", "size": 5000000},
                ],
            },
            {
                "tag_name": "v3.2.1-draft",
                "draft": True,
                "assets": [],
            },
            {
                "tag_name": "v3.1.1",
                "name": "v3.1.1",
                "published_at": "2026-12-06T10:00:00Z",
                "body": "Current",
                "draft": False,
                "prerelease": False,
                "assets": [
                    {"name": "TotalTrainTool.exe", "browser_download_url": "https://x/old.exe", "size": 4000000},
                ],
            },
        ]
        raw = json.dumps(sample).encode("utf-8")
        with patch("urllib.request.urlopen", return_value=_FakeHttpResp(raw)):
            rels = updater.fetch_github_releases(current_version="3.1.1")

        self.assertEqual([r["tag_name"] for r in rels], ["v3.2.0", "v3.1.1"])
        self.assertTrue(rels[0]["is_newer"])
        self.assertFalse(rels[0]["is_current"])
        self.assertEqual(rels[0]["asset_url"], "https://x/ttt.exe")
        self.assertTrue(rels[1]["is_current"])
        self.assertFalse(rels[1]["is_newer"])

    def test_download_release_exe_validates_mz_header(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "TotalTrainTool.exe.new"
            with patch("urllib.request.urlopen", return_value=_FakeHttpResp(b"MZ\x90\x00dummy_pe")):
                out = updater.download_release_exe("https://x/ttt.exe", dest)
            self.assertEqual(out, dest)
            self.assertTrue(dest.exists())

            bad_dest = Path(td) / "bad.exe"
            with patch("urllib.request.urlopen", return_value=_FakeHttpResp(b"<html>not an exe</html>")):
                with self.assertRaises(ValueError):
                    updater.download_release_exe("https://x/bad.exe", bad_dest)
            self.assertFalse(bad_dest.exists())
            self.assertFalse(bad_dest.with_name("bad.exe.part").exists())

    def test_launch_self_update_and_restart_spawns_batch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cur = Path(td) / "TotalTrainTool.exe"
            new = Path(td) / "TotalTrainTool.exe.new"
            cur.write_bytes(b"MZold")
            new.write_bytes(b"MZnew")

            with patch("subprocess.Popen", return_value=type("P", (), {"pid": 9999})()) as mock_popen:
                ok, msg = updater.launch_self_update_and_restart(new, current_exe_path=cur, pid=12345)
            self.assertTrue(ok)
            self.assertIn("TotalTrainTool.exe", msg)
            mock_popen.assert_called_once()
            bat_arg = mock_popen.call_args[0][0][2]
            bat_path = Path(bat_arg)
            self.assertTrue(bat_path.exists())
            script = bat_path.read_text(encoding="utf-8")
            self.assertIn("set PID=12345", script)
            self.assertIn("set LOG_FILE=", script)
            self.assertIn("ping -n 2 127.0.0.1", script)
            self.assertIn(":moveloop", script)
            self.assertIn("move /Y", script)
            self.assertIn('start "" /D', script)
            bat_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
