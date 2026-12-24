"""TotalTrainTool 3.x - passive DCC / LocoNet operating-board monitor (NiceGUI)."""
import asyncio
import csv
import json
import logging
import multiprocessing
import sys
import time
import webbrowser
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse


# Tray mode: when "Run as tray app" is enabled, the tray supervisor launches the web server as a child
# (`--server`) and this process becomes just the tray icon. Must run before the heavy imports below.
if __name__ == "__main__" and "--server" not in sys.argv and "--no-tray" not in sys.argv:
    try:
        from config import load_config as _early_cfg
        _tray = _early_cfg().run_as_tray
    except Exception:
        _tray = False
    if _tray:
        import tray_app
        if tray_app.run():
            sys.exit(0)

import serial.tools.list_ports
from fastapi.responses import FileResponse, Response
from nicegui import app, ui

import pwa
import capture_insights
import instance_lock

from config import APP_DIR, CONFIG_FILE, AppConfig, load_config, save_config
import housekeeping
import ai_providers
from retry_policy import clamp_boot_delay
from diagnostics import DiagnosticsEngine
from loconet_decoder import LocoNetDecoder, PacketEvent
from log_submitter import init_program_logger, log_program_event
from roster_loader import Roster, fetch_json_roster
from stream_logger import StreamLogger, enforce_disk_cap, write_alerts_csv
from transports import (
    DirectUSBTransport,
    LocoNetOverTcpTransport,
    SimulatorTransport,
    WiThrottlePassiveMonitor,
)
from ui_pages import (
    ai_analysis,
    ai_assist,
    alerts_page,
    housekeeping_page,
    layout_view,
    locos,
    network,
    overview,
    roster_page,
    setup_dialog,
    setup_wizard,
    stream,
    submit_logs_dialog,
    update_dialog,
)
from ui_pages.common import SEV_BADGE, SEV_RANK, Shell
from version import __version__

log = logging.getLogger("totaltraintool")
CSV_CHECK_S = 300.0          # how often stored CSV size is compared with the user's limit


class SnifferApp:
    """Application state and capture logic (shared by every browser tab)."""

    def __init__(self) -> None:
        self.cfg: AppConfig = load_config()
        self.decoder = LocoNetDecoder()
        self.roster = Roster()
        self.engine = DiagnosticsEngine(self.cfg, self.decoder, self.roster)
        self.stream_logger = StreamLogger(
            folder_fn=self._log_dir,
            cap_fn=lambda: int(float(self.cfg.max_log_file_mb) * 1024 * 1024),
            on_error=self._logging_failed,
        )
        self.stream_logger.auto_trim_fn = lambda: float(self.cfg.max_csv_storage_mb or 0) <= 0
        self.stream_logger.set_enabled(self.cfg.continuous_logging)
        self.engine.log.listener = self.stream_logger.write_alert
        self.events: List[PacketEvent] = []
        self.version = 0                    # bumps whenever events change (lets pages skip redraws)
        self.pkt_count = 0
        self.err_count = 0
        self.l2_transport = None
        self.l3_monitor: Optional[WiThrottlePassiveMonitor] = None
        self.l2_status = self._idle_l2_status()
        self.l3_metrics = {
            "status": "Disabled", "server_version": "-", "server_type": "-",
            "heartbeat_sec": "-", "track_power": "-", "latency_ms": "-", "rejected": False,
        }
        self._bg_task: Optional[asyncio.Task] = None
        self.csv_over: dict = {}                 # set while stored CSVs exceed the user's limit
        self.csv_snooze_until = 0.0
        self._csv_checked = 0.0
        self.outages = capture_insights.OutageTracker(self._outage_alert, time.monotonic)
        self.sleeps = capture_insights.SleepDetector()
        self._context_tasks: set = set()
        self._marks = 0
        init_program_logger(self._log_dir())
        log_program_event("PROGRAM START", self.cfg, self.l2_status, self.l3_metrics)
        self.reload_roster()

    # ------------------------------------------------------------------ AI model check
    async def check_ai_model(self) -> None:
        """At start-up, for each saved primary/backup model whose provider has a key, raise a warning when the provider
        no longer offers the model. Silent when there is no key or no internet."""
        if not self.cfg.ai_enabled:
            return
        slots = [s for s in {ai_providers.primary(self.cfg), ai_providers.backup(self.cfg)} if s]
        slots = [s for s in slots if ai_providers.key_for(self.cfg, s.provider)]
        if not slots:
            return
        await asyncio.sleep(8)                           # let capture start first
        for provider in sorted({s.provider for s in slots}):
            res = await asyncio.to_thread(ai_providers.test_key, provider, ai_providers.key_for(self.cfg, provider))
            if not res.ok:
                log.info("AI model check skipped for %s: %s", provider, res.status)
                continue
            for slot in (s for s in slots if s.provider == provider):
                warn = ai_providers.check_saved_model(provider, slot.model, res.models)
                if not warn:
                    log.info("AI model check: saved model %s is still offered (%d models listed)", slot.short(),
                             len(res.models))
                else:
                    log.warning("AI %s", warn)
                    self.engine.log.add("warning", "ai", f"ai:model:{slot.short()}", warn)

    # ------------------------------------------------------------------ roster
    def reload_roster(self) -> None:
        n = self.roster.load(self.cfg.jmri_roster_path)
        if (self.cfg.jmri_roster_path or "").strip():
            log.info("ROSTER local load: %s (%d locos)", "ok" if n else "no locos found", n)
        else:
            log.info("ROSTER local load: no roster path set")
        self.engine.set_roster(self.roster)
        self.version += 1

    async def sync_roster_from_web(self) -> None:
        try:
            data = await asyncio.to_thread(fetch_json_roster, self.cfg.jmri_json_url)
            n = self.roster.load_json_list(data, self.cfg.jmri_json_url)
            log.info("ROSTER JMRI web sync: %s (%d locos)", "ok" if n else "reached but no locos", n)
            self.engine.set_roster(self.roster)
            self.version += 1
            if n:
                ui.notify(f"Synced {n} locomotives from JMRI web server", type="positive")
            else:
                ui.notify("The JMRI web server answered, but its roster is empty (0 locomotives). Add "
                          "locomotives in JMRI, or use a local roster file.", type="warning", timeout=8000)
        except Exception as exc:
            log.warning("ROSTER JMRI web sync: failed (%s)", type(exc).__name__)
            ui.notify(f"JMRI web server sync failed: {exc}", type="negative")

    def name_for(self, address: str) -> str:
        if not self.roster.count:
            return ""
        return self.roster.name_for(address, "")

    # ------------------------------------------------------------------ logging
    def _log_dir(self) -> Path:
        return Path(self.cfg.log_dir) if self.cfg.log_dir else (APP_DIR / "logs")

    def _logging_failed(self, message: str) -> None:
        self.cfg.continuous_logging = False
        self.engine.log.add("warning", "logging", "log:error", f"Continuous logging stopped: {message}")

    def set_continuous_logging(self, on: bool) -> None:
        self.cfg.continuous_logging = bool(on)
        save_config(self.cfg)
        self.stream_logger.set_enabled(bool(on))

    # ------------------------------------------------------------------ background engine tick
    def start_background(self) -> None:
        async def _loop() -> None:
            while True:
                await asyncio.sleep(0.5)
                self._safe(self._check_sleep)
                self._safe(self.engine.tick)
                self._safe(self.stream_logger.tick)
                self._safe(self.check_csv_limit)

        self._bg_task = asyncio.create_task(_loop())

    def check_csv_limit(self, force: bool = False) -> None:
        """Every few minutes: compare stored CSV size with the user's limit; raise an alert and flag a prompt."""
        now = time.monotonic()
        if not force and now - self._csv_checked < CSV_CHECK_S:
            return
        self._csv_checked = now
        limit_mb = float(self.cfg.max_csv_storage_mb or 0)
        if limit_mb <= 0:
            self.csv_over = {}
            return
        limit = int(limit_mb * 1048576)
        rows = housekeeping.list_files(self._log_dir(), protect=self.stream_logger.open_files())
        used = housekeeping.csv_usage(rows)
        if used <= limit:
            if self.csv_over:
                log.info("HOUSEKEEPING stored CSV size back within limit (%s of %s)",
                         housekeeping.fmt_size(used), housekeeping.fmt_size(limit))
            self.csv_over = {}
            return
        plan = housekeeping.plan_trim(rows, limit)
        was = bool(self.csv_over)
        self.csv_over = {"used": used, "limit": limit, "plan": [r["name"] for r in plan],
                         "plan_bytes": sum(r["size"] for r in plan)}
        msg = (f"Stored log CSV files use {housekeeping.fmt_size(used)}, over your {housekeeping.fmt_size(limit)} limit. "
               f"Open Housekeeping to delete the oldest {len(plan)} file(s).")
        self.engine.log.add("warning", "logging", "csv:limit", msg)
        if not was:
            log.warning("HOUSEKEEPING %s", msg)

    @staticmethod
    def _safe(fn, *args) -> None:
        """Diagnostics must never be able to interrupt capture."""
        try:
            fn(*args)
        except Exception:
            log.exception("diagnostics error")

    # ------------------------------------------------------------------ outages, sleep, marked problems
    def _outage_alert(self, severity: str, category: str, key: str, message: str, ref: str = "") -> None:
        log.log(logging.WARNING if severity == "warning" else logging.INFO, "OUTAGE %s", message)
        self.engine.log.add(severity, category, key, message, ref=ref)

    def _check_sleep(self) -> None:
        gap = self.sleeps.tick(time.time())
        if gap and (self.l2_transport or self.l3_monitor):
            self._outage_alert("warning", "outage", f"sleep:{int(time.time())}",
                               f"This PC was asleep or stalled for {capture_insights.duration_text(gap)}; nothing "
                               "was captured during that time")

    def _track_connection(self, source: str, status: str, host: str = "") -> None:
        if self.outages.status(source, status):
            try:
                task = asyncio.get_running_loop().create_task(self._add_drop_context(source, host))
            except RuntimeError:
                return                              # no event loop (tests): the outage itself is already logged
            self._context_tasks.add(task)
            task.add_done_callback(self._context_tasks.discard)

    async def _add_drop_context(self, source: str, host: str) -> None:
        await asyncio.sleep(2.0)                    # let a closing JMRI finish, and a resume be noticed
        slept = self.sleeps.gap if self.sleeps.resumed_at and time.time() - self.sleeps.resumed_at < 60 else 0.0
        if host:
            web_port = urlparse(self.cfg.jmri_json_url or "").port or 12080
            text = await asyncio.to_thread(capture_insights.drop_context, host, web_port, slept)
        elif slept:
            text = f"this PC had just resumed after {capture_insights.duration_text(slept)} asleep or stalled"
        else:
            text = "check the USB cable and that no other program has taken the port"
        self._outage_alert("info", "outage", f"context:{source}:{int(time.time())}", f"{source} drop: {text}")

    def mark_problem(self, kind: str, note: str = "") -> str:
        """Stamp the capture CSV and the alert log at the moment the user sees something wrong on the layout."""
        self._marks += 1
        note = " ".join((note or "").split())[:200]
        moving = self.engine.insights.moving()
        message = f"PROBLEM MARKED: {kind}" + (f" - {note}" if note else "") + (f" (moving now: {moving})" if moving else "")
        ev = PacketEvent(datetime.now().strftime("%H:%M:%S.%f")[:-3], "MARK", "MARK", "-", message, "", is_alert=True)
        self._store_event(ev)                       # kept whatever the message log level is
        self.engine.log.add("warning", "mark", f"mark:{self._marks}:{time.time():.0f}", message)
        self.stream_logger.flush()
        log.warning("PROBLEM MARKED by user: %s", kind)     # the note stays out of the shareable program log
        return message

    # ------------------------------------------------------------------ capture
    def _notify(self, message: str, kind: str = "info") -> None:
        """ui.notify needs a browser page; from a background task (boot start, retry give-up) there is none."""
        try:
            ui.notify(message, type=kind, timeout=10000 if kind == "warning" else 5000)
        except Exception:
            pass

    def _long_outage(self, source: str, message: str) -> None:
        """A connection has been missing for the whole retry window: log it and tell the user (retrying goes on)."""
        log.warning("%s: %s", source, message)
        self.engine.log.add("warning", "network", f"retry:{source}", f"{source}: {message}")
        self._notify(f"{source}: {message}", "warning")

    async def boot_start(self) -> None:
        """After a start from Windows sign-in: optionally wait (so JMRI or other programs can start first), then
        start listening if a real source is set up. A start the user made by hand is left alone."""
        real = self.cfg.l2_mode in ("direct_usb", "loconet_over_tcp") or self.cfg.l3_enabled
        delay = clamp_boot_delay(self.cfg.boot_delay_sec)
        if not real:
            log.info("BOOT start: no Layer 2 or Layer 3 source is set up; capture not started")
            return
        if delay:
            log.info("BOOT start: waiting %d s before starting capture (start-up delay)", delay)
            self._set_l2_status(f"Waiting {delay} s before starting (start-up delay)")
            await asyncio.sleep(delay)
        if self.l2_transport or self.l3_monitor:
            log.info("BOOT start: capture was already started; nothing to do")
            return
        log.info("BOOT start: starting capture")
        self.start_capture()

    def start_capture(self) -> None:
        self.stop_capture()
        loop = asyncio.get_running_loop()
        self.engine.reset_session()

        self._set_l2_status(self._idle_l2_status())
        if self.cfg.l2_mode not in ("direct_usb", "loconet_over_tcp", "simulator"):
            # Default / unknown: nothing is captured until the user explicitly picks a Layer 2 source.
            self.l2_transport = None
        elif self.cfg.l2_mode == "direct_usb":
            self.l2_transport = DirectUSBTransport(
                port=self.cfg.com_port, baud=int(self.cfg.baud_rate), rtscts=self.cfg.rtscts,
                on_packet=self._handle_l2_packet, on_status=self._set_l2_status, loop=loop,
                on_long_outage=self._long_outage,
            )
        elif self.cfg.l2_mode == "loconet_over_tcp":
            self.l2_transport = LocoNetOverTcpTransport(
                host=self.cfg.jmri_tcp_host, port=int(self.cfg.jmri_tcp_port),
                on_packet=self._handle_l2_packet, on_status=self._set_l2_status,
                on_long_outage=self._long_outage,
            )
        else:
            self.l2_transport = SimulatorTransport(
                on_packet=self._handle_l2_packet, on_status=self._set_l2_status,
            )
        if self.l2_transport:
            self.l2_transport.start()
        log.info("Capture started: mode=%s, l3_enabled=%s", self.cfg.l2_mode, self.cfg.l3_enabled)

        if self.cfg.l3_enabled:
            self.l3_monitor = WiThrottlePassiveMonitor(
                host=self.cfg.withrottle_host, port=int(self.cfg.withrottle_port),
                on_event=self._handle_l3_event, on_metrics=self._set_l3_metrics,
                on_long_outage=self._long_outage,
            )
            self.l3_monitor.start()
            self.engine.check_capacity()
        else:
            self._set_l3_metrics({**self.l3_metrics, "status": "Disabled (enable in Setup)", "rejected": False})

        if self.l2_transport is None:
            self._notify("Layer 2 source is DISABLED - open Setup and choose Simulator, USB or TCP.", "warning")
        elif self.cfg.l2_mode == "simulator":
            self._notify("SIMULATOR running: scripted test traffic, not your layout.", "warning")
        else:
            self._notify("Passive capture started", "positive")

    def stop_capture(self) -> None:
        self._safe(self.outages.stop)
        self._safe(self.engine.insights.flush)      # group summaries and unfinished stuck commands
        if self.l2_transport:
            self.l2_transport.stop()
            self.l2_transport = None
        if self.l3_monitor:
            self.l3_monitor.stop()
            self.l3_monitor = None
        self.l2_status = self._idle_l2_status()
        log.info("Capture stopped")

    def _idle_l2_status(self) -> str:
        if self.cfg.l2_mode == "simulator":
            return "Simulator"
        if self.cfg.l2_mode in ("direct_usb", "loconet_over_tcp"):
            return "Disconnected"
        return "Disabled"

    def _set_l2_status(self, status: str) -> None:
        if status != self.l2_status:
            log.info("L2 %s status: %s -> %s", self.cfg.l2_mode, self.l2_status, status)
            if self.cfg.l2_mode in ("direct_usb", "loconet_over_tcp"):
                tcp = self.cfg.l2_mode == "loconet_over_tcp"
                self._safe(self._track_connection, "Layer 2", status, self.cfg.jmri_tcp_host if tcp else "")
        if status == "Disconnected" and self.cfg.l2_mode == "simulator":
            self.l2_status = "Simulator"
        elif self.cfg.l2_mode not in ("direct_usb", "loconet_over_tcp", "simulator"):
            self.l2_status = "Disabled"
        else:
            self.l2_status = status

    def status_summary(self) -> dict:
        """Compact health summary (used by the tray icon and /api/status)."""
        l2 = self.l2_status
        l3 = str(self.l3_metrics.get("status", ""))
        return {
            "version": __version__,
            "l2": l2, "l2_ok": l2.startswith("Connected"),
            "l3": l3 if self.cfg.l3_enabled else "Off", "l3_ok": bool(self.cfg.l3_enabled and l3.startswith("Connected")),
            "roster": int(self.roster.count), "roster_ok": self.roster.count > 0,
        }

    def _set_l3_metrics(self, metrics: dict) -> None:
        prev = self.l3_metrics.get("status")
        if metrics.get("status") != prev:
            log.info("L3 WiThrottle %s:%s status: %s -> %s%s", self.cfg.withrottle_host, self.cfg.withrottle_port,
                     prev, metrics.get("status"), " (REJECTED by server)" if metrics.get("rejected") else "")
            self._safe(self._track_connection, "Layer 3", str(metrics.get("status", "")), self.cfg.withrottle_host)
        self.l3_metrics = dict(metrics)
        self._safe(self.engine.on_l3_metrics, self.l3_metrics)

    def _handle_l2_packet(self, pkt: bytes) -> None:
        ev = self.decoder.decode(pkt)
        self.pkt_count += 1
        if ev.event_type == "ERROR":
            self.err_count += 1
        self._safe(self.engine.on_l2, ev)
        self._append_event(ev)

    def _handle_l3_event(self, ev: PacketEvent) -> None:
        self._safe(self.engine.on_l3, ev)
        self._append_event(ev)

    # ------------------------------------------------------------------ event log
    def _should_log(self, ev: PacketEvent) -> bool:
        lvl = self.cfg.log_level
        if lvl == "off":
            return False
        if lvl == "alerts":
            return ev.is_alert or ev.event_type in ("ERROR", "ALERT", "POWER")
        if lvl == "normal":
            return not ev.is_idle
        return True

    def reset_log(self, auto_export: bool = False) -> None:
        if auto_export and self.events:
            self.export_logs("csv", notify=False)
        self.events.clear()

    def clear_events(self) -> None:
        self.events.clear()
        self.version += 1

    def _append_event(self, ev: PacketEvent) -> None:
        if self._should_log(ev):
            self._store_event(ev)

    def _store_event(self, ev: PacketEvent) -> None:
        self.stream_logger.write_event(ev)
        limit = max(100, int(self.cfg.max_log_messages))
        if len(self.events) >= limit:
            self.reset_log(auto_export=self.cfg.auto_export_on_reset)
        self.events.insert(0, ev)
        self.version += 1

    def _enforce_disk_cap(self, out_dir: Path, max_bytes: int) -> None:
        if not self.stream_logger.auto_trim_fn():
            return                          # the user's CSV limit is set: ask first, never delete silently
        enforce_disk_cap(out_dir, max_bytes, protect=self.stream_logger.open_files())

    def export_logs(self, fmt: str, notify: bool = True) -> None:
        out_dir = self._log_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        max_bytes = max(1, int(float(self.cfg.max_log_file_mb) * 1024 * 1024))
        self._enforce_disk_cap(out_dir, max_bytes)

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        events_to_write = list(reversed(self.events))
        if fmt == "csv":
            path = out_dir / f"dcc_session_{stamp}.csv"
            with path.open("w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(
                    f, fieldnames=["timestamp", "layer", "event_type", "address", "summary", "raw_hex", "is_alert"]
                )
                writer.writeheader()
                for ev in events_to_write:
                    if f.tell() >= max_bytes:
                        break
                    row = asdict(ev)
                    row.pop("is_idle", None)
                    writer.writerow(row)
        else:
            path = out_dir / f"dcc_session_{stamp}.json"
            payload = json.dumps([asdict(e) for e in events_to_write], indent=2)
            while len(payload.encode("utf-8")) > max_bytes and len(events_to_write) > 1:
                events_to_write = events_to_write[len(events_to_write) // 4:]
                payload = json.dumps([asdict(e) for e in events_to_write], indent=2)
            path.write_text(payload, encoding="utf-8")
        if notify:
            ui.notify(f"Saved {len(events_to_write)} events to {path}", type="positive")
        return path

    def export_alerts(self, notify: bool = True) -> Path:
        out_dir = self._log_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        self._enforce_disk_cap(out_dir, max(1, int(float(self.cfg.max_log_file_mb) * 1024 * 1024)))
        path = out_dir / f"dcc_alerts_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        n = write_alerts_csv(path, self.engine.log.all())
        if notify:
            ui.notify(f"Saved {n} alerts to {path}", type="positive" if n else "warning")
        return path

    @staticmethod
    def list_com_ports() -> List[str]:
        ports = [p.device for p in serial.tools.list_ports.comports()]
        return ports or ["COM3"]


app_state = SnifferApp()


@app.get("/roster_img/{addr}")
def roster_image(addr: int):
    """Serve a roster thumbnail. Only files named by a loaded roster entry are ever served."""
    entry = app_state.roster.lookup(addr)
    if entry and entry.image_path and Path(entry.image_path).is_file():
        return FileResponse(entry.image_path)
    return Response(status_code=404)


pwa.register_routes(app)          # /manifest.webmanifest and the home-screen icons


@app.get("/api/status")
def api_status():
    """Read-only health summary polled by the tray app. Contains no layout data."""
    return app_state.status_summary()


@app.on_startup
async def _startup() -> None:
    app_state.start_background()
    asyncio.create_task(app_state.check_ai_model())
    if "--boot" in sys.argv:
        asyncio.create_task(app_state.boot_start())


@app.on_shutdown
def _shutdown() -> None:
    app_state._safe(app_state.engine.insights.flush)
    app_state.stream_logger.close()


ai_analysis.register_routes(app_state)

NAV = [
    ("OPERATE", False, [("overview", "Overview", "dashboard"), ("locos", "Locos", "train"),
                        ("layout", "Layout", "grid_view"), ("alerts", "Alerts", "notifications")]),
    ("DIAGNOSE", True, [("network", "WiThrottle", "wifi"), ("stream", "Messages", "list_alt"),
                           ("ai", "Analysis", "analytics"), ("aiassist", "AI Assist", "smart_toy")]),
    ("FLEET", True, [("roster", "Roster", "badge")]),
    ("SYSTEM", True, [("housekeeping", "Housekeeping", "cleaning_services")]),
]
BUILDERS = {
    "overview": overview, "locos": locos, "layout": layout_view, "alerts": alerts_page,
    "network": network, "stream": stream, "ai": ai_analysis, "aiassist": ai_assist, "roster": roster_page,
    "housekeeping": housekeeping_page,
}


@ui.page("/")
def main_page() -> None:
    ui.dark_mode().enable()
    ui.add_head_html(pwa.HEAD_HTML)          # manifest, iOS meta tags, safe areas, compact-layout switch
    st = app_state
    shell = Shell(st)
    wizard = setup_wizard.build(st)
    setup = setup_dialog.build(st, on_run_wizard=wizard.open)
    submit_logs = submit_logs_dialog.build(st)
    updater_dlg = update_dialog.build(st)
    elog = st.engine.log
    sound_seen = [elog.sound_version]          # don't replay old alerts when a page is opened

    # ------------------------------------------------------------------ header + banner
    with ui.header(elevated=False).classes("bg-slate-900 border-b border-slate-700 px-3 py-1"):
        with ui.column().classes("w-full gap-1"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-y-1"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.button(icon="menu", on_click=lambda: drawer.toggle()).props("flat dense round")
                    ui.label("TotalTrainTool").classes("text-lg font-bold text-white")
                    with ui.badge(f"v{__version__}", color="grey-8") \
                            .classes("text-xs tt-hide-compact cursor-pointer") \
                            .on("click", updater_dlg.open):
                        ui.tooltip("Click to check for updates on GitHub")
                    ui.badge("PASSIVE / READ-ONLY", color="green").classes("font-mono text-xs gt-xs tt-hide-compact")
                    with ui.badge("L2: Disconnected", color="grey").classes("gt-xs") as l2_badge:
                        l2_tip = ui.tooltip("L2: Disconnected")
                    with ui.badge("L3: Off", color="grey").classes("gt-sm tt-hide-compact") as l3_badge:
                        l3_tip = ui.tooltip("L3: Off")
                    pwr_badge = ui.badge("Track: Unknown", color="grey")
                    slot_badge = ui.badge("Slots: 0 / 20", color="blue")
                    roster_badge = ui.badge("No roster", color="grey").classes("gt-sm tt-hide-compact")
                with ui.row().classes("items-center gap-1 flex-wrap"):
                    with ui.row().classes("items-center gap-0 no-wrap bg-sky-900 rounded px-2") as focus_row:
                        focus_lbl = ui.label("").classes("text-xs text-sky-100")
                        ui.button(icon="close", on_click=shell.clear_selection).props("flat dense round size=xs")
                    focus_row.set_visibility(False)
                    with ui.button(icon="touch_app", on_click=lambda: ui.run_javascript("ttToggleTouch()")) \
                            .props("flat dense round").classes("tt-touchbtn"):
                        ui.tooltip("Touch-friendly mode on/off (bigger buttons and fields). "
                                   "On by itself for iPhone and iPad; switch it on here for a 2-in-1 PC in tablet mode.")
                    with ui.button(icon="devices").props("flat dense round"):
                        ui.tooltip("Layout (Auto / Compact / Full) and Touch-friendly mode (remembered on this device)")
                        with ui.menu():
                            ui.menu_item("Layout: Auto (by screen width)",
                                         lambda: ui.run_javascript("ttSetLayout('auto')"))
                            ui.menu_item("Layout: Always compact",
                                         lambda: ui.run_javascript("ttSetLayout('on')"))
                            ui.menu_item("Layout: Always full",
                                         lambda: ui.run_javascript("ttSetLayout('off')"))
                            ui.separator()
                            ui.menu_item("Touch-friendly: Auto (on for iPhone/iPad only)",
                                         lambda: ui.run_javascript("ttSetTouch('auto')"))
                            ui.menu_item("Touch-friendly: Always on",
                                         lambda: ui.run_javascript("ttSetTouch('on')"))
                            ui.menu_item("Touch-friendly: Off",
                                         lambda: ui.run_javascript("ttSetTouch('off')"))
                    sound_btn = ui.button(icon="volume_off", on_click=lambda: toggle_sound()).props("flat dense round")
                    with ui.button(icon="notifications", on_click=lambda: shell.navigate("alerts")).props("flat dense round"):
                        bell_badge = ui.badge("0", color="grey").props("floating")
                    with ui.button("Mark problem", icon="flag", on_click=lambda: mark_dlg.open(), color="warning") \
                            .props("dense").classes("tt-iconbtn"):
                        ui.tooltip("Something just went wrong on the layout: stamp the logs with it")
                    ui.button("Start", icon="play_arrow", on_click=st.start_capture, color="positive") \
                        .props("dense").classes("tt-iconbtn")
                    ui.button("Stop", icon="stop", on_click=st.stop_capture, color="negative") \
                        .props("dense").classes("tt-iconbtn")
                    ui.button("Setup", icon="settings", on_click=setup.open, color="primary") \
                        .props("dense").classes("tt-iconbtn")
                    ui.button("Submit Logs", icon="upload_file", on_click=submit_logs.open, color="secondary") \
                        .props("dense").classes("tt-iconbtn")
            banner = ui.row().classes("w-full items-center no-wrap bg-red-900 rounded px-3 py-1")
            with banner:
                ui.icon("error").classes("text-white")
                banner_lbl = ui.label("").classes("text-sm font-bold text-white flex-1 truncate")
                ui.button("Acknowledge", on_click=lambda: ack_banner()).props("dense flat color=white no-caps")
            banner.set_visibility(False)
            sim_banner = ui.row().classes("w-full items-center no-wrap bg-amber-800 rounded px-3 py-1")
            with sim_banner:
                ui.icon("science").classes("text-white")
                ui.label("SIMULATOR ACTIVE - the traffic shown is scripted test data, NOT your layout.") \
                    .classes("text-sm font-bold text-white flex-1")
                ui.button("Setup", on_click=setup.open).props("dense flat color=white no-caps")
            sim_banner.set_visibility(False)
            off_banner = ui.row().classes("w-full items-center no-wrap bg-slate-700 rounded px-3 py-1")
            with off_banner:
                ui.icon("power_off").classes("text-white")
                ui.label("Layer 2 is DISABLED - choose Simulator, Direct USB or JMRI TCP in Setup to start capturing.") \
                    .classes("text-sm text-white flex-1")
                ui.button("Setup", on_click=setup.open).props("dense flat color=white no-caps")
            off_banner.set_visibility(False)

    # ------------------------------------------------------------------ mark a problem
    with ui.dialog() as mark_dlg, ui.card().classes("w-[420px] max-w-full gap-2"):
        ui.label("Mark a problem").classes("text-base font-semibold")
        ui.label("Stamps the time into the alert log and message log, so it can be found later. "
                 "Nothing is sent to the layout.").classes("text-sm")
        mark_note = ui.input("Note (optional): which train, where").props("dense outlined maxlength=200") \
            .classes("w-full")

        def mark(kind: str) -> None:
            st.mark_problem(kind, mark_note.value or "")
            mark_note.value = ""
            mark_dlg.close()
            saved = st.stream_logger.enabled
            ui.notify(f"Marked: {kind}" + ("" if saved else ". Continuous log is off: export the logs before closing"),
                      type="positive" if saved else "warning")

        with ui.row().classes("w-full gap-2"):
            for kind in ("Stalled", "Reversed", "Lost roster", "Other"):
                ui.button(kind, on_click=lambda k=kind: mark(k)).props("no-caps")
        with ui.row().classes("w-full justify-end"):
            ui.button("Cancel", on_click=mark_dlg.close).props("flat")

    # ------------------------------------------------------------------ AI switched off in Setup
    with ui.dialog() as ai_off_dialog, ui.card().classes("w-[460px] max-w-full gap-2"):
        ui.label("AI Assist is turned off").classes("text-base font-semibold")
        ui.label("AI functions were disabled in Setup, so nothing is ever sent to Google or Groq. To use AI Assist, run "
                 "the Setup Wizard again and leave 'Disable AI functions' switched off in the AI step.") \
            .classes("text-sm")
        with ui.row().classes("w-full justify-end gap-2"):
            ui.button("Run Setup Wizard", icon="auto_fix_high",
                      on_click=lambda: (ai_off_dialog.close(), wizard.open())).props("flat no-caps")
            ui.button("OK", on_click=ai_off_dialog.close).props("color=primary")

    # ------------------------------------------------------------------ navigation drawer
    nav_buttons = {}
    group_widgets = []

    with ui.left_drawer(value=True, bordered=True).props("width=190 breakpoint=900").classes("bg-slate-900 p-2") as drawer:
        for group, tech_only, items in NAV:
            widgets = []
            widgets.append(ui.label(group).classes("text-xs text-slate-500 mt-3 mb-1 px-2"))
            for key, label, icon in items:
                b = ui.button(label, icon=icon, on_click=lambda k=key: navigate(k)).props("flat align=left no-caps") \
                    .classes("w-full")
                nav_buttons[key] = b
                widgets.append(b)
            group_widgets.append((tech_only, widgets))
        if not st.cfg.ai_enabled:                      # listed but greyed out; clicking explains how to turn it on
            nav_buttons["aiassist"].classes(add="opacity-40")
            nav_buttons["aiassist"].tooltip("AI functions are turned off. Run Setup again to enable them.")
        ui.space()
        with ui.button("App Updates", icon="system_update", on_click=updater_dlg.open) \
                .props("flat align=left no-caps").classes("w-full text-emerald-300 whitespace-nowrap"):
            ui.tooltip("Check for updates on GitHub")
        ui.button("Submit Logs", icon="upload_file", on_click=submit_logs.open) \
            .props("flat align=left no-caps").classes("w-full text-sky-300")
        ui.switch("Technician view", value=st.cfg.ui_mode == "technician",
                                on_change=lambda e: set_mode(bool(e.value)))

    # ------------------------------------------------------------------ bottom bar (compact layout only)
    footer_buttons = {}
    with ui.footer(elevated=False).classes("bg-slate-900 border-t border-slate-700 p-0 tt-only-compact tt-footer"):
        with ui.row().classes("w-full no-wrap justify-around items-center gap-0"):
            for key, label, icon in NAV[0][2]:
                footer_buttons[key] = ui.button(label, icon=icon, on_click=lambda k=key: navigate(k)) \
                    .props("flat stack no-caps dense").classes("flex-1")
            more_btn = ui.button("More", icon="more_horiz").props("flat stack no-caps dense").classes("flex-1")
            with more_btn:
                with ui.menu():
                    for _, _, items in NAV[1:]:
                        for key, label, icon in items:
                            ui.menu_item(label, lambda k=key: navigate(k))

    # ------------------------------------------------------------------ pages
    with ui.tab_panels(value="overview").classes("w-full bg-transparent") as panels:
        refreshers = {}
        for key, module in BUILDERS.items():
            with ui.tab_panel(key):
                refreshers[key] = module.build(st, shell)

    def navigate(page: str) -> None:
        if page == "aiassist" and not st.cfg.ai_enabled:
            ai_off_dialog.open()
            return
        if st.cfg.ui_mode == "operator" and page in ("network", "stream", "ai", "aiassist", "roster", "housekeeping"):
            page = "overview"
        shell.page = page
        panels.set_value(page)
        for k, b in nav_buttons.items():
            b.classes(add="bg-slate-700" if k == page else "", remove="" if k == page else "bg-slate-700")
        for k, b in footer_buttons.items():
            b.props(f"color={'sky-3' if k == page else 'white'}")
        shell.version += 1

    def apply_mode() -> None:
        technician = st.cfg.ui_mode == "technician"
        for tech_only, widgets in group_widgets:
            for w in widgets:
                w.set_visibility(technician or not tech_only)
        more_btn.set_visibility(technician)
        if not technician and shell.page in ("network", "stream", "ai", "aiassist", "roster", "housekeeping"):
            navigate("overview")

    def set_mode(technician: bool) -> None:
        st.cfg.ui_mode = "technician" if technician else "operator"
        save_config(st.cfg)
        apply_mode()

    shell.set_navigator(navigate)
    apply_mode()
    navigate("overview")

    # ------------------------------------------------------------------ header actions
    def ack_banner() -> None:
        for a in elog.active_critical():
            elog.ack(a.id)

    def toggle_sound() -> None:
        shell.sound_enabled = not shell.sound_enabled
        if shell.sound_enabled:
            ui.run_javascript(alerts_page.beep_js("info"))     # a click is needed to unlock browser audio

    # ------------------------------------------------------------------ periodic refresh
    def refresh_header() -> None:
        d = st.decoder
        l2 = st.l2_status
        if l2 == "Simulator":
            l2_short = "L2: SIMULATOR (not live)"
        elif l2.startswith("Connected (") and "JMRI TCP" in l2:
            l2_short = "L2: Connected (JMRI TCP)"
        else:
            l2_short = f"L2: {l2[:26]}"
        l2_badge.set_text(l2_short)
        l2_tip.set_text(f"L2: {l2}")
        l2_badge.props(
            f"color={'green' if l2.startswith('Connected') else 'orange' if l2 == 'Simulator' else 'red' if 'Error' in l2 else 'grey'}"
        )
        sim_banner.set_visibility(l2 == "Simulator")
        off_banner.set_visibility(l2 == "Disabled")

        l3 = st.l3_metrics.get("status", "Off")
        if not st.cfg.l3_enabled:
            l3_short = "L3: Off"
            l3_full = "L3: Off"
        elif l3.startswith("Connected"):
            l3_short = "L3: Connected"
            l3_full = f"L3: {l3}"
        else:
            l3_short = f"L3: {l3[:24]}"
            l3_full = f"L3: {l3}"
        l3_badge.set_text(l3_short)
        l3_tip.set_text(l3_full)
        l3_badge.props(f"color={'green' if l3.startswith('Connected') else 'grey' if not st.cfg.l3_enabled else 'orange'}")

        pwr_badge.set_text(f"Track: {d.track_power}")
        pwr_badge.props(f"color={'green' if d.track_power == 'ON' else 'red' if d.track_power != 'Unknown' else 'grey'}")

        n = d.active_slot_count
        slot_badge.set_text(f"Slots: {n} / {d.DCS52_MAX_SLOTS}")
        slot_badge.props(f"color={'red' if n >= st.cfg.slot_crit_threshold else 'orange' if n >= st.cfg.slot_warn_threshold else 'blue'}")

        roster_badge.set_text(f"Roster: {st.roster.count}" if st.roster.count else "No roster")
        roster_badge.props(f"color={'teal' if st.roster.count else 'grey'}")

        unacked = elog.unacked_count
        bell_badge.set_text(str(unacked))
        bell_badge.props(f"color={SEV_BADGE[elog.unacked_max_severity]}")
        bell_badge.set_visibility(unacked > 0)

        crit = elog.active_critical()
        banner.set_visibility(bool(crit))
        if crit:
            extra = f"  (+{len(crit) - 1} more)" if len(crit) > 1 else ""
            banner_lbl.set_text(crit[0].message + extra)

        focus_row.set_visibility(shell.selection.active)
        if shell.selection.active:
            focus_lbl.set_text("Focus: " + shell.selection.label(st))

        sound_btn.props(f"icon={'volume_up' if shell.sound_enabled else 'volume_off'}")
        if elog.sound_version != sound_seen[0]:
            sound_seen[0] = elog.sound_version
            if shell.sound_enabled and SEV_RANK.get(elog.sound_severity, 0) >= SEV_RANK.get(st.cfg.alert_sound_min_severity, 1):
                ui.run_javascript(alerts_page.beep_js(elog.sound_severity))

    # ------------------------------------------------------------------ stored-CSV limit prompt
    with ui.dialog().props("persistent") as csv_dialog, ui.card().classes("w-[520px] max-w-full"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("warning", color="warning", size="md")
            ui.label("Stored log files exceed your limit").classes("text-lg font-bold")
        csv_msg = ui.label("").classes("text-sm whitespace-pre-wrap")
        with ui.row().classes("w-full justify-end gap-2 mt-2"):
            ui.button("Remind me in 1 hour", on_click=lambda: csv_snooze(3600)).props("flat")
            ui.button("Review files...", on_click=lambda: csv_snooze(3600, review=True)).props("outline")
            csv_del_btn = ui.button("Delete oldest files", color="negative", icon="delete",
                                    on_click=lambda: csv_delete_oldest())

    def csv_snooze(seconds: float, review: bool = False) -> None:
        st.csv_snooze_until = time.time() + seconds
        csv_dialog.close()
        if review:
            navigate("housekeeping")

    def csv_delete_oldest() -> None:
        over = st.csv_over
        if over:
            rows = housekeeping.list_files(st._log_dir(), protect=st.stream_logger.open_files())
            names = [r["name"] for r in housekeeping.plan_trim(rows, over["limit"])]
            res = housekeeping.delete_files(st._log_dir(), names, protect=st.stream_logger.open_files())
            ui.notify(f"Deleted {len(res['deleted'])} old log file(s)."
                      + (f" {len(res['failed'])} could not be deleted." if res["failed"] else ""),
                      type="warning" if res["failed"] else "positive")
        csv_dialog.close()
        st.check_csv_limit(force=True)

    def check_csv_prompt() -> None:
        over = st.csv_over
        if not over:
            if csv_dialog.value:
                csv_dialog.close()
            return
        if csv_dialog.value or time.time() < st.csv_snooze_until:
            return
        n = len(over["plan"])
        csv_msg.set_text(
            f"The saved dcc_stream / dcc_alert CSV files use {housekeeping.fmt_size(over['used'])}; "
            f"your limit is {housekeeping.fmt_size(over['limit'])}.\n\n"
            + (f"Delete the oldest {n} file(s) ({housekeeping.fmt_size(over['plan_bytes'])}) to get back under the limit?"
               if n else "Only files currently in use are left - stop continuous logging or raise the limit in Setup."))
        csv_del_btn.set_visibility(n > 0)
        csv_dialog.open()

    def tick() -> None:
        try:
            refresh_header()
            check_csv_prompt()
            refreshers[shell.page]()
        except Exception:
            log.exception("UI refresh error")

    ui.timer(0.3, tick)
    if not CONFIG_FILE.exists():
        ui.timer(0.2, wizard.open, once=True)


if __name__ in {"__main__", "__mp_main__"}:
    multiprocessing.freeze_support()
    _headless = "--server" in sys.argv or "--boot" in sys.argv     # tray / start-at-boot: don't pop a browser
    if __name__ == "__main__" and multiprocessing.parent_process() is None:
        _instance = instance_lock.claim(8080)      # held until this process ends
        if _instance is None:
            log.warning("PROGRAM NOT STARTED: another copy of TotalTrainTool is already running")
            print("TotalTrainTool is already running: http://localhost:8080", file=sys.stderr)
            if not _headless:
                webbrowser.open("http://localhost:8080")
            sys.exit(0)
    ui.run(host="0.0.0.0", port=8080, title=f"TotalTrainTool {__version__} (Passive)", reload=False,
           show=not _headless)
