"""System-tray supervisor for TotalTrainTool.

The tray process is tiny: it launches the real app as a child process (`--server`), polls its /api/status
endpoint, and shows a red / yellow / green icon:

  RED     Layer 2 not connected (or the web server is stopped)
  YELLOW  Layer 2 connected, but Layer 3 and/or the roster is missing
  GREEN   Layer 2, Layer 3 and the roster are all good

Menu: Open web interface (also the double-click action), Start/Stop web server, Open configuration folder, Quit.
Requires the optional packages `pystray` and `Pillow`.
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from typing import Dict, Optional, Tuple

from config import APP_DIR, load_config
from winstart import launch_command, promote_tray_icon, single_instance

COLORS = {"red": (211, 47, 47), "yellow": (251, 192, 45), "green": (56, 142, 60)}
POLL_S = 2.0


def classify(status: Optional[Dict]) -> Tuple[str, str]:
    """Map a /api/status dict (or None when the server is down) to (colour, tooltip)."""
    if not status:
        return "red", "TotalTrainTool: web server stopped"
    l2, l3, ro = bool(status.get("l2_ok")), bool(status.get("l3_ok")), bool(status.get("roster_ok"))
    parts = [f"L2 {'OK' if l2 else status.get('l2', 'down')}",
             f"L3 {'OK' if l3 else 'missing'}",
             f"Roster {'OK' if ro else 'missing'}"]
    colour = "red" if not l2 else ("green" if (l3 and ro) else "yellow")
    return colour, "TotalTrainTool: " + " | ".join(parts)


def make_icon_image(colour: str):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((6, 6, 58, 58), fill=COLORS[colour] + (255,), outline=(255, 255, 255, 255), width=4)
    d.rectangle((20, 24, 44, 40), fill=(255, 255, 255, 255))          # simple locomotive glyph
    d.rectangle((26, 18, 38, 24), fill=(255, 255, 255, 255))
    return img


class Supervisor:
    def __init__(self) -> None:
        self.cfg = load_config()
        self.proc: Optional[subprocess.Popen] = None
        self.colour = "red"
        self.stop_poll = threading.Event()
        self.icon = None
        self.boot_launch = "--boot" in sys.argv     # first start of the server child follows a Windows sign-in

    # ---- web server child
    def server_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start_server(self) -> None:
        if self.server_running():
            return
        log = open(APP_DIR / "tray_server.log", "ab")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        args = ["--server"] + (["--boot"] if self.boot_launch else [])
        self.boot_launch = False                     # only the first start applies the start-up delay
        self.proc = subprocess.Popen(launch_command(args), stdout=log, stderr=log, creationflags=flags,
                                     cwd=str(APP_DIR))

    def stop_server(self) -> None:
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()

    # ---- status polling
    def fetch_status(self) -> Optional[Dict]:
        if not self.server_running():
            return None
        try:
            with urllib.request.urlopen("http://127.0.0.1:8080/api/status", timeout=1.5) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            return None

    def poll_loop(self) -> None:
        while not self.stop_poll.is_set():
            colour, tip = classify(self.fetch_status())
            if self.icon is not None:
                if colour != self.colour:
                    self.colour = colour
                    self.icon.icon = make_icon_image(colour)
                self.icon.title = tip[:120]          # Windows tooltips are limited to 127 chars
                self.icon.update_menu()
            self.stop_poll.wait(POLL_S)

    # ---- menu actions
    def open_web(self, *_):
        webbrowser.open("http://localhost:8080")

    def open_config(self, *_):
        os.startfile(str(APP_DIR))                   # type: ignore[attr-defined]

    def toggle_server(self, *_):
        self.stop_server() if self.server_running() else self.start_server()

    def quit(self, icon, *_):
        self.stop_poll.set()
        self.stop_server()
        icon.stop()


def run() -> bool:
    """Run the tray app. Returns True when it ran (caller should exit), False if the tray is unavailable."""
    try:
        import pystray
        from PIL import Image  # noqa: F401
    except Exception as exc:
        print(f"Tray mode needs 'pystray' and 'Pillow' ({exc}); starting normally instead.", file=sys.stderr)
        return False
    if not single_instance():
        return True                                  # already running in the tray

    sup = Supervisor()
    sup.start_server()
    menu = pystray.Menu(
        pystray.MenuItem("Open web interface (localhost:8080)", sup.open_web, default=True),
        pystray.MenuItem(lambda item: "Stop web server" if sup.server_running() else "Start web server",
                         sup.toggle_server),
        pystray.MenuItem("Open configuration folder", sup.open_config),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit TotalTrainTool", sup.quit),
    )
    sup.icon = pystray.Icon("TotalTrainTool", make_icon_image("red"), "TotalTrainTool: starting...", menu)

    def after_start(icon) -> None:
        icon.visible = True
        threading.Thread(target=sup.poll_loop, daemon=True).start()
        for _ in range(5):                           # Windows registers the icon a moment after it appears
            time.sleep(2)
            if promote_tray_icon():
                break

    sup.icon.run(setup=after_start)
    return True
