"""Stream page: the raw decoded message log (release 1.x Live Stream) plus roster names and focus filter."""
from dataclasses import asdict

from nicegui import ui

from config import save_config


def build(app, shell):
    last_key = [None]
    paused = [False]

    def persist(_=None) -> None:
        app.cfg.address_filter = (addr_filter.value or "").strip()
        app.cfg.hide_idle_traffic = bool(hide_idle.value)
        save_config(app.cfg)

    def analyze_here() -> None:
        f = (addr_filter.value or "").strip()
        shell.ai_question = f"Focus on {f}: what happened with it, and does anything look wrong?" if f else ""
        shell.navigate("aiassist")

    with ui.column().classes("w-full gap-2"):
        with ui.row().classes("w-full items-center justify-between mb-1 gap-3"):
            with ui.row().classes("items-center gap-3"):
                addr_filter = ui.input("Filter Address (e.g. 3 or SW 14)", value=app.cfg.address_filter) \
                    .props("dense outlined clearable").classes("w-56")
                addr_filter.on("blur", persist)
                hide_idle = ui.checkbox("Hide Idle / ACK Noise", value=app.cfg.hide_idle_traffic, on_change=persist)
                ui.switch("Freeze display", value=False, on_change=lambda e: paused.__setitem__(0, bool(e.value)))
                cont_sw = ui.switch("Continuous log to file", value=app.cfg.continuous_logging,
                                    on_change=lambda e: app.set_continuous_logging(bool(e.value)))
            with ui.row().classes("gap-2"):
                ui.button("Send to AI Assist", icon="smart_toy", on_click=analyze_here).props("dense outline")
                ui.button("Clear", icon="delete_sweep", on_click=app.clear_events).props("dense flat")
                ui.button("Export CSV", icon="download", on_click=lambda: app.export_logs("csv")).props("dense outline")
                ui.button("Export JSON", icon="code", on_click=lambda: app.export_logs("json")).props("dense outline")
        ui.label("Freeze only holds this view still; capture and exports continue.").classes("text-xs text-slate-500")
        cont_lbl = ui.label("").classes("text-xs text-slate-500 break-all")

        table = ui.table(
            columns=[
                {"name": "timestamp", "label": "Time", "field": "timestamp", "align": "left"},
                {"name": "layer", "label": "Layer", "field": "layer", "align": "left"},
                {"name": "event_type", "label": "Type", "field": "event_type", "align": "left"},
                {"name": "address", "label": "Address", "field": "address", "align": "left"},
                {"name": "name", "label": "Name", "field": "name", "align": "left"},
                {"name": "summary", "label": "Decoded Message", "field": "summary", "align": "left"},
                {"name": "raw_hex", "label": "Raw Hex", "field": "raw_hex", "align": "left"},
            ],
            rows=[], row_key="id", pagination=25,
        ).props("dense flat").classes("w-full font-mono text-xs")

    def refresh() -> None:
        lg = app.stream_logger
        if lg.enabled:
            cont_lbl.set_text(f"Continuous log: writing to {lg.current_file}" if lg.current_file
                              else "Continuous log: on (file is created with the next event)")
        else:
            cont_lbl.set_text(f"Continuous log stopped: {lg.error}" if lg.error else "Continuous log: off")
        if cont_sw.value != app.cfg.continuous_logging:        # e.g. logging was stopped by an error
            cont_sw.value = app.cfg.continuous_logging
        if paused[0]:
            return
        key = (app.version, shell.version, addr_filter.value, hide_idle.value, app.roster.version)
        if key == last_key[0]:
            return
        last_key[0] = key

        f_txt = (addr_filter.value or "").strip().lower()
        sel = shell.selection
        rows = []
        for e in app.events:                    # newest first
            if hide_idle.value and e.is_idle:
                continue
            if sel.active and not sel.matches(e):
                continue
            if f_txt and f_txt not in e.address.lower() and f_txt not in e.summary.lower():
                continue
            r = asdict(e)
            r["name"] = app.name_for(e.address)
            r["id"] = len(rows)
            rows.append(r)
            if len(rows) >= 200:
                break
        table.rows = rows
        table.update()

    return refresh
