"""Roster page: JMRI roster status, searchable list, unrostered addresses and CV29 mismatches."""
from nicegui import ui

from roster_loader import autodetect_roster_paths


def build(app, shell):
    roster = app.roster
    last_key = [None]

    async def sync_web() -> None:
        ui.notify("Reading roster from the JMRI web server...")
        await app.sync_roster_from_web()

    def reload_local() -> None:
        app.reload_roster()
        ui.notify(f"Roster: {roster.count} entries" + (f" ({len(roster.errors)} messages)" if roster.errors else ""),
                  type="warning" if roster.errors else "positive")

    def detect() -> None:
        paths = autodetect_roster_paths()
        if paths:
            app.cfg.jmri_roster_path = paths[0]
            reload_local()
        else:
            ui.notify("No JMRI roster folder found automatically - set the path in Setup > Roster.", type="warning")

    with ui.column().classes("w-full gap-3"):
        with ui.row().classes("items-center gap-2"):
            ui.label("JMRI Roster").classes("text-base font-semibold")
            ui.badge("UNVERIFIED against real JMRI files", color="amber").classes("text-xs")
        with ui.card().classes("w-full bg-slate-900"):
            status_lbl = ui.label("").classes("text-sm")
            source_lbl = ui.label("").classes("text-xs text-slate-400 break-all")
            with ui.row().classes("gap-2 mt-1"):
                ui.button("Reload", icon="refresh", on_click=reload_local).props("dense outline")
                ui.button("Auto-detect JMRI folder", icon="search", on_click=detect).props("dense outline")
                ui.button("Sync from JMRI web server", icon="cloud_download", on_click=sync_web).props("dense outline")
            msgs = ui.expansion("Load messages", icon="info").classes("w-full text-xs")
            with msgs:
                msg_lbl = ui.label("").classes("text-xs whitespace-pre-wrap")
        empty = ui.label(
            "No roster loaded. Set the JMRI roster folder (or an exported file) in Setup > Roster. "
            "Names, function labels, thumbnails and CV checks then appear across the app."
        ).classes("text-xs text-slate-500")

        search = ui.input("Search roster").props("dense outlined clearable").classes("w-72")
        table = ui.table(
            columns=[
                {"name": "thumb", "label": "", "field": "thumb", "align": "left"},
                {"name": "name", "label": "Name", "field": "name", "align": "left"},
                {"name": "address", "label": "Addr", "field": "address", "align": "left"},
                {"name": "decoder", "label": "Decoder", "field": "decoder", "align": "left"},
                {"name": "mfg", "label": "Make / Model", "field": "mfg", "align": "left"},
                {"name": "steps", "label": "CV29 steps", "field": "steps", "align": "left"},
                {"name": "transp", "label": "Transponding (CV61)", "field": "transp", "align": "left"},
                {"name": "lock", "label": "Locked (CV15/16)", "field": "lock", "align": "left"},
                {"name": "funcs", "label": "Labelled functions", "field": "funcs", "align": "left"},
                {"name": "live", "label": "On layout now", "field": "live", "align": "left"},
            ],
            rows=[], row_key="id", pagination=15,
        ).props("dense flat").classes("w-full text-xs")
        table.add_slot(
            "body-cell-thumb",
            '<q-td :props="props"><img v-if="props.value" :src="props.value" '
            'style="height:28px;border-radius:4px"/></q-td>',
        )

        ui.label("Addresses seen on the layout that are not in the roster").classes("text-sm font-semibold mt-2")
        unros = ui.table(
            columns=[
                {"name": "address", "label": "Address", "field": "address", "align": "left"},
                {"name": "first", "label": "First seen", "field": "first", "align": "left"},
                {"name": "note", "label": "Note", "field": "note", "align": "left"},
            ],
            rows=[], row_key="address",
        ).props("dense flat").classes("w-full text-xs")

        ui.label("Speed-step mismatches (DCS52 slot vs roster CV29)").classes("text-sm font-semibold mt-2")
        mism = ui.table(
            columns=[
                {"name": "address", "label": "Address", "field": "address", "align": "left"},
                {"name": "name", "label": "Name", "field": "name", "align": "left"},
                {"name": "detail", "label": "Detail", "field": "detail", "align": "left"},
            ],
            rows=[], row_key="address",
        ).props("dense flat").classes("w-full text-xs")

    def refresh() -> None:
        eng = app.engine
        key = (roster.version, search.value, len(eng.unrostered), len(eng.mismatch), app.version // 20)
        if key == last_key[0]:
            return
        last_key[0] = key

        status_lbl.set_text(
            f"{roster.count} locomotives loaded ({roster.mode}) at {roster.loaded_at}" if roster.count
            else "No roster loaded"
        )
        source_lbl.set_text(roster.source or "")
        msg_lbl.set_text("\n".join(roster.errors) if roster.errors else "No messages.")
        empty.set_visibility(roster.count == 0)

        live = {s.address for s in app.decoder.slots.values() if s.status != "Free" and s.address > 0}
        q = (search.value or "").strip().lower()
        rows = []
        for i, e in enumerate(roster.entries):
            hay = f"{e.display_name} {e.address} {e.mfg} {e.model} {e.decoder_family} {e.decoder_model}".lower()
            if q and q not in hay:
                continue
            tr, lk = e.transponding, e.locked
            rows.append({
                "id": i, "thumb": f"/roster_img/{e.address}" if e.image_path else "",
                "name": e.display_name, "address": e.address,
                "decoder": f"{e.decoder_family} {e.decoder_model}".strip(),
                "mfg": f"{e.mfg} {e.model}".strip(),
                "steps": e.speed_step_capability or "?",
                "transp": "?" if tr is None else ("yes" if tr else "no"),
                "lock": "?" if lk is None else ("LOCKED" if lk else "no"),
                "funcs": len(e.function_labels),
                "live": "yes" if e.address in live else "",
            })
        table.rows = rows
        table.update()

        unros.rows = [{"address": a, "first": t, "note": "factory default address" if a == 3 else ""}
                      for a, t in sorted(eng.unrostered.items())]
        unros.update()
        mism.rows = [{"address": a, "name": roster.name_for(a), "detail": d} for a, d in sorted(eng.mismatch.items())]
        mism.update()

    return refresh
