"""Analysis page (DIAGNOSE group): everything here is local. Pick saved logs or the live buffer, press Analyze, and get a
session digest, a Word report, an on-screen version of the local analysis, and a log viewer. Nothing on this page uses an
AI or sends anything anywhere; for an AI's view of the data see the AI Assist page.

The page only reads log files; it never changes layout state. What it last analyzed is shared (read-only) with AI Assist."""
import asyncio
import logging
import re
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse
from nicegui import app as nicegui_app, ui

import ai_chat
import ai_digest as ad
import ai_report
from ui_pages.ai_source import SourcePanel

log = logging.getLogger("totaltraintool")
TABLE_ROWS = 3000                    # most rows put into the log-viewer tables (keeps the browser responsive)

REPORT_NAME = re.compile(r"ttt_analysis_report_\d{8}_\d{6}\.docx")
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_SAVED_REPORTS = 20       # newest reports kept in <log folder>/ai_reports


def register_routes(app_state) -> None:
    """Download route for saved logs (so a tablet can save a log to its Files app). Only TotalTrainTool
    stream/alert log names inside the log folder can be fetched."""
    @nicegui_app.get("/ai/logfile/{name}")
    def logfile(name: str):
        if name != Path(name).name or not ad.classify(name):
            raise HTTPException(status_code=404)
        p = Path(app_state._log_dir()) / name
        if not p.is_file():
            raise HTTPException(status_code=404)
        log.info("ANALYSIS log file downloaded: %s", name)
        return FileResponse(p, filename=name)

    @nicegui_app.get("/ai/report/{name}")
    def report_file(name: str):
        if not REPORT_NAME.fullmatch(name):
            raise HTTPException(status_code=404)
        p = Path(app_state._log_dir()) / "ai_reports" / name
        if not p.is_file():
            raise HTTPException(status_code=404)
        log.info("ANALYSIS report downloaded: %s", name)
        return FileResponse(p, filename=name, media_type=DOCX_TYPE)

    @nicegui_app.get("/ai/transcript/{name}")
    def transcript_file(name: str):
        if not ai_chat.TRANSCRIPT_NAME.fullmatch(name):
            raise HTTPException(status_code=404)
        p = Path(app_state._log_dir()) / "ai_transcripts" / name
        if not p.is_file():
            raise HTTPException(status_code=404)
        log.info("AI CHAT transcript downloaded: %s", name)
        return FileResponse(p, filename=name, media_type="text/markdown")


def build(app, shell):
    panel = SourcePanel(app, shell, "analysis", on_built=lambda: render(), publish=True)
    st = panel.st

    async def make_report() -> None:
        d = st["digest"]
        if d is None or not d.has_data():
            ui.notify("Press Analyze first, then build the report.", type="warning")
            return
        folder = Path(app._log_dir()) / "ai_reports"
        name = f"ttt_analysis_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.docx"
        try:
            from version import __version__
            await asyncio.to_thread(ai_report.write_report, folder / name, d, st["events"], st["alerts"], app.roster,
                                    bool(panel.roster_sw.value), __version__)
            for old in sorted(folder.glob("ttt_analysis_report_*.docx"))[:-MAX_SAVED_REPORTS]:
                old.unlink()
        except Exception as exc:
            log.warning("ANALYSIS report failed: %s: %s", type(exc).__name__, exc)
            ui.notify(f"Could not build the report: {exc}", type="negative")
            return
        log.info("ANALYSIS report built: ai_reports/%s (%d events, %d alerts, roster names %s)", name,
                 len(st["events"]), d.alert_total, "on" if panel.roster_sw.value else "off")
        report_link.set_content(f"[Download again: {name}](/ai/report/{name})")
        report_link.set_visibility(True)
        ui.download(f"/ai/report/{name}")
        ui.notify("Report built. Your browser will save it as a Word document.", type="positive")

    async def show_local_analysis() -> None:
        d = st["digest"]
        if d is None or not d.has_data():
            ui.notify("Press Analyze first, then show the local analysis.", type="warning")
            return
        md = await asyncio.to_thread(ai_report.screen_markdown, d, st["events"], st["alerts"], app.roster,
                                     bool(panel.roster_sw.value))
        st["local_md"], st["local_for"] = md, st["built"]
        local_box.set_content(md)
        local_card.set_visibility(True)
        log.info("ANALYSIS local analysis shown on screen: %d chars, %d events, %d alerts", len(md),
                 len(st["events"]), d.alert_total)

    def hide_local_analysis() -> None:
        local_card.set_visibility(False)

    def render() -> None:
        panel.update_labels()
        d = st["digest"]
        if d is None or not d.has_data():
            digest_box.set_content("No data to analyze yet. Pick log files or switch to the live buffer, then press Analyze.")
        else:
            digest_box.set_content("```\n" + ad.digest_text(d, bool(panel.roster_sw.value)) + "\n```")
        if st.get("local_for") and st["local_for"] != st["built"]:
            local_card.set_visibility(False)              # the data changed: the old on-screen analysis is out of date
        ev, al = st["events"], st["alerts"]
        ev_rows = [{**e, "name": app.name_for(e["address"]), "id": i} for i, e in enumerate(ev[-TABLE_ROWS:])]
        ev_table.rows = ev_rows
        ev_table.update()
        al_table.rows = [{**a, "id": i} for i, a in enumerate(al[-TABLE_ROWS:])]
        al_table.update()
        ev_note.set_text(f"Showing the last {len(ev_rows):,} of {len(ev):,} events (oldest first)."
                         if len(ev) > TABLE_ROWS else f"{len(ev):,} events.")
        al_note.set_text(f"{len(al):,} alert rows.")

    # ------------------------------------------------------------------ layout
    with ui.column().classes("w-full gap-3"):
        ui.label("Analysis").classes("text-base font-semibold")
        ui.label("Everything on this page is LOCAL: it runs on this PC, uses no AI and sends nothing anywhere. Choose the "
                 "data, press Analyze, then read the digest, show the local analysis on screen, build the Word report, "
                 "or search the log viewer. To get an AI's view of the data, use the AI Assist page.") \
            .classes("text-xs text-slate-400")

        with ui.row().classes("w-full gap-3 items-stretch flex-wrap"):
            panel.build_card("1. Data source (local, this PC)")
            with ui.card().classes("flex-[2] min-w-[300px] bg-slate-900 gap-1"):
                ui.label("2. Session digest and local analysis (local, no AI)").classes("text-sm font-semibold")
                digest_box = ui.markdown("Pick log files, then press Analyze.").classes("w-full text-xs overflow-x-auto")
                with ui.row().classes("items-center gap-3 flex-wrap"):
                    ui.button("Show local analysis", icon="fact_check", on_click=show_local_analysis).props("dense outline")
                    ui.button("Build report (.docx)", icon="description", on_click=make_report).props("dense outline")
                    ui.label("Show local analysis: a shortened analysis on screen. Build report: the full version as a "
                             "Word document with more tables and samples. Both are local, no AI.") \
                        .classes("text-xs text-slate-400")
                report_link = ui.markdown("").classes("text-xs")
                report_link.set_visibility(False)

        with ui.card().classes("w-full bg-slate-900 gap-1") as local_card:
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Local analysis (on screen)").classes("text-sm font-semibold")
                ui.button("Hide", icon="close", on_click=hide_local_analysis).props("dense flat")
            local_box = ui.markdown("").classes("w-full text-xs overflow-x-auto")
        local_card.set_visibility(False)

        # ---- log viewer
        with ui.card().classes("w-full bg-slate-900 gap-2"):
            ui.label("3. Log viewer (local, this PC)").classes("text-sm font-semibold")
            flt = ui.input("Search").props("outlined dense clearable").classes("w-64")
            with ui.tabs().props("dense") as vtabs:
                t_ev = ui.tab("Events")
                t_al = ui.tab("Alerts")
            with ui.tab_panels(vtabs, value=t_ev).classes("w-full bg-transparent"):
                with ui.tab_panel(t_ev).classes("p-0 gap-1"):
                    ev_note = ui.label("").classes("text-xs text-slate-500")
                    with ui.element("div").classes("w-full overflow-x-auto"):
                        ev_table = ui.table(
                            columns=[
                                {"name": "timestamp", "label": "Time", "field": "timestamp", "align": "left"},
                                {"name": "event_type", "label": "Type", "field": "event_type", "align": "left", "sortable": True},
                                {"name": "address", "label": "Address", "field": "address", "align": "left", "sortable": True},
                                {"name": "name", "label": "Name", "field": "name", "align": "left"},
                                {"name": "summary", "label": "Decoded Message", "field": "summary", "align": "left"},
                            ], rows=[], row_key="id", pagination=25,
                        ).props("dense flat").classes("w-full font-mono text-xs")
                with ui.tab_panel(t_al).classes("p-0 gap-1"):
                    al_note = ui.label("").classes("text-xs text-slate-500")
                    with ui.element("div").classes("w-full overflow-x-auto"):
                        al_table = ui.table(
                            columns=[
                                {"name": "stamp", "label": "First seen", "field": "stamp", "align": "left", "sortable": True},
                                {"name": "severity", "label": "Severity", "field": "severity", "align": "left", "sortable": True},
                                {"name": "category", "label": "Category", "field": "category", "align": "left", "sortable": True},
                                {"name": "message", "label": "Message", "field": "message", "align": "left"},
                                {"name": "count", "label": "Count", "field": "count", "align": "right"},
                            ], rows=[], row_key="id", pagination=25,
                        ).props("dense flat").classes("w-full text-xs")
            ev_table.bind_filter_from(flt, "value")
            al_table.bind_filter_from(flt, "value")


    render()

    def refresh() -> None:
        panel.rescan()
        panel.refresh_roster_label()

    return refresh
