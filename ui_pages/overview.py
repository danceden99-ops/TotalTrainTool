"""Overview (home): glanceable cards plus a compact 'Recent Alerts' strip at the bottom."""
from nicegui import ui

from .common import SEV_ICON, SEV_TEXT


def build(app, shell):
    cfg = app.cfg

    with ui.column().classes("w-full gap-4"):
        with ui.row().classes("w-full gap-4 items-stretch"):
            with ui.card().classes("w-64 bg-slate-900 tt-card"):
                ui.label("DCS52 Slots").classes("text-xs text-slate-400")
                slots_lbl = ui.label("0 / 20").classes("text-3xl font-bold")
                slots_bar = ui.linear_progress(value=0, show_value=False).props("rounded size=14px color=green")
                slots_note = ui.label("").classes("text-xs text-slate-400")
            with ui.card().classes("w-56 bg-slate-900 tt-card"):
                ui.label("Track Power").classes("text-xs text-slate-400")
                pwr_lbl = ui.label("Unknown").classes("text-3xl font-bold")
                pwr_l3 = ui.label("").classes("text-xs text-slate-400")
            with ui.card().classes("w-64 bg-slate-900 tt-card"):
                ui.label("Occupied Blocks").classes("text-xs text-slate-400")
                occ_lbl = ui.label("0").classes("text-3xl font-bold")
                occ_note = ui.label("").classes("text-xs text-slate-400 break-all")
            with ui.card().classes("flex-1 min-w-[220px] bg-slate-900 tt-card"):
                ui.label("Link Health").classes("text-xs text-slate-400")
                l2_lbl = ui.label("").classes("text-sm font-bold")
                l3_lbl = ui.label("").classes("text-sm font-bold")
                cnt_lbl = ui.label("").classes("text-xs text-slate-400")

        with ui.card().classes("w-full bg-slate-900"):
            ui.label("Active Locomotives").classes("text-sm font-semibold mb-1")
            loco_table = ui.table(
                columns=[
                    {"name": "name", "label": "Name", "field": "name", "align": "left"},
                    {"name": "address", "label": "Addr", "field": "address", "align": "left"},
                    {"name": "speed", "label": "Speed", "field": "speed", "align": "left"},
                    {"name": "direction", "label": "Dir", "field": "direction", "align": "left"},
                    {"name": "consist", "label": "MU", "field": "consist", "align": "left",
                     "classes": "tt-hide-compact", "headerClasses": "tt-hide-compact"},
                    {"name": "zone", "label": "Zone", "field": "zone", "align": "left"},
                ],
                rows=[], row_key="slot",
            ).props("dense flat").classes("w-full font-mono text-xs")
            loco_empty = ui.label("No locomotives in use yet.").classes("text-xs text-slate-500")

        with ui.card().classes("w-full bg-slate-900"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Recent Alerts").classes("text-sm font-semibold")
                ui.button("View all alerts", icon="arrow_forward",
                          on_click=lambda: shell.navigate("alerts")).props("flat dense no-caps")
            strip = ui.column().classes("w-full gap-0 overflow-hidden")

    strip_key = [None]

    def refresh_strip() -> None:
        n = min(4, max(1, int(cfg.alert_strip_lines)))
        key = (app.engine.log.version, n)
        if key == strip_key[0]:
            return
        strip_key[0] = key
        strip.clear()
        strip.style(f"height:{n * 28}px")
        with strip:
            alerts = app.engine.log.recent(n)
            if not alerts:
                ui.label("No alerts - all quiet.").classes("text-xs text-slate-500")
            for a in alerts:
                row = ui.row().classes("w-full items-center no-wrap gap-2 cursor-pointer").style("height:28px")
                row.on("click", lambda _=None, a=a: shell.open_alert(a))
                with row:
                    ui.icon(SEV_ICON[a.severity]).classes(SEV_TEXT[a.severity])
                    ui.label(a.ts).classes("font-mono text-xs text-slate-400")
                    ui.label(a.message).classes("truncate flex-1 min-w-0 text-sm")
                    if a.count > 1:
                        ui.badge(f"x{a.count}", color="grey-8")

    def refresh() -> None:
        d = app.decoder
        n, mx = d.active_slot_count, d.DCS52_MAX_SLOTS
        slots_lbl.set_text(f"{n} / {mx}")
        slots_bar.value = n / mx
        color = "red" if n >= cfg.slot_crit_threshold else "amber" if n >= cfg.slot_warn_threshold else "green"
        slots_bar.props(f"color={color}")
        slots_note.set_text(f"Warning at {cfg.slot_warn_threshold}, critical at {cfg.slot_crit_threshold}")

        l3p = app.l3_metrics.get("track_power", "-")
        if d.track_power == "Unknown" and l3p in ("ON", "OFF"):
            pwr_lbl.set_text(f"{l3p} (L3)")
        else:
            pwr_lbl.set_text(d.track_power)
        pwr_l3.set_text(f"WiThrottle reports: {l3p}" if cfg.l3_enabled else "WiThrottle monitor off")

        occ = sorted(k for k, s in d.sensors.items() if s.occupied)
        occ_lbl.set_text(f"{len(occ)} of {len(d.sensors)}")
        occ_note.set_text(", ".join(f"LS {k}" for k in occ[:12]) + (" ..." if len(occ) > 12 else "") if occ else "none occupied")

        l2_lbl.set_text(f"L2 LocoNet: {app.l2_status}")
        l3_lbl.set_text(f"L3 WiThrottle: {app.l3_metrics.get('status', '-')}")
        cnt_lbl.set_text(f"{app.pkt_count} frames decoded, {app.err_count} bad")

        wifi_slots = app.engine.inferred_consist_slots()
        rows = []
        for s in d.slots.values():
            if s.status == "In-Use":
                zone = d.loco_zone.get(s.address) if s.address > 0 else None
                if s.address > 0:
                    name = app.name_for(str(s.address)) or "-"
                    addr = s.address
                elif s.address_known:
                    name = "Analog / DC (Loco 0)"
                    addr = 0
                else:
                    name = f"Slot {s.slot} (addr unknown)"
                    addr = "?"
                mu = "WiFi" if (s.consist == "None" and s.slot in wifi_slots) else s.consist
                rows.append({
                    "slot": s.slot, "name": name,
                    "address": addr,
                    "speed": s.speed, "direction": s.direction, "consist": mu,
                    "zone": zone if zone else "-",
                })
        loco_table.rows = rows[:10]
        loco_table.update()
        loco_empty.set_visibility(not rows)

        refresh_strip()

    return refresh
