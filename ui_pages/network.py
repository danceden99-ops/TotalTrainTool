"""Network page: LNWI / WiThrottle telemetry plus passive L2<->L3 state-sync statistics."""
from nicegui import ui


def build(app, shell):
    cfg = app.cfg
    with ui.column().classes("w-full gap-3"):
        ui.label("Layer 3 Passive WiThrottle / LNWI Telemetry").classes("text-base font-semibold")
        with ui.row().classes("w-full gap-4"):
            with ui.card().classes("flex-1 min-w-[260px] bg-slate-900"):
                ui.label("Connection Status").classes("text-xs text-slate-400")
                status_lbl = ui.label("-").classes("text-sm font-bold")
            with ui.card().classes("w-48 bg-slate-900"):
                ui.label("Server / Protocol").classes("text-xs text-slate-400")
                ver_lbl = ui.label("-").classes("text-sm font-bold")
            with ui.card().classes("w-40 bg-slate-900"):
                ui.label("Connect Latency").classes("text-xs text-slate-400")
                lat_lbl = ui.label("-").classes("text-sm font-bold")
            with ui.card().classes("w-40 bg-slate-900"):
                ui.label("Heartbeat").classes("text-xs text-slate-400")
                hb_lbl = ui.label("-").classes("text-sm font-bold")
            with ui.card().classes("w-40 bg-slate-900"):
                ui.label("Track Power (L3)").classes("text-xs text-slate-400")
                pwr_lbl = ui.label("-").classes("text-sm font-bold")
            with ui.card().classes("w-56 bg-slate-900"):
                ui.label("LNWI client capacity").classes("text-xs text-slate-400")
                cap_lbl = ui.label("-").classes("text-sm font-bold")
                ui.label("Other-device count is entered in Setup; it cannot be observed passively.") \
                    .classes("text-xs text-slate-500")

        ui.separator()
        with ui.row().classes("items-center gap-2"):
            ui.label("L2 <-> L3 State Correlation").classes("text-base font-semibold")
            ui.badge("UNVERIFIED - needs a real LNWI / JMRI capture", color="amber").classes("text-xs")
        ui.label(
            "Compares state the WiThrottle server broadcasts (track power, turnouts) with what appears on LocoNet. "
            "Latency is how long the second layer took to follow the first. Alerts are raised only after this server "
            "has been seen to broadcast that kind of update. Command round-trip timing is not possible without "
            "transmitting, so it is intentionally not attempted."
        ).classes("text-xs text-slate-400")
        sync_table = ui.table(
            columns=[
                {"name": "kind", "label": "State", "field": "kind", "align": "left"},
                {"name": "direction", "label": "Direction", "field": "direction", "align": "left"},
                {"name": "matched", "label": "Matched", "field": "matched", "align": "left"},
                {"name": "unmatched", "label": "Unmatched", "field": "unmatched", "align": "left"},
                {"name": "min", "label": "Min ms", "field": "min", "align": "left"},
                {"name": "avg", "label": "Avg ms", "field": "avg", "align": "left"},
                {"name": "max", "label": "Max ms", "field": "max", "align": "left"},
                {"name": "last", "label": "Last ms", "field": "last", "align": "left"},
            ],
            rows=[], row_key="id",
        ).props("dense flat").classes("w-full font-mono text-xs")

        ui.label(
            "Note: LNWI supports up to 4 concurrent Wi-Fi devices (192.168.7.1:12090 by default). While connected, "
            "this PC uses 1 of the 4. If the LNWI closes the connection immediately, the monitor reports a possible "
            "client-limit rejection (a heuristic - it cannot be confirmed passively)."
        ).classes("text-xs text-slate-400")

    def refresh() -> None:
        m = app.l3_metrics
        status_lbl.set_text(m.get("status", "-"))
        ver_lbl.set_text(f"{m.get('server_type', '-')} (v{m.get('server_version', '-')})")
        lat_lbl.set_text(m.get("latency_ms", "-"))
        hb_lbl.set_text(m.get("heartbeat_sec", "-"))
        pwr_lbl.set_text(m.get("track_power", "-"))
        used = cfg.lnwi_other_devices + 1
        cap_lbl.set_text(f"{used} of {cfg.lnwi_device_limit} (incl. this PC)" if cfg.l3_enabled else "L3 monitor off")
        rows = app.engine.sync.rows()
        for i, r in enumerate(rows):
            r["id"] = i
        sync_table.rows = rows
        sync_table.update()

    return refresh
