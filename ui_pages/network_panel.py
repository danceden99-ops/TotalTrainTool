"""Layer 3 setup: PC network status (Ethernet / Wi-Fi 1 / Wi-Fi 2), Wi-Fi scan and join."""
import os

from nicegui import run, ui

import net_tools


def build(lnwi_ssid_hint=None, host_input=None, port_input=None, is_open=None) -> None:
    """Render the panel inside the current container.

    `lnwi_ssid_hint`, `host_input`, `port_input` are the Setup inputs for the LNWI SSID note and WiThrottle address;
    `is_open()` says whether the Setup dialog is showing (the live LNWI check only runs while it is).
    """
    state = {"adapters": [], "nets": [], "selected": None}

    # ---- always-visible LNWI connection indicator
    with ui.row().classes("w-full items-center gap-2 no-wrap rounded border border-slate-700 px-2 py-1"):
        lnwi_dot = ui.icon("circle", size="sm").classes("text-slate-500")
        with ui.column().classes("gap-0 flex-1"):
            lnwi_head = ui.label("LNWI Wi-Fi: checking...").classes("text-sm font-semibold")
            lnwi_detail = ui.label("").classes("text-xs text-slate-400")
        ui.button("Check now", icon="sync", on_click=lambda: check_lnwi()).props("dense outline")

    async def check_lnwi() -> None:
        host = (host_input.value if host_input is not None else "192.168.7.1") or ""
        port = int((port_input.value if port_input is not None else 12090) or 12090)
        note = lnwi_ssid_hint.value if lnwi_ssid_hint is not None else ""
        res = await run.io_bound(net_tools.lnwi_status, note, str(host).strip(), port)
        colors = {"green": "text-green-500", "orange": "text-orange-400", "red": "text-red-500"}
        lnwi_dot.classes(replace=f"{colors[res['color']]}")
        lnwi_head.set_text(res["headline"])
        lnwi_detail.set_text(res["detail"])

    async def auto_check() -> None:
        if is_open is None or is_open():
            await check_lnwi()

    ui.timer(5.0, auto_check)

    with ui.expansion("PC network connections & Wi-Fi", icon="lan", value=False).classes("w-full border border-slate-700 rounded") as exp:
        ui.label("Shows this PC's adapters so you can see which network each one is on. Joining a network or turning "
                 "off auto-connect changes only this PC's Wi-Fi settings - nothing is sent to the layout.") \
            .classes("text-xs text-slate-400")

        columns = [
            {"name": "adapter", "label": "Adapter", "field": "adapter", "align": "left"},
            {"name": "type", "label": "Type", "field": "type", "align": "left"},
            {"name": "status", "label": "Status", "field": "status", "align": "left"},
            {"name": "ip", "label": "IPv4 address", "field": "ip", "align": "left"},
            {"name": "gateway", "label": "Gateway", "field": "gateway", "align": "left"},
            {"name": "network", "label": "Wi-Fi network", "field": "network", "align": "left"},
        ]
        table = ui.table(columns=columns, rows=[], row_key="adapter").props("dense flat").classes("w-full")
        status = ui.label("").classes("text-xs text-slate-300")

        def wifi_names() -> list:
            return [a["name"] for a in state["adapters"] if a["kind"] == "wifi"]

        async def refresh() -> None:
            status.set_text("Reading network configuration...")
            state["adapters"] = await run.io_bound(net_tools.get_adapters)
            rows = net_tools.adapter_rows(state["adapters"])
            table.rows = rows
            table.update()
            names = wifi_names()
            iface_select.options = names or ["(no Wi-Fi adapter found)"]
            if names and iface_select.value not in names:
                iface_select.value = names[0]
            iface_select.update()
            status.set_text(f"{len(rows)} adapter(s). " + ("" if rows else "No adapters found (Windows only)."))
            update_current()

        with ui.row().classes("items-center gap-2"):
            ui.button("Refresh", icon="refresh", on_click=refresh).props("dense outline")

        ui.separator()
        with ui.row().classes("w-full items-center gap-2"):
            iface_select = ui.select([], label="Wi-Fi adapter").classes("w-56")

        current = ui.label("").classes("text-xs text-sky-300")
        with ui.row().classes("items-center gap-2"):
            auto_btn = ui.button("Stop auto-connecting to current network", icon="link_off").props("dense outline")
            ui.label("Keeps Windows from jumping back to your home Wi-Fi when the LNWI drops.") \
                .classes("text-xs text-slate-500")

        def current_info():
            for a in state["adapters"]:
                if a["kind"] == "wifi" and a["name"] == iface_select.value:
                    return a
            return None

        def update_current() -> None:
            a = current_info()
            if a and a.get("ssid"):
                current.set_text(f'{a["name"]} is connected to "{a["ssid"]}" ({a.get("signal", "")}).')
                auto_btn.set_visibility(True)
            else:
                current.set_text("Selected Wi-Fi adapter is not connected." if a else "")
                auto_btn.set_visibility(False)

        iface_select.on_value_change(lambda _: update_current())

        async def stop_auto() -> None:
            a = current_info()
            if not a or not a.get("profile"):
                ui.notify("No connected profile on this adapter.", type="warning")
                return
            ok, msg = await run.io_bound(net_tools.set_autoconnect, a["profile"], False, a["name"])
            ui.notify(f'Auto-connect off for "{a["profile"]}"' if ok else f"Failed: {msg}",
                      type="positive" if ok else "negative")

        auto_btn.on_click(stop_auto)

        ui.separator()
        ui.label("Scan and join a Wi-Fi network").classes("text-sm font-semibold")
        with ui.row().classes("items-center gap-2"):
            scan_btn = ui.button("Scan", icon="wifi_find").props("dense outline")
        net_columns = [
            {"name": "ssid", "label": "Network (SSID)", "field": "ssid", "align": "left"},
            {"name": "signal", "label": "Signal %", "field": "signal", "align": "left"},
            {"name": "auth", "label": "Security", "field": "auth", "align": "left"},
        ]
        net_table = ui.table(columns=net_columns, rows=[], row_key="ssid", selection="single") \
            .props("dense flat").classes("w-full")
        scan_msg = ui.label("").classes("text-xs text-slate-400")

        with ui.dialog() as no_nets_dialog, ui.card().classes("w-[460px] max-w-full"):
            with ui.row().classes("items-center gap-2"):
                ui.icon("wifi_off", color="warning", size="md")
                ui.label("No Wi-Fi networks found").classes("text-lg font-bold")
            no_nets_msg = ui.label("").classes("text-sm whitespace-pre-wrap")
            with ui.row().classes("w-full justify-end gap-2"):
                loc_btn = ui.button("Open Location settings", icon="location_on",
                                    on_click=lambda: open_location_settings()).props("outline")
                ui.button("OK", on_click=no_nets_dialog.close)

        def open_location_settings() -> None:
            try:
                os.startfile("ms-settings:privacy-location")      # type: ignore[attr-defined]  (opens on this PC)
            except Exception:
                ui.notify("Open Settings > Privacy & security > Location manually.", type="warning")
        with ui.row().classes("w-full items-center gap-2"):
            pw = ui.input("Password (if required)", password=True, password_toggle_button=True).classes("flex-1")
            join_btn = ui.button("Join selected network", icon="login").props("dense color=primary")

        async def scan() -> None:
            scan_msg.set_text("Scanning...")
            nets, err = await run.io_bound(net_tools.scan_wifi, iface_select.value if wifi_names() else "")
            hint = (lnwi_ssid_hint.value or "").strip().split("_")[0].lower() if lnwi_ssid_hint is not None else "dtx1-lnserver"
            rows = [{"ssid": n["ssid"], "signal": n["signal"], "auth": n["auth"] or "?"} for n in nets]
            net_table.rows = rows
            net_table.selected = []
            net_table.update()
            if not rows:
                no_nets_msg.set_text(err or "No networks were listed. Check that Wi-Fi is switched on and try again.")
                loc_btn.set_visibility("location" in (err or "").lower() and hasattr(os, "startfile"))
                no_nets_dialog.open()
            lnwi = [r["ssid"] for r in rows if hint and r["ssid"].lower().startswith(hint)]
            scan_msg.classes(replace="text-xs " + ("text-amber-400" if err else "text-slate-400"))
            scan_msg.set_text(err or f"{len(rows)} network(s) found." + (f" LNWI candidate(s): {', '.join(lnwi)}" if lnwi else ""))

        async def join() -> None:
            sel = net_table.selected
            if not sel:
                ui.notify("Select a network in the list first.", type="warning")
                return
            ssid, auth = sel[0]["ssid"], sel[0]["auth"]
            scan_msg.set_text(f'Joining "{ssid}"...')
            ok, msg = await run.io_bound(net_tools.join_wifi, ssid, pw.value or "", auth,
                                         iface_select.value if wifi_names() else "")
            pw.value = ""                       # never keep the password around
            ui.notify(f'Join request sent for "{ssid}"' if ok else f"Join failed: {msg}",
                      type="positive" if ok else "negative")
            scan_msg.set_text(msg if not ok else f'Join requested for "{ssid}". Press Refresh in a few seconds to confirm.')

        scan_btn.on_click(scan)
        join_btn.on_click(join)
        exp.on_value_change(lambda e: refresh() if e.value else None)   # read adapters only when opened
