"""Layout page: occupancy tiles, transponding zones, and turnout state/history."""
import time
from dataclasses import asdict

from nicegui import ui

from .common import Selection, fmt_age

SELECTED_RING = "ring-2 ring-sky-400"


def build(app, shell):
    cfg = app.cfg
    occ_tiles = {}
    tur_tiles = {}

    with ui.column().classes("w-full gap-2"):
        toggle = ui.toggle(["Occupancy", "Transponding", "Turnouts"], value="Occupancy")

        # ---------------------------------------------------------------- occupancy
        occ_box = ui.column().classes("w-full gap-2")
        with occ_box:
            occ_summary = ui.label("").classes("text-sm font-semibold")
            occ_empty = ui.label(
                "No occupancy sensor reports seen yet (BDL168 / BXP88 / sensor reports appear here as they arrive)."
            ).classes("text-xs text-slate-500")
            occ_row = ui.row().classes("w-full gap-2 flex-wrap")

        # ---------------------------------------------------------------- transponding
        trn_box = ui.column().classes("w-full gap-2")
        with trn_box:
            ui.label("Transponding Zones").classes("text-sm font-semibold")
            trn_empty = ui.label("No transponding reports seen yet (needs transponding-capable decoders and detectors).") \
                .classes("text-xs text-slate-500")
            trn_table = ui.table(
                columns=[
                    {"name": "zone", "label": "Zone", "field": "zone", "align": "left"},
                    {"name": "loco", "label": "Loco", "field": "loco", "align": "left"},
                    {"name": "name", "label": "Name", "field": "name", "align": "left"},
                    {"name": "state", "label": "State", "field": "state", "align": "left"},
                    {"name": "since", "label": "Since", "field": "since", "align": "left"},
                    {"name": "age", "label": "Age", "field": "age", "align": "left"},
                ],
                rows=[], row_key="zone",
            ).props("dense flat").classes("w-full font-mono text-xs")
            trn_table.on("rowClick", lambda e: _pick_zone(e, shell))
        trn_box.set_visibility(False)

        # ---------------------------------------------------------------- turnouts
        tur_box = ui.column().classes("w-full gap-2")
        with tur_box:
            ui.label("Turnouts (last COMMANDED state seen on LocoNet)").classes("text-sm font-semibold")
            ui.label(
                "State reflects bus commands, not confirmed point position. LocoNet option-switch writes while a "
                "device is in OpSw mode look identical to turnout commands and cannot be told apart passively."
            ).classes("text-xs text-slate-400")
            tur_empty = ui.label("No turnout commands seen yet.").classes("text-xs text-slate-500")
            tur_row = ui.row().classes("w-full gap-2 flex-wrap")
            ui.label("History").classes("text-sm font-semibold mt-2")
            hist_note = ui.label("").classes("text-xs text-sky-400")
            hist_table = ui.table(
                columns=[
                    {"name": "timestamp", "label": "Time", "field": "timestamp", "align": "left"},
                    {"name": "address", "label": "Switch", "field": "address", "align": "left"},
                    {"name": "summary", "label": "Action", "field": "summary", "align": "left"},
                    {"name": "raw_hex", "label": "Raw Hex", "field": "raw_hex", "align": "left"},
                ],
                rows=[], row_key="id", pagination=15,
            ).props("dense flat").classes("w-full font-mono text-xs")
        tur_box.set_visibility(False)

        def apply_view() -> None:
            occ_box.set_visibility(toggle.value == "Occupancy")
            trn_box.set_visibility(toggle.value == "Transponding")
            tur_box.set_visibility(toggle.value == "Turnouts")

        toggle.on_value_change(lambda _: apply_view())

    # -------------------------------------------------------------------- helpers
    def rebuild_occ(keys) -> None:
        occ_row.clear()
        occ_tiles.clear()
        with occ_row:
            for n in keys:
                card = ui.card().classes("w-40 p-2 cursor-pointer")
                card.on("click", lambda _=None, n=n: shell.select(Selection("sensor", n)))
                with card:
                    ui.label(f"LS {n}").classes("text-sm font-bold")
                    st = ui.label("").classes("text-xs")
                    since = ui.label("").classes("text-xs text-slate-300")
                    loco = ui.label("").classes("text-xs text-slate-300 truncate")
                occ_tiles[n] = (card, st, since, loco)

    def rebuild_tur(keys) -> None:
        tur_row.clear()
        tur_tiles.clear()
        with tur_row:
            for n in keys:
                card = ui.card().classes("w-40 p-2 cursor-pointer")
                card.on("click", lambda _=None, n=n: shell.select(Selection("switch", n)))
                with card:
                    ui.label(f"SW {n}").classes("text-sm font-bold")
                    st = ui.label("").classes("text-xs")
                    info = ui.label("").classes("text-xs text-slate-300")
                tur_tiles[n] = (card, st, info)

    def is_sel(kind: str, n: int) -> bool:
        return shell.selection.kind == kind and shell.selection.value == n

    # -------------------------------------------------------------------- refresh
    def refresh() -> None:
        d = app.decoder
        now = time.monotonic()

        if toggle.value == "Occupancy":
            keys = sorted(d.sensors)
            if keys != sorted(occ_tiles):
                rebuild_occ(keys)
            n_occ = sum(1 for s in d.sensors.values() if s.occupied)
            occ_summary.set_text(f"{n_occ} occupied / {len(d.sensors)} known")
            occ_empty.set_visibility(not keys)
            for n, (card, st, since, loco) in occ_tiles.items():
                s = d.sensors[n]
                bg = "bg-red-900" if s.occupied else "bg-emerald-950"
                ring = SELECTED_RING if is_sel("sensor", n) else ""
                card.classes(replace=f"w-40 p-2 cursor-pointer {bg} {ring}")
                st.set_text("OCCUPIED" if s.occupied else "clear")
                since.set_text(f"{fmt_age(now - s.since_mono)} ago ({s.changes} chg)")
                z = d.zones.get(n) if cfg.link_zone_to_sensor else None
                if z is not None and z.present and z.loco:
                    nm = app.name_for(str(z.loco))
                    loco.set_text(nm or f"Loco {z.loco}")
                else:
                    loco.set_text("")

        elif toggle.value == "Transponding":
            rows = []
            for z in sorted(d.zones.values(), key=lambda x: x.zone):
                shown = z.loco if z.present else z.last_loco
                rows.append({
                    "zone": z.zone, "loco": shown or "-",
                    "name": app.name_for(str(shown)) if shown else "",
                    "state": "PRESENT" if z.present else ("exited" if z.last_loco else "-"),
                    "since": z.since, "age": fmt_age(now - z.since_mono) if z.since != "-" else "-",
                })
            trn_table.rows = rows
            trn_table.update()
            trn_empty.set_visibility(not rows)

        else:
            keys = sorted(d.turnouts)
            if keys != sorted(tur_tiles):
                rebuild_tur(keys)
            tur_empty.set_visibility(not keys)
            for n, (card, st, info) in tur_tiles.items():
                t = d.turnouts[n]
                bg = "bg-amber-900" if t.state == "THROWN" else "bg-slate-800"
                ring = SELECTED_RING if is_sel("switch", n) else ""
                card.classes(replace=f"w-40 p-2 cursor-pointer {bg} {ring}")
                st.set_text(t.state)
                info.set_text(f"{t.commands} cmds, {fmt_age(now - t.last_mono)} ago")
            sel = shell.selection
            events = d.switch_events
            if sel.kind == "switch" and sel.active:
                events = [e for e in events if e.address == f"SW {sel.value}"]
                hist_note.set_text(f"Filtered to switch {sel.value} (clear the focus filter in the header to see all)")
            else:
                hist_note.set_text("")
            rows = []
            for i, e in enumerate(events[:100]):
                r = asdict(e)
                r["id"] = i
                rows.append(r)
            hist_table.rows = rows
            hist_table.update()

    return refresh


def _pick_zone(e, shell) -> None:
    try:
        row = e.args[1]
        shell.select(Selection("zone", int(row["zone"])))
    except (IndexError, KeyError, TypeError, ValueError):
        pass
