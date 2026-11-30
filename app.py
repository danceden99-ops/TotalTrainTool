"""TotalTrainTool 2.x - passive DCC / LocoNet operating-board monitor (NiceGUI)."""
import asyncio
import csv
import json
import logging
import multiprocessing
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import serial.tools.list_ports
from fastapi.responses import FileResponse, Response
from nicegui import app, ui

import pwa

from config import APP_DIR, CONFIG_FILE, AppConfig, load_config, save_config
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
    alerts_page,
    layout_view,
    locos,
    network,
    overview,
    roster_page,
    setup_dialog,
    setup_wizard,
    stream,
    submit_logs_dialog,
)
from ui_pages.common import SEV_BADGE, SEV_RANK, Shell
from version import __version__

log = logging.getLogger("totaltraintool")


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
        self.stream_logger.set_enabled(self.cfg.continuous_logging)
        self.engine.log.listener = self.stream_logger.write_alert
        self.events: List[PacketEvent] = []
        self.version = 0                    # bumps whenever events change (lets pages skip redraws)
        self.pkt_count = 0
        self.err_count = 0
        self.l2_transport = None
        self.l3_monitor: Optional[WiThrottlePassiveMonitor] = None
        self.l2_status = "Simulator" if self.cfg.l2_mode == "simulator" else "Disconnected"
        self.l3_metrics = {
            "status": "Disabled", "server_version": "-", "server_type": "-",
            "heartbeat_sec": "-", "track_power": "-", "latency_ms": "-", "rejected": False,
        }
        self._bg_task: Optional[asyncio.Task] = None
        init_program_logger(self._log_dir())
        log_program_event("PROGRAM START", self.cfg, self.l2_status, self.l3_metrics)
        self.reload_roster()

    # ------------------------------------------------------------------ roster
    def reload_roster(self) -> None:
        self.roster.load(self.cfg.jmri_roster_path)
        self.engine.set_roster(self.roster)
        self.version += 1

    async def sync_roster_from_web(self) -> None:
        try:
            data = await asyncio.to_thread(fetch_json_roster, self.cfg.jmri_json_url)
            n = self.roster.load_json_list(data, self.cfg.jmri_json_url)
            self.engine.set_roster(self.roster)
            self.version += 1
            ui.notify(f"Synced {n} locomotives from JMRI web server", type="positive" if n else "warning")
        except Exception as exc:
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
                self._safe(self.engine.tick)
                self._safe(self.stream_logger.tick)

        self._bg_task = asyncio.create_task(_loop())

    @staticmethod
    def _safe(fn, *args) -> None:
        """Diagnostics must never be able to interrupt capture."""
        try:
            fn(*args)
        except Exception:
            log.exception("diagnostics error")

    # ------------------------------------------------------------------ capture
    def start_capture(self) -> None:
        self.stop_capture()
        loop = asyncio.get_running_loop()
        self.engine.reset_session()

        self._set_l2_status("Simulator" if self.cfg.l2_mode == "simulator" else "Disconnected")
        if self.cfg.l2_mode == "direct_usb":
            self.l2_transport = DirectUSBTransport(
                port=self.cfg.com_port, baud=int(self.cfg.baud_rate), rtscts=self.cfg.rtscts,
                on_packet=self._handle_l2_packet, on_status=self._set_l2_status, loop=loop,
            )
        elif self.cfg.l2_mode == "loconet_over_tcp":
            self.l2_transport = LocoNetOverTcpTransport(
                host=self.cfg.jmri_tcp_host, port=int(self.cfg.jmri_tcp_port),
                on_packet=self._handle_l2_packet, on_status=self._set_l2_status,
            )
        else:
            self.l2_transport = SimulatorTransport(
                on_packet=self._handle_l2_packet, on_status=self._set_l2_status,
            )
        self.l2_transport.start()
        log.info("Capture started: mode=%s, l3_enabled=%s", self.cfg.l2_mode, self.cfg.l3_enabled)

        if self.cfg.l3_enabled:
            self.l3_monitor = WiThrottlePassiveMonitor(
                host=self.cfg.withrottle_host, port=int(self.cfg.withrottle_port),
                on_event=self._handle_l3_event, on_metrics=self._set_l3_metrics,
            )
            self.l3_monitor.start()
            self.engine.check_capacity()
        else:
            self._set_l3_metrics({**self.l3_metrics, "status": "Disabled (enable in Setup)", "rejected": False})

        ui.notify("Passive capture started", type="positive")

    def stop_capture(self) -> None:
        if self.l2_transport:
            self.l2_transport.stop()
            self.l2_transport = None
        if self.l3_monitor:
            self.l3_monitor.stop()
            self.l3_monitor = None
        if self.cfg.l2_mode == "simulator":
            self.l2_status = "Simulator"
        log.info("Capture stopped")

    def _set_l2_status(self, status: str) -> None:
        if status == "Disconnected" and self.cfg.l2_mode == "simulator":
            self.l2_status = "Simulator"
        else:
            self.l2_status = status

    def _set_l3_metrics(self, metrics: dict) -> None:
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
        if not self._should_log(ev):
            return
        self.stream_logger.write_event(ev)
        limit = max(100, int(self.cfg.max_log_messages))
        if len(self.events) >= limit:
            self.reset_log(auto_export=self.cfg.auto_export_on_reset)
        self.events.insert(0, ev)
        self.version += 1

    def _enforce_disk_cap(self, out_dir: Path, max_bytes: int) -> None:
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


@app.on_startup
async def _startup() -> None:
    app_state.start_background()


@app.on_shutdown
def _shutdown() -> None:
    app_state.stream_logger.close()


NAV = [
    ("OPERATE", False, [("overview", "Overview", "dashboard"), ("locos", "Locos", "train"),
                        ("layout", "Layout", "grid_view"), ("alerts", "Alerts", "notifications")]),
    ("DIAGNOSE", True, [("network", "WiThrottle", "wifi"), ("stream", "Stream", "list_alt")]),
    ("FLEET", True, [("roster", "Roster", "badge")]),
]
BUILDERS = {
    "overview": overview, "locos": locos, "layout": layout_view, "alerts": alerts_page,
    "network": network, "stream": stream, "roster": roster_page,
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
    elog = st.engine.log
    sound_seen = [elog.sound_version]          # don't replay old alerts when a page is opened

    # ------------------------------------------------------------------ header + banner
    with ui.header(elevated=False).classes("bg-slate-900 border-b border-slate-700 px-3 py-1"):
        with ui.column().classes("w-full gap-1"):
            with ui.row().classes("w-full items-center justify-between no-wrap"):
                with ui.row().classes("items-center gap-2 no-wrap"):
                    ui.button(icon="menu", on_click=lambda: drawer.toggle()).props("flat dense round")
                    ui.label("TotalTrainTool").classes("text-lg font-bold text-white")
                    ui.badge(f"v{__version__}", color="grey-8").classes("text-xs tt-hide-compact")
                    ui.badge("PASSIVE / READ-ONLY", color="green").classes("font-mono text-xs gt-xs tt-hide-compact")
                    l2_badge = ui.badge("L2: Disconnected", color="grey").classes("gt-xs")
                    l3_badge = ui.badge("L3: Off", color="grey").classes("gt-sm tt-hide-compact")
                    pwr_badge = ui.badge("Track: Unknown", color="grey")
                    slot_badge = ui.badge("Slots: 0 / 20", color="blue")
                    roster_badge = ui.badge("No roster", color="grey").classes("gt-sm tt-hide-compact")
                with ui.row().classes("items-center gap-1 no-wrap"):
                    with ui.row().classes("items-center gap-0 no-wrap bg-sky-900 rounded px-2") as focus_row:
                        focus_lbl = ui.label("").classes("text-xs text-sky-100")
                        ui.button(icon="close", on_click=shell.clear_selection).props("flat dense round size=xs")
                    focus_row.set_visibility(False)
                    with ui.button(icon="devices").props("flat dense round"):
                        ui.tooltip("Layout: Auto / Compact / Full (remembered on this device)")
                        with ui.menu():
                            ui.menu_item("Layout: Auto (by screen width)",
                                         lambda: ui.run_javascript("ttSetLayout('auto')"))
                            ui.menu_item("Layout: Always compact",
                                         lambda: ui.run_javascript("ttSetLayout('on')"))
                            ui.menu_item("Layout: Always full",
                                         lambda: ui.run_javascript("ttSetLayout('off')"))
                    sound_btn = ui.button(icon="volume_off", on_click=lambda: toggle_sound()).props("flat dense round")
                    with ui.button(icon="notifications", on_click=lambda: shell.navigate("alerts")).props("flat dense round"):
                        bell_badge = ui.badge("0", color="grey").props("floating")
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
        ui.space()
        ui.button("Submit Logs", icon="upload_file", on_click=submit_logs.open) \
            .props("flat align=left no-caps").classes("w-full text-sky-300")
        tech_switch = ui.switch("Technician view", value=st.cfg.ui_mode == "technician",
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
        if st.cfg.ui_mode == "operator" and page in ("network", "stream", "roster"):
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
        if not technician and shell.page in ("network", "stream", "roster"):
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
        l2_badge.set_text(f"L2: {l2}")
        l2_badge.props(
            f"color={'green' if l2.startswith('Connected') else 'blue' if l2 == 'Simulator' else 'red' if 'Error' in l2 else 'grey'}"
        )

        l3 = st.l3_metrics.get("status", "Off")
        l3_badge.set_text("L3: Off" if not st.cfg.l3_enabled else f"L3: {l3[:28]}")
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

    def tick() -> None:
        try:
            refresh_header()
            refreshers[shell.page]()
        except Exception:
            log.exception("UI refresh error")

    ui.timer(0.3, tick)
    if not CONFIG_FILE.exists():
        ui.timer(0.2, wizard.open, once=True)


if __name__ in {"__main__", "__mp_main__"}:
    multiprocessing.freeze_support()
    ui.run(host="0.0.0.0", port=8080, title=f"TotalTrainTool {__version__} (Passive)", reload=False)
