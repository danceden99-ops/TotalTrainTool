"""PWA-style support for iPhone / iPad over plain HTTP on the home LAN.

What this gives (no HTTPS needed): a home-screen icon, full-screen launch, correct colours and safe areas,
a compact (phone/tablet) layout switch, and iOS audio unlock. What it cannot give over HTTP: service workers,
push notifications, offline mode, or a screen wake lock (all need HTTPS).

Icons are drawn here with the standard library only, so no image files need shipping (the .exe build stays a
single file) and nothing here ever touches the layout.
"""
import struct
import zlib
from typing import Dict

THEME = "#0f172a"
BG = (15, 23, 42)           # slate-900
RAIL = (226, 232, 240)      # slate-200
TIE = (100, 116, 139)       # slate-500
LED = (34, 197, 94)         # green-500
LED_GLOW = (22, 101, 52)
LED_CORE = (187, 247, 208)

MANIFEST = {
    "name": "TotalTrainTool",
    "short_name": "TrainTool",
    "description": "Passive DCC / LocoNet operating-board monitor",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "any",
    "background_color": THEME,
    "theme_color": THEME,
    "icons": [
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
    ],
}

ICON_FILES: Dict[str, int] = {"apple-touch-icon.png": 180, "icon-192.png": 192, "icon-512.png": 512}


# ------------------------------------------------------------------ icon rendering (stdlib only)
def _png(width: int, height: int, rows) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + bytes(r) for r in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def render_icon(size: int) -> bytes:
    """A track in perspective ending in a green signal lamp, drawn at 2x and averaged down (anti-aliased)."""
    ss = 2
    w = size * ss
    k = w / 512.0
    rows = [bytearray(bytes(BG) * w) for _ in range(w)]

    def span(y: int, x0: float, x1: float, colour) -> None:
        a, b = max(0, int(round(x0))), min(w, int(round(x1)))
        if 0 <= y < w and b > a:
            rows[y][3 * a:3 * b] = bytes(colour) * (b - a)

    def disc(cx: float, cy: float, r: float, colour) -> None:
        for y in range(int((cy - r) * k), int((cy + r) * k) + 1):
            dy = y / k - cy
            if abs(dy) <= r:
                dx = (r * r - dy * dy) ** 0.5
                span(y, (cx - dx) * k, (cx + dx) * k, colour)

    top, bottom = 130.0, 500.0
    for y in range(int(top * k), min(w, int(bottom * k)) + 1):
        t = (y / k - top) / (bottom - top)
        half, thick = 18 + 150 * t, 3 + 12 * t
        for sign in (-1, 1):
            cx = (256 + sign * half) * k
            span(y, cx - thick * k, cx + thick * k, RAIL)
    for i in range(1, 9):                       # sleepers, spaced further apart toward the viewer
        t = (i / 8.0) ** 1.7
        yc, h = (top + (bottom - top) * t) * k, (2 + 7 * t) * k
        half = 18 + 150 * t + 3 + 12 * t + 12 * t
        for y in range(int(yc - h), int(yc + h) + 1):
            span(y, (256 - half) * k, (256 + half) * k, TIE)
    disc(256, 92, 50, LED_GLOW)
    disc(256, 92, 36, LED)
    disc(256, 92, 14, LED_CORE)

    out = []
    for y in range(size):
        r1, r2 = rows[2 * y], rows[2 * y + 1]
        line = bytearray(3 * size)
        for c in range(3):
            a1, a2 = r1[c::3], r2[c::3]
            line[c::3] = bytes((a1[2 * x] + a1[2 * x + 1] + a2[2 * x] + a2[2 * x + 1]) >> 2 for x in range(size))
        out.append(line)
    return _png(size, size, out)


_cache: Dict[str, bytes] = {}


def icon_bytes(name: str) -> bytes:
    if name not in _cache:
        _cache[name] = render_icon(ICON_FILES[name])
    return _cache[name]


# ------------------------------------------------------------------ page <head> additions
HEAD_HTML = """
<link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" type="image/png" href="/icon-192.png">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="TrainTool">
<meta name="apple-mobile-web-app-status-bar-style" content="black">
<meta name="theme-color" content="#0f172a">
<meta name="format-detection" content="telephone=no">
<style>
  html, body { background: #0f172a; overscroll-behavior-y: none; -webkit-text-size-adjust: 100%; }
  .q-btn, .q-tab, .cursor-pointer { touch-action: manipulation; -webkit-tap-highlight-color: transparent; }
  .q-header { padding-left: env(safe-area-inset-left); padding-right: env(safe-area-inset-right); }
  .q-footer { padding-bottom: env(safe-area-inset-bottom); padding-left: env(safe-area-inset-left);
              padding-right: env(safe-area-inset-right); }
  .nicegui-content { padding-left: max(16px, env(safe-area-inset-left));
                     padding-right: max(16px, env(safe-area-inset-right)); }
  /* Compact layout: <html class="tt-compact"> is set by the script below (Auto = narrower than 900 px). */
  html:not(.tt-compact) .tt-only-compact { display: none !important; }
  .tt-compact .tt-hide-compact { display: none !important; }
  .tt-compact .nicegui-content { padding: 8px !important; }
  .tt-compact .tt-card { width: 100% !important; min-width: 0 !important; }
  .tt-compact .tt-iconbtn .block { display: none; }
  .tt-footer .q-btn { font-size: 10px; min-height: 48px; }
</style>
<script>
(function () {
  var KEY = 'ttt_layout';
  function mode() { try { return localStorage.getItem(KEY) || 'auto'; } catch (e) { return 'auto'; } }
  function apply() {
    var m = mode();
    var compact = m === 'on' || (m === 'auto' && window.innerWidth < 900);
    document.documentElement.classList.toggle('tt-compact', compact);
    window.ttCompact = compact;
  }
  window.ttGetLayout = mode;
  window.ttSetLayout = function (m) { try { localStorage.setItem(KEY, m); } catch (e) {} apply(); };
  apply();
  window.addEventListener('resize', apply);
  window.addEventListener('orientationchange', apply);

  /* Allow content under the notch / home indicator (needed for the safe-area padding above). */
  document.addEventListener('DOMContentLoaded', function () {
    var metas = document.querySelectorAll('meta[name=viewport]');
    var content = 'width=device-width, initial-scale=1, viewport-fit=cover';
    if (metas.length) { metas[0].setAttribute('content', content);
      for (var i = 1; i < metas.length; i++) metas[i].parentNode.removeChild(metas[i]); }
    else { var n = document.createElement('meta'); n.name = 'viewport'; n.content = content; document.head.appendChild(n); }
  });

  /* iOS only allows audio after a tap: unlock Web Audio on the first touch so later alert beeps can play. */
  function unlock() {
    try {
      var C = window.__ttAudio || (window.__ttAudio = new (window.AudioContext || window.webkitAudioContext)());
      if (C.state === 'suspended') C.resume();
      var s = C.createBufferSource(); s.buffer = C.createBuffer(1, 1, 22050); s.connect(C.destination); s.start(0);
      if (C.state === 'running') {
        document.removeEventListener('touchend', unlock, true); document.removeEventListener('click', unlock, true);
      }
    } catch (e) {}
  }
  document.addEventListener('touchend', unlock, true);
  document.addEventListener('click', unlock, true);
})();
</script>
"""


def register_routes(app) -> None:
    """Serve the manifest and icons from the NiceGUI/FastAPI app."""
    from fastapi.responses import JSONResponse, Response

    def manifest():
        return JSONResponse(MANIFEST, media_type="application/manifest+json")

    app.get("/manifest.webmanifest")(manifest)
    for name in ICON_FILES:
        def make(n=name):
            def icon():
                return Response(content=icon_bytes(n), media_type="image/png",
                                headers={"Cache-Control": "public, max-age=86400"})
            return icon
        app.get("/" + name)(make())
