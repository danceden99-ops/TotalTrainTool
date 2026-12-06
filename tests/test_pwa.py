"""Tests for the PWA support module (no NiceGUI / FastAPI needed)."""
import json
import struct
import sys
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pwa


def decode(png: bytes):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    pos, ihdr, idat = 8, None, b""
    while pos < len(png):
        n = struct.unpack(">I", png[pos:pos + 4])[0]
        tag, data = png[pos + 4:pos + 8], png[pos + 8:pos + 8 + n]
        assert struct.unpack(">I", png[pos + 8 + n:pos + 12 + n])[0] == zlib.crc32(tag + data) & 0xFFFFFFFF
        if tag == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", data)
        elif tag == b"IDAT":
            idat += data
        pos += 12 + n
    return ihdr, zlib.decompress(idat)


class PwaTests(unittest.TestCase):
    def test_icons_are_valid_pngs_of_the_right_size(self):
        for name, size in pwa.ICON_FILES.items():
            (w, h, depth, ctype, *_), raw = decode(pwa.icon_bytes(name))
            self.assertEqual((w, h, depth, ctype), (size, size, 8, 2), name)
            self.assertEqual(len(raw), (3 * size + 1) * size)

    def test_icon_content_is_the_designed_picture(self):
        (_, _, *_), raw = decode(pwa.icon_bytes("icon-192.png"))
        stride = 3 * 192 + 1

        def px(x, y):
            o = y * stride + 1 + 3 * x
            return tuple(raw[o:o + 3])

        self.assertEqual(px(2, 2), pwa.BG)                      # background corner
        self.assertEqual(px(96, 34), pwa.LED_CORE)              # lamp core at (256,92) in 512 space

    def test_icons_are_cached(self):
        self.assertIs(pwa.icon_bytes("icon-512.png"), pwa.icon_bytes("icon-512.png"))

    def test_manifest(self):
        m = json.loads(json.dumps(pwa.MANIFEST))
        self.assertEqual(m["display"], "standalone")
        self.assertEqual(m["start_url"], "/")
        for icon in m["icons"]:
            self.assertIn(icon["src"].lstrip("/"), pwa.ICON_FILES)

    def test_head_html_has_the_ios_essentials(self):
        h = pwa.HEAD_HTML
        for needle in ("apple-mobile-web-app-capable", "apple-touch-icon", "rel=\"manifest\"", "viewport-fit=cover",
                       "tt-compact", "ttSetLayout", "ttGetLayout", "tt-touch", "ttSetTouch", "ttToggleTouch", "maxTouchPoints", "AudioContext", "env(safe-area-inset"):
            self.assertIn(needle, h)

    def test_routes_registered(self):
        class FakeApp:
            def __init__(self):
                self.paths = []

            def get(self, path):
                def deco(fn):
                    self.paths.append(path)
                    return fn
                return deco
        try:
            import fastapi  # noqa: F401
        except ImportError:
            self.skipTest("fastapi not installed in this environment")
        a = FakeApp()
        pwa.register_routes(a)
        self.assertIn("/manifest.webmanifest", a.paths)
        self.assertIn("/apple-touch-icon.png", a.paths)


if __name__ == "__main__":
    unittest.main()
