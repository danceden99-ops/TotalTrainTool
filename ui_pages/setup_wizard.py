"""First-Run Setup Wizard: probes Layer 2, Layer 3 and the Roster, then offers the optional AI key, Windows tray and
startup choices and the logging defaults."""
import asyncio
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

from nicegui import ui

import ai_providers
import ai_settings
import jmri_info
from retry_policy import clamp_boot_delay
import winstart
from config import APP_DIR, save_config
from setup_probe import add_firewall_rule, connect_wifi_ssid, probe_all, probe_log_summary
from ui_pages.common import build_roster_browser_dialog

log = logging.getLogger("totaltraintool")


def build(app_state):
    cfg = app_state.cfg
    probe_data: Dict[str, Any] = {}
    is_local = ai_settings.is_local_client()

    open_roster_browser = build_roster_browser_dialog(lambda p: setattr(roster_path_in, "value", p))

    def open_browser() -> None:
        start = (roster_path_in.value or "").strip() or str(Path.home())
        open_roster_browser(start)

    # ------------------------------------------------------------------ Wizard Dialog
    with ui.dialog().props("persistent") as dialog, ui.card().classes("w-[700px] max-w-full"):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("TotalTrainTool First-Run Setup Wizard").classes("text-lg font-bold")
            ui.badge("PASSIVE / READ-ONLY", color="green").classes("font-mono text-xs")
        ui.label(
            "No sniffer_config.json was found. This wizard probes your PC for LocoNet, WiThrottle/LNWI, "
            "and JMRI Roster sources, then lets you choose optional AI, Windows tray and startup settings and sets up "
            "passive logging."
        ).classes("text-xs text-slate-400 mb-2")

        probe_status_lbl = ui.label("Probing hardware and local services...").classes("text-xs text-amber-300")

        with ui.stepper().props("vertical").classes("w-full") as stepper:
            # ========================================================== STEP 1: Layer 2
            with ui.step("Layer 2: LocoNet Source"):
                ui.label(
                    "Choose how TotalTrainTool receives Digitrax LocoNet traffic (read-only):"
                ).classes("text-sm font-semibold")
                ui.label(
                    "• Direct DCS52 USB (COM Port): Plugs directly into the DCS52 rear USB port (or PR3/PR4). "
                    "Windows allows only one app per COM port, so JMRI must not be using it.\n"
                    "• JMRI LocoNetOverTcp: Connects to JMRI's LocoNetOverTcp Server (default 127.0.0.1:1234) "
                    "so JMRI and TotalTrainTool can run together. Start JMRI first so it can claim the USB port.\n"
                    "• Offline Simulator: Generates synthetic LocoNet traffic for testing without layout hardware."
                ).classes("text-xs text-slate-300 whitespace-pre-line mb-2")

                l2_discovery_box = ui.column().classes("w-full bg-slate-900 border border-slate-700 rounded p-2 gap-1 mb-2")
                l2_advice_box = ui.column().classes("w-full gap-1 mb-2")

                l2_mode = ui.radio(
                    {
                        "disabled": "Disabled (decide later)",
                        "direct_usb": "Direct DCS52 USB (COM Port)",
                        "loconet_over_tcp": "JMRI LocoNetOverTcp (TCP Socket)",
                        "simulator": "Offline Simulator (Test Mode)",
                    },
                    value=cfg.l2_mode,
                ).classes("w-full")

                with ui.column().classes("w-full gap-2 mt-1") as usb_box:
                    com_select = ui.select(sorted({"COM3", cfg.com_port or "COM3"}), value=cfg.com_port or "COM3",
                                           label="USB COM Port", with_input=True) \
                        .classes("w-full")
                    with ui.row().classes("w-full items-center gap-4"):
                        baud_in = ui.number("Baud Rate", value=cfg.baud_rate, format="%.0f").classes("w-36")
                        rtscts_sw = ui.switch("Hardware Flow Control (RTS/CTS)", value=cfg.rtscts)

                with ui.row().classes("w-full gap-2 mt-1") as tcp_box:
                    jmri_host_in = ui.input("JMRI Host IP", value=cfg.jmri_tcp_host).classes("flex-1")
                    jmri_port_in = ui.number("TCP Port", value=cfg.jmri_tcp_port, format="%.0f").classes("w-32")

                def sync_l2_visibility() -> None:
                    usb_box.set_visibility(l2_mode.value == "direct_usb")
                    tcp_box.set_visibility(l2_mode.value == "loconet_over_tcp")

                l2_mode.on_value_change(lambda _: sync_l2_visibility())
                sync_l2_visibility()

                with ui.stepper_navigation():
                    ui.button("Re-scan", icon="refresh", on_click=lambda: run_probes()).props("flat")
                    ui.button("Next", on_click=stepper.next, color="primary")

            # ========================================================== STEP 2: Layer 3
            with ui.step("Layer 3: WiThrottle / LNWI (Optional)"):
                ui.label(
                    "Optional: enter a connection to either the Digitrax LNWI Wi-Fi (192.168.7.1:12090) or a JMRI "
                    "WiThrottle server (this PC, 127.0.0.1:12090, or another computer). The program only listens, for "
                    "track power, turnouts, heartbeat latency, and 4-device capacity limits (the capacity limit applies "
                    "to the LNWI only)."
                ).classes("text-xs text-slate-300 mb-1")
                ui.label(
                    "Note: Connecting this PC to an LNWI uses 1 of its 4 Wi-Fi client slots. "
                    "If you already capture Layer 2, you can skip this step and still see phone throttle commands on LocoNet."
                ).classes("text-xs text-amber-300 mb-2")

                l3_discovery_box = ui.column().classes("w-full bg-slate-900 border border-slate-700 rounded p-2 gap-1 mb-2")
                l3_advice_box = ui.column().classes("w-full gap-1 mb-2")

                l3_choice = ui.radio(
                    {
                        "skip": "Skip Layer 3 (Disabled)",
                        "lnwi": "Connect to the Digitrax LNWI Wi-Fi (192.168.7.1:12090)",
                        "jmri": "Connect to the JMRI WiThrottle server on this PC (127.0.0.1:12090)",
                        "custom": "Enter a different WiThrottle server address / port",
                    },
                    value="skip",
                ).classes("w-full")

                with ui.row().classes("w-full gap-2 mt-1") as l3_addr_box:
                    wt_host_in = ui.input("WiThrottle Host IP", value=cfg.withrottle_host).classes("flex-1")
                    wt_port_in = ui.number("Port", value=cfg.withrottle_port, format="%.0f").classes("w-32")

                with ui.column().classes("w-full gap-2 mt-1 p-2 rounded bg-slate-900 border border-slate-700") as lnwi_wifi_box:
                    ui.label("LNWI Wi-Fi Network (Optional)").classes("text-xs font-bold text-slate-200")
                    wifi_warn_lbl = ui.label(
                        "WARNING: If this PC has only a single Wi-Fi connection (no second Wi-Fi adapter and no "
                        "Ethernet cable), connecting to the LNWI network will cause you to lose connectivity to your "
                        "local LAN and the Internet until you switch back."
                    ).classes("text-xs text-amber-200 bg-amber-950 border border-amber-700 rounded p-2")
                    with ui.row().classes("w-full items-center gap-2"):
                        wifi_select = ui.select([], label="Visible Wi-Fi Networks (LNWI listed first)", with_input=True) \
                            .classes("flex-1")
                        ui.button("Scan Wi-Fi", icon="wifi_find", on_click=lambda: run_probes()).props("dense outline")
                        wifi_conn_btn = ui.button("Connect", icon="wifi", color="primary").props("dense")

                    async def connect_selected_wifi() -> None:
                        ssid = (wifi_select.value or "").strip()
                        if not ssid:
                            ui.notify("Select a Wi-Fi network first.", type="warning")
                            return
                        wifi_conn_btn.disable()
                        try:
                            ok, msg = await asyncio.to_thread(connect_wifi_ssid, ssid)
                            log.info("SETUP Wi-Fi connect request: %s", "sent" if ok else "failed")
                            ui.notify(msg, type="positive" if ok else "warning", timeout=6000)
                            if ok:
                                await asyncio.sleep(2.0)
                                await run_probes()
                        finally:
                            wifi_conn_btn.enable()

                    wifi_conn_btn.on_click(connect_selected_wifi)

                def sync_l3_visibility() -> None:
                    if l3_choice.value == "lnwi":
                        wt_host_in.value = "192.168.7.1"
                        wt_port_in.value = 12090
                    elif l3_choice.value == "jmri":
                        wt_host_in.value = "127.0.0.1"
                        wt_port_in.value = int((probe_data.get("jmri_wt") or {}).get("port") or 12090)
                    l3_addr_box.set_visibility(l3_choice.value != "skip")
                    lnwi_wifi_box.set_visibility(l3_choice.value == "lnwi")

                l3_choice.on_value_change(lambda _: sync_l3_visibility())
                sync_l3_visibility()

                with ui.stepper_navigation():
                    ui.button("Back", on_click=stepper.previous).props("flat")
                    ui.button("Re-scan", icon="refresh", on_click=lambda: run_probes()).props("flat")
                    ui.button("Skip Step", on_click=lambda: (setattr(l3_choice, "value", "skip"), stepper.next())).props("flat")
                    ui.button("Next", on_click=stepper.next, color="primary")

            # ========================================================== STEP 3: Roster
            with ui.step("JMRI Roster (Optional)"):
                ui.label(
                    "Links DCC locomotive addresses to their roster names, thumbnails, function labels (F0-F28), "
                    "CV29 speed-step capabilities, and transponding settings."
                ).classes("text-xs text-slate-300 mb-2")

                roster_discovery_box = ui.column().classes("w-full bg-slate-900 border border-slate-700 rounded p-2 gap-1 mb-2")
                roster_advice_box = ui.column().classes("w-full gap-1 mb-2")

                roster_choice = ui.radio(
                    {
                        "skip": "Skip Roster Setup",
                        "local": "Load from Local JMRI Roster Folder / File",
                        "web": "Sync from the JMRI Web Server (read-only)",
                    },
                    value="skip",
                ).classes("w-full")

                with ui.column().classes("w-full gap-2 mt-1") as roster_local_box:
                    detected_roster_select = ui.select([], label="Discovered Roster Locations").classes("w-full")
                    with ui.row().classes("w-full items-center gap-2"):
                        roster_path_in = ui.input(
                            "Roster Folder, roster.xml, .roster/.zip, or .csv/.json",
                            value=cfg.jmri_roster_path,
                        ).classes("flex-1")
                        ui.button("Browse...", icon="folder_open", on_click=open_browser).props("outline")

                    def on_detected_pick(e) -> None:
                        if e.value:
                            roster_path_in.value = e.value

                    detected_roster_select.on_value_change(on_detected_pick)

                with ui.column().classes("w-full gap-2 mt-1") as roster_web_box:
                    roster_url_in = ui.input("JMRI Web Server JSON Roster URL", value=cfg.jmri_json_url).classes("w-full")

                def sync_roster_visibility() -> None:
                    roster_local_box.set_visibility(roster_choice.value == "local")
                    roster_web_box.set_visibility(roster_choice.value == "web")

                roster_choice.on_value_change(lambda _: sync_roster_visibility())
                sync_roster_visibility()

                with ui.stepper_navigation():
                    ui.button("Back", on_click=stepper.previous).props("flat")
                    ui.button("Re-scan", icon="refresh", on_click=lambda: run_probes()).props("flat")
                    ui.button("Skip Step", on_click=lambda: (setattr(roster_choice, "value", "skip"), stepper.next())).props("flat")
                    ui.button("Next", on_click=stepper.next, color="primary")

            # ========================================================== STEP 4: AI assistant (optional)
            with ui.step("AI Assistant (Optional)"):
                ai = ai_settings.build(cfg, is_local, on_disable=lambda: stepper.next())
                with ui.stepper_navigation():
                    ui.button("Back", on_click=stepper.previous).props("flat")
                    ui.button("Skip Step", on_click=lambda: (ai.reset(), stepper.next())).props("flat")
                    ui.button("Next", on_click=stepper.next, color="primary")

            # ========================================================== STEP 5: Windows integration (optional)
            with ui.step("Windows Tray & Startup (Optional)"):
                try:
                    import pystray  # noqa: F401
                    from PIL import Image  # noqa: F401
                    tray_ok = True
                except Exception:
                    tray_ok = False
                ui.label("Both are off by default. You can change them later in Setup > System.") \
                    .classes("text-xs text-slate-300 mb-1")
                tray_sw = ui.switch("Run as a Windows tray app (takes effect the next time TotalTrainTool starts)",
                                    value=cfg.run_as_tray)
                ui.label("The tray icon runs the web server in the background and shows status: RED = Layer 2 not "
                         "connected, YELLOW = Layer 2 OK but Layer 3 or roster missing, GREEN = all good. Double-click "
                         "opens the web interface; right-click for Start/Stop server, Open configuration folder and "
                         "Quit.").classes("text-xs text-slate-400")
                if not tray_ok:
                    ui.label("Tray mode needs the 'pystray' and 'Pillow' packages. Until they are installed the app "
                             "starts normally.").classes("text-xs text-amber-400")
                boot_sw = ui.switch("Start TotalTrainTool when I sign in to Windows", value=winstart.is_boot_enabled())
                ui.label("Adds a per-user startup entry; no administrator rights needed.").classes("text-xs text-slate-400")
                boot_delay_in = ui.number("Start-up delay after Windows sign-in (seconds)",
                                          value=int(cfg.boot_delay_sec or 0), min=0, max=600, step=5,
                                          format="%.0f").classes("w-72")
                boot_delay_in.bind_enabled_from(boot_sw, "value")
                ui.label("Seconds to wait after you sign in to Windows before TotalTrainTool starts listening. 0 (the default) means "
                         "no wait. A delay gives JMRI or other programs that also start with Windows time to start first, "
                         "for example so JMRI can claim the Digitrax USB port. It applies only to starts from Windows "
                         "sign-in, not when you open the program yourself.").classes("text-xs text-slate-400")
                ui.label("Press Next to accept the default of 0 (no delay), or enter a number of seconds (0 to 600). "
                         "If TotalTrainTool starts before JMRI it keeps looking for JMRI's servers for 5 minutes, so a "
                         "delay is mainly useful when JMRI must claim the USB port first.").classes("text-xs text-slate-400")
                with ui.stepper_navigation():
                    ui.button("Back", on_click=stepper.previous).props("flat")
                    ui.button("Skip Step", on_click=lambda: (setattr(tray_sw, "value", False),
                                                             setattr(boot_sw, "value", False), stepper.next())).props("flat")
                    ui.button("Next", on_click=stepper.next, color="primary")

            # ========================================================== STEP 6: Logging
            with ui.step("Logging & Finish"):
                ui.label(
                    "Configure automatic passive logging. By default, logging is ON and continuous CSV saving "
                    "is enabled up to your disk cap."
                ).classes("text-xs text-slate-300 mb-2")

                log_level_sel = ui.select(
                    options={
                        "verbose": "Verbose — Log All Packets (Recommended)",
                        "normal": "Normal — Skip Idle / ACK Noise",
                        "alerts": "Alerts & Power Only",
                        "off": "Off — Disable Logging",
                    },
                    value="verbose",
                    label="Logging Verbosity",
                ).classes("w-full")

                cont_csv_sw = ui.switch(
                    "Continuous CSV file saving ON (appends daily dcc_stream_YYYYMMDD.csv & dcc_alertlog_YYYYMMDD.csv)",
                    value=True,
                )
                auto_export_sw = ui.switch(
                    "Auto-save session CSV before in-memory log resets",
                    value=True,
                )
                with ui.row().classes("w-full gap-2"):
                    max_mb_in = ui.number("Max Log Disk Cap (MB)", value=10.0, min=1, format="%.1f").classes("w-48")
                    max_msgs_in = ui.number("In-Memory Reset After (Msgs)", value=2000, min=100, format="%.0f").classes("flex-1")
                log_dir_in = ui.input("Log Export Folder", value=cfg.log_dir or str(APP_DIR / "logs")).classes("w-full")

                with ui.column().classes("w-full gap-1 mt-2 p-2 rounded bg-slate-900 border border-slate-700"):
                    ui.label("Windows Firewall — Remote Browser Access (Port 8080)").classes("text-xs font-bold text-slate-200")
                    ui.label(
                        "Optional: Allows phones/tablets on your Private home Wi-Fi to view TotalTrainTool at "
                        "http://<pc-ip>:8080. Adding this rule requires Administrator privileges and will trigger "
                        "a Windows UAC confirmation prompt."
                    ).classes("text-xs text-slate-400")
                    with ui.row().classes("w-full items-center justify-between gap-2 mt-1"):
                        fw_status_lbl = ui.label("Checking firewall rule...").classes("text-xs font-mono text-slate-300")
                        fw_add_btn = ui.button("Add Firewall Rule (Port 8080)", icon="security", color="primary").props("dense outline")

                    async def do_add_firewall() -> None:
                        fw_add_btn.disable()
                        ok = False
                        try:
                            ok, msg = await asyncio.to_thread(add_firewall_rule, 8080)
                            ui.notify(msg, type="positive" if ok else "warning", timeout=6000)
                            if ok:
                                fw_status_lbl.set_text("Inbound TCP port 8080 (Private): Allowed")
                                fw_status_lbl.classes("text-xs font-mono text-emerald-300", remove="text-amber-300 text-slate-300")
                                fw_add_btn.disable()
                        finally:
                            if not ok:
                                fw_add_btn.enable()

                    fw_add_btn.on_click(do_add_firewall)

                with ui.stepper_navigation():
                    ui.button("Back", on_click=stepper.previous).props("flat")
                    finish_btn = ui.button("Finish & Start Capture", icon="check", color="positive")

        # ------------------------------------------------------------------ Probing & Rendering
        ADVICE_COLOURS = {"ok": "text-emerald-300", "warn": "text-amber-300", "info": "text-slate-300"}

        def _render_advice(res: Dict[str, Any]) -> None:
            """Advice from what JMRI is set up to do (read from its files) and what answered the port probes."""
            items = jmri_info.build_advice(res["jmri"], res) if res.get("jmri") is not None else []
            if items:
                log.info(jmri_info.advice_log_line(items))
                if any(x.code == "usb_and_no_servers" for x in items):
                    log.warning("JMRI SETUP WARNING: JMRI uses the DCS52 over USB with no LocoNetOverTcp or WiThrottle "
                                "server turned on; JMRI should not run alongside TotalTrainTool this way")
            for where, box in (("l2", l2_advice_box), ("l3", l3_advice_box), ("roster", roster_advice_box)):
                box.clear()
                mine = [a for a in items if a.where == where or (where == "l2" and a.where == "general")]
                if not mine:
                    continue
                with box:
                    ui.label("JMRI on this PC:").classes("text-xs font-bold text-slate-200")
                    for a in mine:
                        ui.label("• " + a.text).classes(f"text-xs {ADVICE_COLOURS.get(a.level, 'text-slate-300')}")

        def _apply_probe_results(res: Dict[str, Any]) -> None:
            probe_data.clear()
            probe_data.update(res)
            log.info(probe_log_summary(res))
            if res.get("jmri") is not None:
                log.info(jmri_info.log_summary(res["jmri"]))

            # --- Layer 2 discovery UI
            ports = res.get("com_ports", [])
            jmri_tcp = res.get("jmri_tcp", {})
            l2_discovery_box.clear()
            with l2_discovery_box:
                ui.label("Discovered Layer 2 Interfaces:").classes("text-xs font-bold text-slate-200")
                if ports:
                    for p in ports:
                        if p.get("is_digitrax") and p.get("accessible"):
                            color = "text-emerald-300"
                        elif p.get("is_digitrax") or p.get("is_usb_serial"):
                            color = "text-amber-300"
                        else:
                            color = "text-slate-400"
                        ui.label(f"• {p['device']}: {p['description']} [{p['status']}]").classes(f"text-xs font-mono {color}")
                else:
                    ui.label("• No USB / Serial COM ports detected.").classes("text-xs text-slate-400")
                tcp_msg = jmri_tcp.get("msg") or ("Verified JMRI LocoNetOverTcp" if jmri_tcp.get("ok") else "Not listening")
                tcp_color = (
                    "text-emerald-300"
                    if jmri_tcp.get("ok")
                    else "text-amber-300" if "Port open" in tcp_msg else "text-slate-400"
                )
                ui.label(f"• localhost:1234 (JMRI LocoNetOverTcp): {tcp_msg}").classes(f"text-xs font-mono {tcp_color}")

            port_names = [p["device"] for p in ports] or ["COM3"]
            com_select.options = port_names
            digitrax_ports = [p["device"] for p in ports if p.get("is_digitrax") and p.get("accessible")]
            avail_ports = [p["device"] for p in ports if p.get("accessible")]
            if digitrax_ports:
                com_select.value = digitrax_ports[0]
            elif avail_ports:
                com_select.value = avail_ports[0]
            elif port_names:
                com_select.value = port_names[0]
            com_select.update()

            # Smart default for L2 mode based on verified discovery only
            if jmri_tcp.get("ok"):
                l2_mode.value = "loconet_over_tcp"
                jmri_host_in.value = "127.0.0.1"
                jmri_port_in.value = int(jmri_tcp.get("port") or 1234)
            elif digitrax_ports:
                l2_mode.value = "direct_usb"
            else:
                l2_mode.value = "disabled"      # never silently fall back to scripted test traffic
            sync_l2_visibility()

            # --- Layer 3 discovery UI
            lnwi = res.get("lnwi", {})
            jmri_wt = res.get("jmri_wt", {})
            wifi_info = res.get("wifi", {})
            ssids = wifi_info.get("ssids", [])
            cur_ssid = wifi_info.get("current_ssid", "")
            multi_uplink = bool(wifi_info.get("has_multiple_uplinks"))

            l3_discovery_box.clear()
            with l3_discovery_box:
                ui.label("Discovered WiThrottle Servers & Wi-Fi:").classes("text-xs font-bold text-slate-200")
                lnwi_c = "text-emerald-300" if lnwi.get("ok") else "text-amber-300" if lnwi.get("listening") else "text-slate-400"
                ui.label(
                    f"• 192.168.7.1:12090 (Digitrax LNWI Wi-Fi): "
                    f"{'Found' if lnwi.get('ok') else lnwi.get('msg') or 'Not found'}"
                ).classes(f"text-xs font-mono {lnwi_c}")
                wt_c = "text-emerald-300" if jmri_wt.get("ok") else "text-amber-300" if jmri_wt.get("listening") else "text-slate-400"
                ui.label(
                    f"• 127.0.0.1:12090 (JMRI WiThrottle server on this PC): "
                    f"{'Found' if jmri_wt.get('ok') else jmri_wt.get('msg') if jmri_wt.get('listening') else 'Not found (start JMRI and its WiThrottle server to use it)'}"
                ).classes(f"text-xs font-mono {wt_c}")
                uplink_txt = (
                    "Multiple uplinks detected (Ethernet or 2+ Wi-Fi adapters)."
                    if multi_uplink
                    else "Single Wi-Fi adapter detected (no Ethernet / 2nd Wi-Fi)."
                )
                ui.label(
                    f"• Current Wi-Fi: {cur_ssid or 'Not connected'} — {uplink_txt}"
                ).classes("text-xs font-mono text-slate-300")

            wifi_select.options = ssids or ([cfg.lnwi_ssid_note] if cfg.lnwi_ssid_note else [])
            if ssids:
                lnwi_matches = [s for s in ssids if "dtx" in s.lower() or "lnwi" in s.lower() or "lnserver" in s.lower()]
                wifi_select.value = lnwi_matches[0] if lnwi_matches else ssids[0]
            wifi_select.update()
            if multi_uplink:
                wifi_warn_lbl.set_text(
                    "Note: Switching Wi-Fi to the LNWI network disconnects that Wi-Fi adapter from your home "
                    "LAN/Internet, though your PC appears to have another uplink (Ethernet or 2nd Wi-Fi)."
                )
            else:
                wifi_warn_lbl.set_text(
                    "WARNING: Only a single Wi-Fi connection was detected (no second Wi-Fi adapter and no active "
                    "Ethernet). If you select and connect to the LNWI network, you will lose connectivity to your "
                    "local LAN and the Internet until you switch back."
                )

            if lnwi.get("ok"):
                l3_choice.value = "lnwi"
            elif jmri_wt.get("ok"):
                l3_choice.value = "jmri"
                wt_host_in.value = "127.0.0.1"
                wt_port_in.value = int(jmri_wt.get("port") or 12090)
            else:
                l3_choice.value = "skip"
            sync_l3_visibility()

            # --- Roster discovery UI
            r_paths: List[str] = res.get("roster_paths", [])
            web_r = res.get("web_roster", {})
            roster_discovery_box.clear()
            with roster_discovery_box:
                ui.label("Discovered JMRI Roster Sources:").classes("text-xs font-bold text-slate-200")
                if r_paths:
                    for rp in r_paths:
                        ui.label(f"• Local: {rp}").classes("text-xs font-mono text-emerald-300 break-all")
                else:
                    ui.label("• No local JMRI roster found in default folders.").classes("text-xs text-slate-400")
                wr_c = ("text-emerald-300" if web_r.get("count") else "text-amber-300") if web_r.get("ok") \
                    else "text-slate-400"
                ui.label(
                    f"• JMRI Web Server ({(web_r.get('url') or '').replace('http://', '').split('/')[0] or '127.0.0.1:12080'}): "
                    f"{web_r.get('msg', 'Not reachable')}"
                ).classes(f"text-xs font-mono {wr_c}")

            jmri = res.get("jmri")
            local_is_empty_jmri = bool(
                jmri and jmri.profile_found and jmri.roster_count == 0 and r_paths
                and os.path.normcase(os.path.normpath(r_paths[0])) == os.path.normcase(os.path.normpath(jmri.profile_dir)))
            if web_r.get("ok") and web_r.get("url"):
                roster_url_in.value = web_r["url"]
            detected_roster_select.options = r_paths
            detected_roster_select.set_visibility(bool(r_paths))
            if r_paths and not local_is_empty_jmri:
                detected_roster_select.value = r_paths[0]
                roster_path_in.value = r_paths[0]
                roster_choice.value = "local"
            elif web_r.get("ok") and web_r.get("count"):
                roster_choice.value = "web"
            else:
                roster_choice.value = "skip"
            detected_roster_select.update()
            sync_roster_visibility()

            if res.get("firewall_8080"):
                fw_status_lbl.set_text("Inbound TCP port 8080 (Private): Already allowed")
                fw_status_lbl.classes("text-xs font-mono text-emerald-300", remove="text-amber-300 text-slate-300")
                fw_add_btn.disable()
            else:
                fw_status_lbl.set_text("Inbound TCP port 8080 (Private): Not configured yet")
                fw_status_lbl.classes("text-xs font-mono text-amber-300", remove="text-emerald-300 text-slate-300")
                fw_add_btn.enable()

            _render_advice(res)
            probe_status_lbl.set_text("Discovery complete. Review or override selections below.")

        async def run_probes() -> None:
            probe_status_lbl.set_text("Probing COM ports, LocoNetOverTcp, LNWI/WiThrottle, and JMRI Roster...")
            res = await asyncio.to_thread(probe_all)
            _apply_probe_results(res)

        async def finish_wizard() -> None:
            err = ai.validate()
            if err:
                ui.notify("The AI key was not saved: " + err + " Go back to the AI step to fix it or skip it.",
                          type="warning", timeout=8000)
                return
            finish_btn.disable()
            try:
                cfg.l2_mode = l2_mode.value
                cfg.com_port = com_select.value or "COM3"
                cfg.baud_rate = int(baud_in.value or 57600)
                cfg.rtscts = bool(rtscts_sw.value)
                cfg.jmri_tcp_host = (jmri_host_in.value or "127.0.0.1").strip()
                cfg.jmri_tcp_port = int(jmri_port_in.value or 1234)

                cfg.l3_enabled = l3_choice.value != "skip"
                cfg.withrottle_host = (wt_host_in.value or "192.168.7.1").strip()
                cfg.withrottle_port = int(wt_port_in.value or 12090)
                if wifi_select.value:
                    cfg.lnwi_ssid_note = str(wifi_select.value).strip()

                if roster_choice.value == "local":
                    cfg.jmri_roster_path = (roster_path_in.value or "").strip()
                elif roster_choice.value == "skip":
                    cfg.jmri_roster_path = ""
                elif roster_choice.value == "web":
                    cfg.jmri_json_url = (roster_url_in.value or "http://127.0.0.1:12080/json/roster").strip()

                cfg.log_level = log_level_sel.value or "verbose"
                cfg.continuous_logging = bool(cont_csv_sw.value)
                cfg.auto_export_on_reset = bool(auto_export_sw.value)
                cfg.max_log_file_mb = max(1.0, float(max_mb_in.value or 10.0))
                cfg.max_log_messages = max(100, int(max_msgs_in.value or 2000))
                cfg.log_dir = (log_dir_in.value or "").strip() or str(APP_DIR / "logs")

                new_key = ai.apply()
                cfg.run_as_tray = bool(tray_sw.value)
                cfg.run_at_boot = bool(boot_sw.value)
                cfg.boot_delay_sec = clamp_boot_delay(boot_delay_in.value)
                if not winstart.set_boot(cfg.run_at_boot) and cfg.run_at_boot:
                    ui.notify("Could not change the Windows startup entry.", type="warning")

                save_config(cfg)
                log.info("WIZARD finished: l2=%s, l3=%s, roster=%s, tray=%s, start_with_windows=%s, continuous_log=%s, "
                         "ai=%s, ai_keys=%s, ai_primary=%s, ai_backup=%s, boot_delay_s=%d", cfg.l2_mode, "on" if cfg.l3_enabled else "off",
                         roster_choice.value, "on" if cfg.run_as_tray else "off", "on" if cfg.run_at_boot else "off",
                         "on" if cfg.continuous_logging else "off", "on" if cfg.ai_enabled else "DISABLED",
                         "+".join(p for p in ai_providers.providers_with_key(cfg)) or "none",
                         ai_settings.slot_text(ai_providers.primary(cfg)), ai_settings.slot_text(ai_providers.backup(cfg)),
                         cfg.boot_delay_sec)
                app_state.set_continuous_logging(cfg.continuous_logging)

                if roster_choice.value == "web":
                    await app_state.sync_roster_from_web()
                else:
                    app_state.reload_roster()

                dialog.close()
                app_state.start_capture()
                ui.notify("Setup saved to sniffer_config.json", type="positive")
                if cfg.run_as_tray:
                    ui.notify("Tray mode starts the next time you launch TotalTrainTool.", type="info")
                await ai.finish(new_key)
                # The Setup dialog was built when the page loaded, before these choices were saved. Reload so it
                # shows them; otherwise its next Save would silently put the old values back.
                ui.navigate.reload()
            finally:
                finish_btn.enable()

        finish_btn.on_click(finish_wizard)

        def open_wizard() -> None:
            stepper.set_value("Layer 2: LocoNet Source")
            dialog.open()
            asyncio.create_task(run_probes())

    return SimpleNamespace(open=open_wizard)
