import asyncio
import csv
import json
import multiprocessing
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import serial.tools.list_ports
from nicegui import ui

from config import APP_DIR, AppConfig, load_config, save_config
from loconet_decoder import LocoNetDecoder, PacketEvent
from transports import (
    DirectUSBTransport,
    LocoNetOverTcpTransport,
    SimulatorTransport,
    WiThrottlePassiveMonitor,
)


class SnifferApp:
    def __init__(self) -> None:
        self.cfg: AppConfig = load_config()
        self.decoder = LocoNetDecoder()
        self.events: List[PacketEvent] = []
        self.paused: bool = False
        self.l2_transport = None
        self.l3_monitor: Optional[WiThrottlePassiveMonitor] = None
        self.l2_status = "Disconnected"
        self.l3_metrics = {
            "status": "Disabled",
            "server_version": "-",
            "server_type": "-",
            "heartbeat_sec": "-",
            "track_power": "-",
            "latency_ms": "-",
        }

    def start_capture(self) -> None:
        self.stop_capture()
        loop = asyncio.get_running_loop()

        if self.cfg.l2_mode == "direct_usb":
            self.l2_transport = DirectUSBTransport(
                port=self.cfg.com_port,
                baud=int(self.cfg.baud_rate),
                rtscts=self.cfg.rtscts,
                on_packet=self._handle_l2_packet,
                on_status=self._set_l2_status,
                loop=loop,
            )
        elif self.cfg.l2_mode == "loconet_over_tcp":
            self.l2_transport = LocoNetOverTcpTransport(
                host=self.cfg.jmri_tcp_host,
                port=int(self.cfg.jmri_tcp_port),
                on_packet=self._handle_l2_packet,
                on_status=self._set_l2_status,
            )
        else:
            self.l2_transport = SimulatorTransport(
                on_packet=self._handle_l2_packet,
                on_status=self._set_l2_status,
            )
        self.l2_transport.start()

        if self.cfg.l3_enabled:
            self.l3_monitor = WiThrottlePassiveMonitor(
                host=self.cfg.withrottle_host,
                port=int(self.cfg.withrottle_port),
                on_event=self._append_event,
                on_metrics=self._set_l3_metrics,
            )
            self.l3_monitor.start()
        else:
            self._set_l3_metrics({**self.l3_metrics, "status": "Disabled (enable in Setup)"})

        ui.notify("Passive capture started", type="positive")

    def stop_capture(self) -> None:
        if self.l2_transport:
            self.l2_transport.stop()
            self.l2_transport = None
        if self.l3_monitor:
            self.l3_monitor.stop()
            self.l3_monitor = None

    def _set_l2_status(self, status: str) -> None:
        self.l2_status = status

    def _set_l3_metrics(self, metrics: dict) -> None:
        self.l3_metrics = dict(metrics)

    def _handle_l2_packet(self, pkt: bytes) -> None:
        ev = self.decoder.decode(pkt)
        self._append_event(ev)

    def _append_event(self, ev: PacketEvent) -> None:
        if self.paused:
            return
        self.events.insert(0, ev)
        if len(self.events) > 1000:
            self.events = self.events[:1000]

    def export_logs(self, fmt: str) -> None:
        out_dir = Path(self.cfg.log_dir) if self.cfg.log_dir else (APP_DIR / "logs")
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        if fmt == "csv":
            path = out_dir / f"dcc_session_{stamp}.csv"
            with path.open("w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(
                    f, fieldnames=["timestamp", "layer", "event_type", "address", "summary", "raw_hex", "is_alert"]
                )
                writer.writeheader()
                for ev in reversed(self.events):
                    row = asdict(ev)
                    row.pop("is_idle", None)
                    writer.writerow(row)
        else:
            path = out_dir / f"dcc_session_{stamp}.json"
            path.write_text(json.dumps([asdict(e) for e in reversed(self.events)], indent=2), encoding="utf-8")
        ui.notify(f"Saved {len(self.events)} events to {path}", type="positive")

    @staticmethod
    def list_com_ports() -> List[str]:
        ports = [p.device for p in serial.tools.list_ports.comports()]
        return ports or ["COM3"]


app_state = SnifferApp()


@ui.page("/")
def main_page() -> None:
    ui.dark_mode().enable()

    # --- Setup Dialog ---
    with ui.dialog() as setup_dialog, ui.card().classes("w-[540px] max-w-full"):
        ui.label("Connection & Capture Setup").classes("text-lg font-bold")
        ui.label("Phase 1/2 operates in strict PASSIVE / READ-ONLY mode.").classes("text-xs text-amber-400 mb-2")

        mode_select = ui.select(
            options={
                "direct_usb": "Direct DCS52 USB (COM Port)",
                "loconet_over_tcp": "JMRI LocoNetOverTcp (TCP Socket)",
                "simulator": "Offline Simulator (Test Mode)",
            },
            value=app_state.cfg.l2_mode,
            label="Layer 2 (LocoNet) Source",
        ).classes("w-full")

        with ui.column().classes("w-full gap-2") as usb_box:
            ports = app_state.list_com_ports()
            if app_state.cfg.com_port not in ports:
                ports.append(app_state.cfg.com_port)
            com_select = ui.select(ports, value=app_state.cfg.com_port, label="Windows COM Port").classes("w-full")
            with ui.row().classes("w-full items-center gap-4"):
                baud_input = ui.number("Baud Rate", value=app_state.cfg.baud_rate, format="%.0f").classes("w-40")
                rtscts_switch = ui.switch("Hardware Flow Control (RTS/CTS)", value=app_state.cfg.rtscts)

        with ui.row().classes("w-full gap-2") as tcp_box:
            jmri_host = ui.input("JMRI Host IP", value=app_state.cfg.jmri_tcp_host).classes("flex-1")
            jmri_port = ui.number("TCP Port", value=app_state.cfg.jmri_tcp_port, format="%.0f").classes("w-32")

        def toggle_l2_boxes() -> None:
            usb_box.set_visibility(mode_select.value == "direct_usb")
            tcp_box.set_visibility(mode_select.value == "loconet_over_tcp")

        mode_select.on_value_change(lambda _: toggle_l2_boxes())
        toggle_l2_boxes()

        ui.separator().classes("my-2")
        l3_switch = ui.switch("Enable Layer 3 Passive WiThrottle Monitor (LNWI / JMRI)", value=app_state.cfg.l3_enabled)
        with ui.row().classes("w-full gap-2"):
            wt_host = ui.input("LNWI / WiThrottle IP", value=app_state.cfg.withrottle_host).classes("flex-1")
            wt_port = ui.number("Port", value=app_state.cfg.withrottle_port, format="%.0f").classes("w-32")
        ssid_note = ui.input("LNWI SSID Note (Reference Only)", value=app_state.cfg.lnwi_ssid_note).classes("w-full")
        log_dir_input = ui.input("Log Export Folder", value=app_state.cfg.log_dir).classes("w-full")

        def save_and_close() -> None:
            app_state.cfg.l2_mode = mode_select.value
            app_state.cfg.com_port = com_select.value
            app_state.cfg.baud_rate = int(baud_input.value)
            app_state.cfg.rtscts = bool(rtscts_switch.value)
            app_state.cfg.jmri_tcp_host = jmri_host.value.strip()
            app_state.cfg.jmri_tcp_port = int(jmri_port.value)
            app_state.cfg.l3_enabled = bool(l3_switch.value)
            app_state.cfg.withrottle_host = wt_host.value.strip()
            app_state.cfg.withrottle_port = int(wt_port.value)
            app_state.cfg.lnwi_ssid_note = ssid_note.value.strip()
            app_state.cfg.log_dir = log_dir_input.value.strip() or str(APP_DIR / "logs")
            save_config(app_state.cfg)
            setup_dialog.close()
            app_state.start_capture()

        with ui.row().classes("w-full justify-end gap-2 mt-3"):
            ui.button("Cancel", on_click=setup_dialog.close).props("flat")
            ui.button("Save & Connect", on_click=save_and_close, color="primary")

    # --- Persistent Top Status Bar ---
    with ui.header().classes("items-center justify-between px-4 py-2 bg-slate-900 border-b border-slate-700"):
        with ui.row().classes("items-center gap-3"):
            ui.label("DCC Protocol Sniffer").classes("text-lg font-bold text-white")
            ui.badge("PASSIVE / READ-ONLY", color="green").classes("font-mono text-xs")
            l2_badge = ui.badge("L2: Disconnected", color="grey")
            pwr_badge = ui.badge("Track: Unknown", color="grey")
            slot_badge = ui.badge("Slots: 0 / 20", color="blue")

        with ui.row().classes("items-center gap-2"):
            ui.button("Start", icon="play_arrow", on_click=app_state.start_capture, color="positive").props("dense")
            ui.button("Stop", icon="stop", on_click=app_state.stop_capture, color="negative").props("dense")
            ui.button("Setup", icon="settings", on_click=setup_dialog.open, color="primary").props("dense")

    # --- Option 1: Tabbed Workspace ---
    with ui.tabs().classes("w-full bg-slate-800") as tabs:
        tab_stream = ui.tab("Live Stream", icon="list_alt")
        tab_slots = ui.tab("DCS52 Slots (20)", icon="train")
        tab_wifi = ui.tab("WiThrottle & LNWI", icon="wifi")
        tab_switch = ui.tab("Switch & OpSw Log", icon="alt_route")

    with ui.tab_panels(tabs, value=tab_stream).classes("w-full p-4 bg-slate-950"):
        with ui.tab_panel(tab_stream):
            with ui.row().classes("w-full items-center justify-between mb-3 gap-3"):
                with ui.row().classes("items-center gap-3"):
                    addr_filter = ui.input("Filter Address (e.g. 3 or SW 14)", value=app_state.cfg.address_filter).props("dense outlined clearable").classes("w-56")
                    hide_idle = ui.checkbox("Hide Idle / ACK Noise", value=app_state.cfg.hide_idle_traffic)
                    ui.switch("Pause Display", value=False, on_change=lambda e: setattr(app_state, "paused", e.value))
                with ui.row().classes("gap-2"):
                    ui.button("Clear", icon="delete_sweep", on_click=lambda: app_state.events.clear()).props("dense flat")
                    ui.button("Export CSV", icon="download", on_click=lambda: app_state.export_logs("csv")).props("dense outline")
                    ui.button("Export JSON", icon="code", on_click=lambda: app_state.export_logs("json")).props("dense outline")

            stream_table = ui.table(
                columns=[
                    {"name": "timestamp", "label": "Time", "field": "timestamp", "align": "left"},
                    {"name": "layer", "label": "Layer", "field": "layer", "align": "left"},
                    {"name": "event_type", "label": "Type", "field": "event_type", "align": "left"},
                    {"name": "address", "label": "Address", "field": "address", "align": "left"},
                    {"name": "summary", "label": "Decoded Message", "field": "summary", "align": "left"},
                    {"name": "raw_hex", "label": "Raw Hex", "field": "raw_hex", "align": "left"},
                ],
                rows=[],
                pagination=25,
            ).classes("w-full font-mono text-xs")

        with ui.tab_panel(tab_slots):
            ui.label("DCS52 Zephyr Express 20-Slot Live State").classes("text-base font-semibold mb-2")
            slot_table = ui.table(
                columns=[
                    {"name": "slot", "label": "Slot #", "field": "slot", "align": "left"},
                    {"name": "address", "label": "Loco Addr", "field": "address", "align": "left"},
                    {"name": "status", "label": "Status", "field": "status", "align": "left"},
                    {"name": "consist", "label": "MU / Consist", "field": "consist", "align": "left"},
                    {"name": "speed_steps", "label": "Steps", "field": "speed_steps", "align": "left"},
                    {"name": "direction", "label": "Dir", "field": "direction", "align": "left"},
                    {"name": "speed", "label": "Speed", "field": "speed", "align": "left"},
                    {"name": "functions", "label": "F0-F4", "field": "functions", "align": "left"},
                    {"name": "last_seen", "label": "Last Seen", "field": "last_seen", "align": "left"},
                ],
                rows=[],
            ).classes("w-full font-mono text-xs")

        with ui.tab_panel(tab_wifi):
            ui.label("Layer 3 Passive WiThrottle / LNWI Telemetry").classes("text-base font-semibold mb-3")
            with ui.row().classes("w-full gap-4 mb-4"):
                with ui.card().classes("flex-1 bg-slate-900"):
                    ui.label("Connection Status").classes("text-xs text-slate-400")
                    wt_status_lbl = ui.label("-").classes("text-sm font-bold")
                with ui.card().classes("w-48 bg-slate-900"):
                    ui.label("Server / Protocol").classes("text-xs text-slate-400")
                    wt_ver_lbl = ui.label("-").classes("text-sm font-bold")
                with ui.card().classes("w-40 bg-slate-900"):
                    ui.label("Connect Latency").classes("text-xs text-slate-400")
                    wt_lat_lbl = ui.label("-").classes("text-sm font-bold")
                with ui.card().classes("w-40 bg-slate-900"):
                    ui.label("Heartbeat").classes("text-xs text-slate-400")
                    wt_hb_lbl = ui.label("-").classes("text-sm font-bold")

            ui.label(
                "Note: LNWI supports up to 4 concurrent Wi-Fi devices (192.168.7.1:12090 by default). "
                "When connected from this PC, 1 of the 4 LNWI device slots is used."
            ).classes("text-xs text-slate-400")

        with ui.tab_panel(tab_switch):
            ui.label("Turnout (SWITCH) & Option Switch (OpSw) History").classes("text-base font-semibold mb-2")
            switch_table = ui.table(
                columns=[
                    {"name": "timestamp", "label": "Time", "field": "timestamp", "align": "left"},
                    {"name": "address", "label": "Switch / OpSw", "field": "address", "align": "left"},
                    {"name": "summary", "label": "Action", "field": "summary", "align": "left"},
                    {"name": "raw_hex", "label": "Raw Hex", "field": "raw_hex", "align": "left"},
                ],
                rows=[],
                pagination=20,
            ).classes("w-full font-mono text-xs")

    def refresh_ui() -> None:
        l2_badge.set_text(f"L2: {app_state.l2_status}")
        pwr_badge.set_text(f"Track: {app_state.decoder.track_power}")

        active_cnt = app_state.decoder.active_slot_count
        slot_badge.set_text(f"Slots: {active_cnt} / 20")
        slot_badge.props(f'color={"red" if active_cnt >= 18 else "blue"}')

        f_txt = (addr_filter.value or "").strip().lower()
        filtered = [
            asdict(e)
            for e in app_state.events
            if (not hide_idle.value or not e.is_idle)
            and (not f_txt or f_txt in e.address.lower() or f_txt in e.summary.lower())
        ]
        stream_table.rows = filtered[:200]
        stream_table.update()

        slot_table.rows = [asdict(s) for s in app_state.decoder.slots.values()]
        slot_table.update()

        wt_status_lbl.set_text(app_state.l3_metrics["status"])
        wt_ver_lbl.set_text(f"{app_state.l3_metrics['server_type']} (v{app_state.l3_metrics['server_version']})")
        wt_lat_lbl.set_text(app_state.l3_metrics["latency_ms"])
        wt_hb_lbl.set_text(app_state.l3_metrics["heartbeat_sec"])

        switch_table.rows = [asdict(e) for e in app_state.decoder.switch_events[:100]]
        switch_table.update()

    ui.timer(0.3, refresh_ui)


if __name__ in {"__main__", "__mp_main__"}:
    multiprocessing.freeze_support()
    ui.run(host="0.0.0.0", port=8080, title="DCC Protocol Sniffer (Passive)", reload=False)
