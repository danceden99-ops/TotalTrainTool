"""Housekeeping page: log/CSV files with sizes, usage against the user's limit, select and delete."""
from pathlib import Path

from nicegui import ui

import ai_settings
import housekeeping as hk


def build(app, shell):
    state = {"rows": [], "scanned": 0.0, "sig": None}
    is_local = ai_settings.is_local_client()

    def open_here(sub: str = "") -> None:
        if not ai_settings.is_local_client():
            ui.notify("Open folder only works on the PC running TotalTrainTool. Copy the path shown above and open it "
                      "in File Explorer on that PC.", type="warning")
            return
        base = Path(app._log_dir()).resolve()
        err = hk.open_folder(base / sub if sub else base)
        ui.notify(f"Opened {base / sub if sub else base}" if not err else f"Could not open the folder: {err}",
                  type="positive" if not err else "negative")

    with ui.column().classes("w-full gap-3"):
        ui.label("Housekeeping").classes("text-base font-semibold")
        with ui.card().classes("w-full bg-slate-900"):
            folder_lbl = ui.label("").classes("text-xs text-slate-400 break-all whitespace-pre-wrap select-all")
            with ui.row().classes("gap-2 items-center flex-wrap"):
                for text, sub in (("Open log folder", ""), ("Open prompt copies", "ai_prompts"),
                                  ("Open reports", "ai_reports"), ("Open chat transcripts", "ai_transcripts")):
                    b = ui.button(text, icon="folder_open", on_click=lambda s=sub: open_here(s)).props("dense outline")
                    if not is_local:
                        b.props("disable")
            if not is_local:
                ui.label("You are viewing from another device, so the Open folder buttons are turned off: they open File "
                         "Explorer on the PC that runs TotalTrainTool, not on this device. Copy a path above and open "
                         "it on that PC, or use the Analysis page's downloads.").classes("text-xs text-amber-400")
            usage_lbl = ui.label("").classes("text-sm")
            bar = ui.linear_progress(value=0, show_value=False).props("size=10px")
            ui.label("Counts dcc_stream, dcc_alertlog and dcc_alerts CSV files. Change the limit in Setup > Logging. "
                     "Also lists saved Gemini prompt copies, analysis reports and chat transcripts (ai_prompts, ai_reports, ai_transcripts), which do not count "
                     "toward the limit. Nothing is deleted without your approval.").classes("text-xs text-slate-500")

        table = ui.table(
            columns=[
                {"name": "name", "label": "File", "field": "name", "align": "left", "sortable": True},
                {"name": "kind", "label": "Type", "field": "kind", "align": "left"},
                {"name": "size", "label": "Size", "field": "size_txt", "align": "right", "sortable": True},
                {"name": "mtime", "label": "Modified", "field": "mtime_txt", "align": "left", "sortable": True},
                {"name": "note", "label": "", "field": "note", "align": "left"},
            ],
            rows=[], row_key="name", selection="multiple",
        ).props("dense flat").classes("w-full text-xs")
        sel_lbl = ui.label("").classes("text-xs text-slate-300")

        def rescan(force: bool = False) -> None:
            folder = app._log_dir()
            rows = hk.list_files(folder, protect=app.stream_logger.open_files())
            sig = tuple((r["name"], r["size"]) for r in rows)
            state["rows"] = rows
            if sig != state["sig"] or force:
                state["sig"] = sig
                keep = {r["name"] for r in (table.selected or [])}
                table.rows = [{**r, "size_txt": hk.fmt_size(r["size"]), "mtime_txt": hk.fmt_time(r["mtime"]),
                               "note": "in use" if r["in_use"] else ("counts toward limit" if r["counts"] else "")}
                              for r in rows]
                table.selected = [r for r in table.rows if r["name"] in keep and not r["in_use"]]
                table.update()
            folder_lbl.set_text(hk.location_text(folder))
            used = hk.csv_usage(rows)
            limit_mb = float(app.cfg.max_csv_storage_mb or 0)
            if limit_mb > 0:
                limit = limit_mb * 1048576
                usage_lbl.set_text(f"CSV storage: {hk.fmt_size(used)} of {hk.fmt_size(limit)} limit "
                                   f"({len(rows)} files listed)")
                bar.set_value(min(1.0, used / limit))
                bar.props(f"color={'negative' if used > limit else 'warning' if used > 0.8 * limit else 'positive'}")
            else:
                usage_lbl.set_text(f"CSV storage: {hk.fmt_size(used)} (no limit set) - {len(rows)} files listed")
                bar.set_value(0)
            update_sel()

        def update_sel() -> None:
            sel = table.selected or []
            sel_lbl.set_text(f"{len(sel)} selected - {hk.fmt_size(sum(r['size'] for r in sel))}" if sel else
                             "Tick files to delete, or use the buttons above the list.")

        table.on("selection", lambda _: update_sel())

        def select_oldest() -> None:
            limit_mb = float(app.cfg.max_csv_storage_mb or 0)
            if limit_mb <= 0:
                ui.notify("No CSV limit is set (Setup > Logging).", type="warning")
                return
            names = {r["name"] for r in hk.plan_trim(state["rows"], int(limit_mb * 1048576))}
            table.selected = [r for r in table.rows if r["name"] in names]
            table.update()
            ui.notify(f"{len(names)} oldest file(s) selected to get under the limit.", type="info")
            update_sel()

        def select_all() -> None:
            table.selected = [r for r in table.rows if not r["in_use"]]
            table.update()
            update_sel()

        def clear_sel() -> None:
            table.selected = []
            table.update()
            update_sel()

        with ui.dialog() as confirm, ui.card():
            confirm_lbl = ui.label("").classes("whitespace-pre-wrap")
            with ui.row().classes("justify-end w-full"):
                ui.button("Cancel", on_click=confirm.close).props("flat")
                ui.button("Delete", color="negative", on_click=lambda: do_delete()).props("icon=delete")

        def ask_delete() -> None:
            sel = table.selected or []
            if not sel:
                ui.notify("Select one or more files first.", type="warning")
                return
            confirm_lbl.set_text(f"Permanently delete {len(sel)} file(s) ({hk.fmt_size(sum(r['size'] for r in sel))})?\n"
                                 "This cannot be undone.\n\n" + "\n".join(r["name"] for r in sel[:12]) +
                                 (f"\n... and {len(sel) - 12} more" if len(sel) > 12 else ""))
            confirm.open()

        def do_delete() -> None:
            res = hk.delete_files(app._log_dir(), [r["name"] for r in (table.selected or [])],
                                  protect=app.stream_logger.open_files())
            confirm.close()
            n, bad = len(res["deleted"]), len(res["failed"])
            ui.notify(f"Deleted {n} file(s)." + (f" {bad} could not be deleted." if bad else ""),
                      type="warning" if bad else "positive")
            table.selected = []
            rescan(force=True)
            app.check_csv_limit(force=True)

        with ui.row().classes("gap-2 items-center"):
            ui.button("Refresh", icon="refresh", on_click=lambda: rescan(True)).props("dense outline")
            ui.button("Select oldest to reach limit", icon="auto_delete", on_click=select_oldest).props("dense outline")
            ui.button("Select all", icon="select_all", on_click=select_all).props("dense outline")
            ui.button("Clear selection", icon="deselect", on_click=clear_sel).props("dense outline")
            ui.button("Delete selected...", icon="delete", on_click=ask_delete, color="negative").props("dense")

    def refresh() -> None:
        import time
        if time.monotonic() - state["scanned"] >= 5.0:      # rescan the folder every few seconds, not every tick
            state["scanned"] = time.monotonic()
            rescan()

    return refresh
