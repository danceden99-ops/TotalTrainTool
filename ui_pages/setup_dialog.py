"""Setup dialog, split into Connection / Alerts & Sound / Roster / Logging sections."""
from nicegui import ui

import ai_settings
import winstart
from retry_policy import clamp_boot_delay
from config import APP_DIR, save_config
from roster_loader import Roster, autodetect_roster_paths
from ui_pages import network_panel
from ui_pages.common import build_roster_browser_dialog


def _num(widget, default, cast=float):
    try:
        return cast(widget.value) if widget.value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def build(app, on_run_wizard=None):
    cfg = app.cfg
    is_local = ai_settings.is_local_client()
    with ui.dialog() as dialog, ui.card().classes("w-[640px] max-w-full"):
        ui.label("Setup").classes("text-lg font-bold")
        ui.label("Strictly PASSIVE / READ-ONLY: nothing is ever transmitted to the layout.") \
            .classes("text-xs text-amber-400 mb-1")

        with ui.tabs().classes("w-full") as tabs:
            t_conn = ui.tab("Connection")
            t_alert = ui.tab("Alerts & Sound")
            t_roster = ui.tab("Roster")
            t_log = ui.tab("Logging")
            t_ai = ui.tab("AI Assistant")
            t_sys = ui.tab("System")

        with ui.tab_panels(tabs, value=t_conn).classes("w-full"):
            # ------------------------------------------------------------ connection
            with ui.tab_panel(t_conn).classes("gap-2"):
                mode_select = ui.select(
                    options={
                        "disabled": "Disabled (no Layer 2 source - select one to start)",
                        "direct_usb": "Direct DCS52 USB (COM Port)",
                        "loconet_over_tcp": "JMRI LocoNetOverTcp (TCP Socket)",
                        "simulator": "Offline Simulator (Test Mode)",
                    },
                    value=cfg.l2_mode, label="Layer 2 (LocoNet) Source",
                ).classes("w-full")

                with ui.column().classes("w-full gap-2") as usb_box:
                    ports = app.list_com_ports()
                    if cfg.com_port not in ports:
                        ports.append(cfg.com_port)
                    com_select = ui.select(ports, value=cfg.com_port, label="Windows COM Port").classes("w-full")
                    with ui.row().classes("w-full items-center gap-4"):
                        baud_input = ui.number("Baud Rate", value=cfg.baud_rate, format="%.0f").classes("w-40")
                        rtscts_switch = ui.switch("Hardware Flow Control (RTS/CTS)", value=cfg.rtscts)

                with ui.row().classes("w-full gap-2") as tcp_box:
                    jmri_host = ui.input("JMRI Host IP", value=cfg.jmri_tcp_host).classes("flex-1")
                    jmri_port = ui.number("TCP Port", value=cfg.jmri_tcp_port, format="%.0f").classes("w-32")

                def toggle_boxes() -> None:
                    usb_box.set_visibility(mode_select.value == "direct_usb")
                    tcp_box.set_visibility(mode_select.value == "loconet_over_tcp")

                mode_select.on_value_change(lambda _: toggle_boxes())
                toggle_boxes()

                ui.separator()
                l3_switch = ui.switch("Enable Layer 3 Passive WiThrottle Monitor (LNWI / JMRI)", value=cfg.l3_enabled)
                with ui.row().classes("w-full gap-2"):
                    wt_host = ui.input("LNWI / WiThrottle IP", value=cfg.withrottle_host).classes("flex-1")
                    wt_port = ui.number("Port", value=cfg.withrottle_port, format="%.0f").classes("w-32")
                ssid_note = ui.input("LNWI SSID Note (Reference Only)", value=cfg.lnwi_ssid_note).classes("w-full")
                with ui.row().classes("w-full gap-2"):
                    other_dev = ui.number("Other devices on the LNWI (you enter this)", value=cfg.lnwi_other_devices,
                                          min=0, format="%.0f").classes("flex-1")
                    dev_limit = ui.number("LNWI device limit", value=cfg.lnwi_device_limit, min=1,
                                          format="%.0f").classes("w-40")
                network_panel.build(ssid_note, wt_host, wt_port, lambda: dialog.value)

            # ------------------------------------------------------------ alerts
            with ui.tab_panel(t_alert).classes("gap-2"):
                ui.label("Slot starvation").classes("text-sm font-semibold")
                with ui.row().classes("w-full gap-2"):
                    slot_warn = ui.number("Warning at slots in use", value=cfg.slot_warn_threshold, min=1, max=20,
                                          format="%.0f").classes("flex-1")
                    slot_crit = ui.number("Critical at slots in use", value=cfg.slot_crit_threshold, min=1, max=20,
                                          format="%.0f").classes("flex-1")
                with ui.row().classes("w-full gap-2"):
                    steal_n = ui.number("Steal contention: count", value=cfg.steal_contention_count, min=2,
                                        format="%.0f").classes("flex-1")
                    steal_w = ui.number("... within (s)", value=cfg.steal_contention_window_s, min=5,
                                        format="%.0f").classes("flex-1")
                ui.separator()
                ui.label("Occupancy & transponding").classes("text-sm font-semibold")
                link_sw = ui.switch("Treat transponding zone N and sensor N as the same section",
                                    value=cfg.link_zone_to_sensor)
                uncmd_sw = ui.switch("Alert on occupancy with no recent commanded motion", value=cfg.uncommanded_occ_alert)
                with ui.row().classes("w-full gap-2"):
                    unc_win = ui.number("'Recent motion' window (s)", value=cfg.uncommanded_window_s, min=1,
                                        format="%.0f").classes("flex-1")
                    settle = ui.number("Settle time before judging (s)", value=cfg.occ_settle_s, min=0.5,
                                       format="%.1f").classes("flex-1")
                with ui.row().classes("w-full gap-2"):
                    grace = ui.number("Ignore occupancy at start (s)", value=cfg.occ_startup_grace_s, min=0,
                                      format="%.0f").classes("flex-1")
                    t_loss = ui.number("Moving loco unseen for (s)", value=cfg.transponding_loss_s, min=3,
                                       format="%.0f").classes("flex-1")
                    t_clear = ui.number("Zone clear w/o exit (s)", value=cfg.transponding_clear_wait_s, min=1,
                                        format="%.0f").classes("flex-1")
                ui.separator()
                ui.label("L2 <-> L3 correlation & display").classes("text-sm font-semibold")
                with ui.row().classes("w-full gap-2"):
                    sync_to = ui.number("Counterpart expected within (s)", value=cfg.sync_timeout_s, min=0.5,
                                        format="%.1f").classes("flex-1")
                    collapse = ui.number("Merge repeated alerts within (s)", value=cfg.alert_collapse_s, min=5,
                                         format="%.0f").classes("flex-1")
                with ui.row().classes("w-full gap-2"):
                    strip_lines = ui.number("Overview alert strip lines (1-4)", value=cfg.alert_strip_lines,
                                            min=1, max=4, format="%.0f").classes("flex-1")
                    sound_def = ui.switch("Browser beep on by default", value=cfg.alert_sound_enabled)

            # ------------------------------------------------------------ roster
            with ui.tab_panel(t_roster).classes("gap-2"):
                ui.label("JMRI roster (read-only). Accepts the JMRI folder, a roster.xml, a JMRI .roster/.zip export, "
                         "a copied roster folder, or an exported .csv / .json file.").classes("text-xs text-slate-400")
                open_roster_browser = build_roster_browser_dialog(lambda p: setattr(roster_path, "value", p))
                with ui.row().classes("w-full items-center gap-2"):
                    roster_path = ui.input("Roster path", value=cfg.jmri_roster_path).classes("flex-1")
                    ui.button(
                        "Browse...",
                        icon="folder_open",
                        on_click=lambda: open_roster_browser(
                            (roster_path.value or "").strip()
                            or (autodetect_roster_paths() or [""])[0]
                        ),
                    ).props("dense outline")

                def detect() -> None:
                    paths = autodetect_roster_paths()
                    if paths:
                        roster_path.value = paths[0]
                        ui.notify(f"Found: {paths[0]}", type="positive")
                    else:
                        ui.notify("No JMRI roster found in the usual places. Use Browse... to locate it.", type="warning")

                def test_load() -> None:
                    tmp = Roster()
                    n = tmp.load(roster_path.value or "")
                    ui.notify(f"{n} locomotives" + (f" - {tmp.errors[0]}" if tmp.errors else ""),
                              type="warning" if tmp.errors or n == 0 else "positive")

                with ui.row().classes("gap-2"):
                    ui.button("Auto-detect", icon="search", on_click=detect).props("dense outline")
                    ui.button("Test load", icon="rule", on_click=test_load).props("dense outline")
                ui.separator()
                json_url = ui.input("JMRI web server roster URL (optional, read-only HTTP GET)",
                                    value=cfg.jmri_json_url).classes("w-full")
                ui.label("Used by the Roster page 'Sync from JMRI web server' button only.") \
                    .classes("text-xs text-slate-500")

            # ------------------------------------------------------------ logging
            with ui.tab_panel(t_log).classes("gap-2"):
                log_dir_input = ui.input("Log Export Folder", value=cfg.log_dir).classes("w-full")
                log_level_select = ui.select(
                    options={
                        "verbose": "Verbose (All Packets)",
                        "normal": "Normal (Skip Idle / ACK Noise)",
                        "alerts": "Alerts & Power Only",
                        "off": "Off (Disable Logging)",
                    },
                    value=cfg.log_level, label="Logging Verbosity",
                ).classes("w-full")
                with ui.row().classes("w-full gap-2 items-center"):
                    max_msgs = ui.number("Auto-Reset After (Messages)", value=cfg.max_log_messages, min=100,
                                         format="%.0f").classes("flex-1")
                    max_mb = ui.number("Max Log Disk Cap (MB)", value=cfg.max_log_file_mb, min=1,
                                       format="%.1f").classes("w-44")
                auto_export = ui.switch("Auto-save CSV before auto-reset", value=cfg.auto_export_on_reset)
                cont_log = ui.switch("Continuously log every event and alert to daily files", value=cfg.continuous_logging)
                ui.label("Writes dcc_stream_<date>.csv and dcc_alertlog_<date>.csv, rotated by size and trimmed to the disk "
                         "cap above (oldest first). If the folder is cloud-synced (Google Drive), the sync client will "
                         "re-upload the growing file; a local folder avoids that.").classes("text-xs text-slate-400")
                max_csv = ui.number("Max stored CSV size (MB) for dcc_stream / dcc_alert files (0 = no limit)",
                                    value=cfg.max_csv_storage_mb, min=0, format="%.0f").classes("w-full")
                ui.label("Checked every few minutes. When the files in the log folder exceed this, you are alerted and "
                         "asked before the oldest files are deleted (see Housekeeping). While a limit is set, nothing "
                         "is deleted automatically.").classes("text-xs text-slate-400")
                max_alerts = ui.number("Alert history size", value=cfg.max_alerts, min=50, format="%.0f").classes("w-44")

            # ------------------------------------------------------------ AI assistant (optional key)
            with ui.tab_panel(t_ai).classes("gap-2"):
                ai = ai_settings.build(cfg, is_local)

            # ------------------------------------------------------------ system (Windows integration)
            with ui.tab_panel(t_sys).classes("gap-2"):
                try:
                    import pystray  # noqa: F401
                    from PIL import Image  # noqa: F401
                    tray_ok = True
                except Exception:
                    tray_ok = False
                tray_sw = ui.switch("Run as a Windows tray app (takes effect the next time TotalTrainTool starts)",
                                    value=cfg.run_as_tray)
                ui.label("The tray icon runs the web server in the background and shows status: RED = Layer 2 not "
                         "connected, YELLOW = Layer 2 OK but Layer 3 or roster missing, GREEN = Layer 2, Layer 3 and "
                         "roster all good. Double-click opens the web interface; right-click for Start/Stop server, "
                         "Open configuration folder and Quit. The icon is pinned to the taskbar tray area by default "
                         "(Windows 11, packaged .exe).").classes("text-xs text-slate-400")
                if not tray_ok:
                    ui.label("Tray mode needs the 'pystray' and 'Pillow' packages (pip install pystray pillow). "
                             "Until they are installed the app starts normally.").classes("text-xs text-amber-400")
                boot_sw = ui.switch("Start TotalTrainTool when I sign in to Windows", value=winstart.is_boot_enabled())
                ui.label("Off by default. Adds / removes a per-user startup entry; no administrator rights needed.") \
                    .classes("text-xs text-slate-400")
                boot_delay = ui.number("Start-up delay after Windows sign-in (seconds)",
                                       value=int(cfg.boot_delay_sec or 0), min=0, max=600, step=5,
                                       format="%.0f").classes("w-72")
                ui.label("Seconds to wait after you sign in to Windows before TotalTrainTool starts listening. 0 (the default) means "
                         "no wait. A delay gives JMRI or other programs that also start with Windows time to start first, "
                         "for example so JMRI can claim the Digitrax USB port. It applies only to starts from Windows "
                         "sign-in, not when you open the program yourself.").classes("text-xs text-slate-400")

        async def save_and_close() -> None:
            err = ai.validate()
            if err:
                ui.notify("The AI key was not saved: " + err, type="warning")
                return
            cfg.l2_mode = mode_select.value
            cfg.com_port = com_select.value
            cfg.baud_rate = _num(baud_input, cfg.baud_rate, int)
            cfg.rtscts = bool(rtscts_switch.value)
            cfg.jmri_tcp_host = (jmri_host.value or "").strip()
            cfg.jmri_tcp_port = _num(jmri_port, cfg.jmri_tcp_port, int)
            cfg.l3_enabled = bool(l3_switch.value)
            cfg.withrottle_host = (wt_host.value or "").strip()
            cfg.withrottle_port = _num(wt_port, cfg.withrottle_port, int)
            cfg.lnwi_ssid_note = (ssid_note.value or "").strip()
            cfg.lnwi_other_devices = max(0, _num(other_dev, cfg.lnwi_other_devices, int))
            cfg.lnwi_device_limit = max(1, _num(dev_limit, cfg.lnwi_device_limit, int))

            cfg.slot_warn_threshold = _num(slot_warn, cfg.slot_warn_threshold, int)
            cfg.slot_crit_threshold = max(cfg.slot_warn_threshold, _num(slot_crit, cfg.slot_crit_threshold, int))
            cfg.steal_contention_count = max(2, _num(steal_n, cfg.steal_contention_count, int))
            cfg.steal_contention_window_s = _num(steal_w, cfg.steal_contention_window_s)
            cfg.link_zone_to_sensor = bool(link_sw.value)
            cfg.uncommanded_occ_alert = bool(uncmd_sw.value)
            cfg.uncommanded_window_s = _num(unc_win, cfg.uncommanded_window_s)
            cfg.occ_settle_s = _num(settle, cfg.occ_settle_s)
            cfg.occ_startup_grace_s = _num(grace, cfg.occ_startup_grace_s)
            cfg.transponding_loss_s = _num(t_loss, cfg.transponding_loss_s)
            cfg.transponding_clear_wait_s = _num(t_clear, cfg.transponding_clear_wait_s)
            cfg.sync_timeout_s = _num(sync_to, cfg.sync_timeout_s)
            cfg.alert_collapse_s = _num(collapse, cfg.alert_collapse_s)
            cfg.alert_strip_lines = min(4, max(1, _num(strip_lines, cfg.alert_strip_lines, int)))
            cfg.alert_sound_enabled = bool(sound_def.value)

            cfg.jmri_roster_path = (roster_path.value or "").strip()
            cfg.jmri_json_url = (json_url.value or "").strip()

            cfg.log_dir = (log_dir_input.value or "").strip() or str(APP_DIR / "logs")
            cfg.log_level = log_level_select.value
            cfg.max_log_messages = max(100, _num(max_msgs, 2000, int))
            cfg.max_log_file_mb = max(1.0, _num(max_mb, 10.0))
            cfg.auto_export_on_reset = bool(auto_export.value)
            cfg.max_csv_storage_mb = max(0.0, _num(max_csv, cfg.max_csv_storage_mb))
            cfg.max_alerts = max(50, _num(max_alerts, cfg.max_alerts, int))

            new_key = ai.apply()

            cfg.run_as_tray = bool(tray_sw.value)
            cfg.run_at_boot = bool(boot_sw.value)
            cfg.boot_delay_sec = clamp_boot_delay(boot_delay.value)
            if not winstart.set_boot(cfg.run_at_boot) and cfg.run_at_boot:
                ui.notify("Could not change the Windows startup entry.", type="warning")

            save_config(cfg)
            app.set_continuous_logging(bool(cont_log.value))
            app.engine.log.max_alerts = cfg.max_alerts
            app.engine.log.collapse_s = cfg.alert_collapse_s
            dialog.close()
            app.reload_roster()
            app.check_csv_limit(force=True)
            app.start_capture()
            await ai.finish(new_key)
            if ai.enabled_changed():
                ui.navigate.reload()                  # the menu is built at page load: show AI Assist on or off

        with ui.row().classes("w-full justify-between items-center mt-3"):
            if on_run_wizard:
                ui.button(
                    "Run Setup Wizard",
                    icon="auto_fix_high",
                    on_click=lambda: (dialog.close(), on_run_wizard()),
                ).props("flat no-caps")
            else:
                ui.label("")
            with ui.row().classes("gap-2"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button("Save & Connect", on_click=save_and_close, color="primary")
    return dialog
