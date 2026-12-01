"""Analysis page (DIAGNOSE group): local session digest and log viewer, plus an optional prompt for Gemini.

Release 3.0 works with no account, no key and no subscription. Everything shown here is built offline by
ai_digest.py; nothing leaves this PC unless the user copies the prompt (or downloads a file) and pastes it
into an AI service. The page only reads log files; it never changes layout state."""
import asyncio
import hashlib
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import List

from fastapi import HTTPException
from fastapi.responses import FileResponse
from nicegui import app as nicegui_app, ui

import ai_digest as ad
import ai_report
import housekeeping as hk
from config import save_config

log = logging.getLogger("totaltraintool")
GEMINI_URL = "https://gemini.google.com"
TABLE_ROWS = 3000                    # most rows put into the log-viewer tables (keeps the browser responsive)
RESCAN_S = 5.0

# Copy and download run in the browser inside the tap itself. iPadOS Safari only allows clipboard access
# directly from a user gesture, so these do not go through the server.
COPY_JS = """() => {
  const t = document.getElementById('ttt-ai-prompt'); if (!t) return;
  t.focus(); t.select(); t.setSelectionRange(0, t.value.length);
  let ok = false; try { ok = document.execCommand('copy'); } catch (e) {}
  if (!ok && navigator.clipboard) { navigator.clipboard.writeText(t.value); }
}"""


REPORT_NAME = re.compile(r"ttt_analysis_report_\d{8}_\d{6}\.docx")
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_SAVED_REPORTS = 20       # newest reports kept in <log folder>/ai_reports
MAX_SAVED_PROMPTS = 50       # newest copies of sent prompts kept in <log folder>/ai_prompts


def _download_js(filename: str) -> str:
    return ("() => { const t = document.getElementById('ttt-ai-prompt'); if (!t) return;"
            " const b = new Blob([t.value], {type: 'text/markdown'}); const a = document.createElement('a');"
            f" a.href = URL.createObjectURL(b); a.download = '{filename}'; document.body.appendChild(a);"
            " a.click(); a.remove(); }")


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


def build(app, shell):
    cfg = app.cfg
    st = {"events": [], "alerts": [], "digest": None, "source": "", "problems": [], "busy": False,
          "files_sig": None, "last_scan": 0.0, "built": ""}

    def rescan(force: bool = False) -> None:
        if not force and time.monotonic() - st["last_scan"] < RESCAN_S:
            return
        st["last_scan"] = time.monotonic()
        rows = [r for r in hk.list_files(app._log_dir(), protect=app.stream_logger.open_files()) if ad.classify(r["name"])]
        rows.sort(key=lambda r: (r["mtime"], r["name"]), reverse=True)
        sig = tuple((r["name"], r["size"]) for r in rows)
        if sig == st["files_sig"]:
            return
        first = st["files_sig"] is None
        st["files_sig"] = sig
        opts = {r["name"]: f"{r['name']}  ({hk.fmt_size(r['size'])}, {hk.fmt_time(r['mtime'])})" for r in rows}
        file_select.set_options(opts)
        keep = [n for n in (file_select.value or []) if n in opts]
        if first and not keep:                   # default: newest stream log + newest alert log
            ev = next((r["name"] for r in rows if ad.classify(r["name"]) == "events"), None)
            al = next((r["name"] for r in rows if ad.classify(r["name"]) == "alerts"), None)
            keep = [n for n in (ev, al) if n]
        file_select.value = keep
        files_hint.set_text("" if rows else "No saved logs yet. Turn on 'Continuous log to file' on the Stream page, "
                                            "or use 'Save live buffer to logs' below.")

    # ------------------------------------------------------------------ actions
    async def analyze() -> None:
        if st["busy"]:
            return
        st["busy"] = True
        spinner.set_visibility(True)
        try:
            include = bool(roster_sw.value)
            if mode.value == "live":
                events = ad.events_from_live(app.events)
                alerts = ad.alerts_from_live(app.engine.log.all())
                source, problems = "live buffer", []
            else:
                names = list(file_select.value or [])
                paths = [Path(app._log_dir()) / n for n in names]
                events, alerts, problems = await asyncio.to_thread(ad.load_files, paths)
                source = ", ".join(names) if names else "no files selected"
            digest = await asyncio.to_thread(ad.build_digest, events, alerts, app.roster, source, include)
            st.update(events=events, alerts=alerts, digest=digest, source=source, problems=problems,
                      built=datetime.now().strftime("%H:%M:%S"))
            log.info("AI ANALYSIS built: mode=%s files=%d events=%d alerts=%d problems=%d",
                     mode.value, len(file_select.value or []) if mode.value != "live" else 0,
                     len(events), len(alerts), len(problems))
            render()
        except Exception as exc:                 # never let a bad file break the page
            log.warning("ANALYSIS failed: %s: %s", type(exc).__name__, exc)
            ui.notify(f"Could not analyze: {exc}", type="negative")
        finally:
            st["busy"] = False
            spinner.set_visibility(False)

    async def save_live_and_analyze() -> None:
        if not app.events and not app.engine.log.all():
            ui.notify("The live buffer is empty. Start a capture first.", type="warning")
            return
        try:
            a = app.export_alerts(notify=False)
            p = app.export_logs("csv", notify=False)
        except OSError as exc:
            ui.notify(f"Could not save logs: {exc}", type="negative")
            return
        rescan(force=True)
        names = [x.name for x in (p, a) if x and x.exists()]
        log.info("ANALYSIS live buffer saved to logs: %s", ", ".join(names) or "nothing written")
        mode.value = "files"
        file_select.value = names
        ui.notify("Saved the live buffer to the log folder. Analyzing the saved files.", type="positive")
        await analyze()

    def on_mode(_=None) -> None:
        is_live = mode.value == "live"
        log.info("ANALYSIS data source: %s", "live buffer" if is_live else "saved logs")
        files_box.set_visibility(not is_live)
        live_box.set_visibility(is_live)

    def persist(_=None) -> None:
        cfg.ai_include_roster = bool(roster_sw.value)
        try:
            cfg.ai_max_rows = max(20, min(400, int(rows_in.value or 150)))
        except (TypeError, ValueError):
            cfg.ai_max_rows = 150
        save_config(cfg)

    # ------------------------------------------------------------------ rendering
    def make_prompt() -> str:
        d = st["digest"]
        if d is None or not d.has_data():
            return ""
        return ad.build_prompt(d, st["events"], question.value or "", app.roster,
                               include_roster=bool(roster_sw.value), max_rows=int(cfg.ai_max_rows or 150),
                               alerts=st["alerts"])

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
                                    bool(roster_sw.value), __version__)
            for old in sorted(folder.glob("ttt_analysis_report_*.docx"))[:-MAX_SAVED_REPORTS]:
                old.unlink()
        except Exception as exc:
            log.warning("ANALYSIS report failed: %s: %s", type(exc).__name__, exc)
            ui.notify(f"Could not build the report: {exc}", type="negative")
            return
        log.info("ANALYSIS report built: ai_reports/%s (%d events, %d alerts, roster names %s)", name,
                 len(st["events"]), d.alert_total, "on" if roster_sw.value else "off")
        report_link.set_content(f"[Download again: {name}](/ai/report/{name})")
        report_link.set_visibility(True)
        ui.download(f"/ai/report/{name}")
        ui.notify("Report built. Your browser will save it as a Word document.", type="positive")

    def record_prompt(action: str) -> None:
        """Keep a local copy of exactly what was copied, opened or downloaded for Gemini, and log what it held.
        The program log gets counts and the file name only; the prompt text stays in the copy on this PC."""
        txt = prompt_box.value or ""
        if not txt:
            return
        digest8 = hashlib.sha256(txt.encode("utf-8")).hexdigest()[:8]
        rows = ad.select_rows(st["events"], question.value or "", int(cfg.ai_max_rows or 150), st["alerts"])
        new_alerts = [a for a in st["alerts"] if a.get("new", True)] or st["alerts"]
        cats = ",".join(sorted({a["category"] for a in new_alerts})) or "-"
        folder = Path(app._log_dir()) / "ai_prompts"
        name = st.get("sent", {}).get(digest8)
        if not name:
            name = f"ttt_ai_prompt_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{digest8}.md"
            try:
                folder.mkdir(parents=True, exist_ok=True)
                (folder / name).write_text(txt, encoding="utf-8")
                for old in sorted(folder.glob("ttt_ai_prompt_*.md"))[:-MAX_SAVED_PROMPTS]:
                    old.unlink()
            except OSError as exc:
                log.warning("ANALYSIS could not save a copy of the prompt: %s", exc)
                name = "(not saved)"
            st.setdefault("sent", {})[digest8] = name
        log.info("ANALYSIS %s: %d chars, %d event rows, %d alerts (%s), roster names %s, question %d chars, "
                 "source=%s, id=%s, copy=ai_prompts/%s", action, len(txt), len(rows), len(new_alerts), cats,
                 "on" if roster_sw.value else "off", len(question.value or ""), st.get("source") or "-", digest8, name)

    def render_prompt(_=None) -> None:
        txt = make_prompt()
        sig = (len(txt), len(question.value or ""), bool(roster_sw.value))
        if txt and sig != st.get("prompt_sig"):          # log changes only, never the prompt or question text
            st["prompt_sig"] = sig
            rows = len(ad.select_rows(st["events"], question.value or "", int(cfg.ai_max_rows or 150), st["alerts"]))
            log.info("ANALYSIS prompt built: %d chars, %d event rows, roster names %s, question %d chars",
                     len(txt), rows, "on" if roster_sw.value else "off", len(question.value or ""))
        prompt_box.value = txt
        size_lbl.set_text(f"{len(txt):,} characters (about {len(txt) // 4:,} tokens)" if txt else "")

    def render() -> None:
        d = st["digest"]
        if d is None or not d.has_data():
            digest_box.set_content("No data to analyze yet. Pick log files or switch to the live buffer, then press Analyze.")
        else:
            digest_box.set_content("```\n" + ad.digest_text(d, bool(roster_sw.value)) + "\n```")
        built_lbl.set_text(f"Built {st['built']}" if st["built"] else "")
        problem_lbl.set_text("; ".join(st["problems"]))
        render_prompt()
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
        ui.label("Three layers, from local to optional AI:  (1) LOCAL analysis on this PC: the data source, the session "
                 "digest and the log viewer, with no AI and nothing sent anywhere;  (2) GEMINI-ASSISTED by copy and "
                 "paste: this page builds a prompt, and you paste it into gemini.google.com yourself if you want an AI's "
                 "view;  (3) an in-app Gemini chat that will use your own key is planned for a later release and is not "
                 "available yet. Nothing on this page sends data to Google.").classes("text-xs text-slate-400")

        with ui.row().classes("w-full gap-3 items-stretch flex-wrap"):
            # ---- data source
            with ui.card().classes("flex-1 min-w-[300px] bg-slate-900 gap-2"):
                ui.label("1. Data source (local, this PC)").classes("text-sm font-semibold")
                mode = ui.toggle({"files": "Saved logs", "live": "Live buffer"}, value="files", on_change=on_mode)
                with ui.column().classes("w-full gap-1") as files_box:
                    file_select = ui.select({}, multiple=True, label="Log files (stream and alert logs)") \
                        .props("use-chips dense outlined").classes("w-full")
                    files_hint = ui.label("").classes("text-xs text-amber-400")
                    with ui.row().classes("gap-2 items-center"):
                        ui.button("Download selected", icon="download",
                                  on_click=lambda: [ui.download(f"/ai/logfile/{n}") for n in (file_select.value or [])]) \
                            .props("dense outline")
                with ui.column().classes("w-full gap-1") as live_box:
                    ui.label(f"The live buffer holds only the newest {int(cfg.max_log_messages)} events and the alert "
                             "history. For a longer view, save it to a log first.").classes("text-xs text-slate-400")
                live_box.set_visibility(False)
                ui.button("Save live buffer to logs, then analyze", icon="save", on_click=save_live_and_analyze) \
                    .props("dense outline").classes("w-full")
                roster_lbl = ui.label("").classes("text-xs text-slate-400")
                roster_sw = ui.switch("Include JMRI roster names", value=bool(cfg.ai_include_roster), on_change=persist)
                with ui.row().classes("items-center gap-2"):
                    ui.button("Analyze", icon="analytics", on_click=analyze).props("color=primary")
                    spinner = ui.spinner(size="sm")
                    spinner.set_visibility(False)
                    built_lbl = ui.label("").classes("text-xs text-slate-500")
                problem_lbl = ui.label("").classes("text-xs text-red-400")

            # ---- digest
            with ui.card().classes("flex-[2] min-w-[300px] bg-slate-900 gap-1"):
                ui.label("2. Session digest (local, no AI)").classes("text-sm font-semibold")
                digest_box = ui.markdown("Pick log files, then press Analyze.").classes("w-full text-xs overflow-x-auto")
                with ui.row().classes("items-center gap-3 flex-wrap"):
                    ui.button("Build report (.docx)", icon="description", on_click=make_report).props("dense outline")
                    ui.label("A formatted Word report: summary, tables and samples of the relevant events. "
                             "Local, no AI.").classes("text-xs text-slate-400")
                report_link = ui.markdown("").classes("text-xs")
                report_link.set_visibility(False)

        # ---- question + prompt
        with ui.card().classes("w-full bg-slate-900 gap-2"):
            ui.label("3. Build a prompt (local, this PC)").classes("text-sm font-semibold")
            with ui.row().classes("gap-2 flex-wrap"):
                for label, text in ad.QUICK_PROMPTS.items():
                    ui.button(label, on_click=lambda t=text: (question.set_value(t), render_prompt())) \
                        .props("dense outline no-caps size=sm")
            question = ui.input("Your question (mention a loco address, slot or turnout number to focus on it)") \
                .props("outlined dense clearable").classes("w-full")
            question.on("blur", render_prompt)
            question.on("keydown.enter", render_prompt)
            with ui.row().classes("items-center gap-3"):
                rows_in = ui.number("Event rows in prompt", value=int(cfg.ai_max_rows or 150), min=20, max=400,
                                    format="%.0f", on_change=persist).props("dense outlined").classes("w-44")
                ui.button("Update prompt", icon="refresh", on_click=render_prompt).props("dense flat")
            prompt_box = ui.textarea("Prompt preview: exactly what you will paste (IP addresses, Wi-Fi names, "
                                     "file paths and keys are removed)") \
                .props("outlined readonly autogrow input-style='max-height:260px;font-family:monospace;font-size:12px' "
                       "for=ttt-ai-prompt").classes("w-full")
            size_lbl = ui.label("").classes("text-xs text-slate-500")
            ui.label("Gemini-assisted (optional): the buttons below only copy or save the prompt, or open Google's site. "
                     "You paste it into Gemini yourself.").classes("text-xs text-sky-300 mt-1")
            with ui.row().classes("gap-2 items-center flex-wrap"):
                copy_btn = ui.button("Copy prompt", icon="content_copy").props("color=primary")
                copy_btn.on("click", js_handler=COPY_JS)
                def on_copy() -> None:
                    record_prompt("Copy prompt pressed")
                    ui.notify("Copied. If your device blocked it, press and hold the preview text and choose Copy.",
                              type="info")

                copy_btn.on("click", on_copy)
                ui.link("Open gemini.google.com", GEMINI_URL, new_tab=True) \
                    .classes("text-sm px-3 py-1 rounded bg-slate-700 no-underline text-white") \
                    .on("click", lambda: record_prompt("Open gemini.google.com pressed"))
                fname = f"ttt_ai_prompt_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
                dl_btn = ui.button("Download prompt (.md)", icon="download").props("dense outline")
                dl_btn.on("click", js_handler=_download_js(fname))
                dl_btn.on("click", lambda: record_prompt("Download prompt pressed"))
            ui.label("Paste the prompt into Gemini. To include a whole log file, use Download selected above and "
                     "attach the file in Gemini. gemini.google.com may ask you to sign in with a Google account; "
                     "signing in is optional for this page, because the digest, log viewer, copy and download work "
                     "without any Google account. Free Gemini accounts may use what you paste to improve Google's "
                     "products; check your account's data settings.").classes("text-xs text-slate-500")
            with ui.expansion("Google account and API key help", icon="help_outline").classes("w-full text-sm"):
                with ui.column().classes("gap-1 text-xs text-slate-300"):
                    ui.label("This page needs no key and no sign-in. An optional in-app chat (planned) will use your own "
                             "free Google AI Studio key, which you can already store and test in Setup > AI Assistant. "
                             "TotalTrainTool never sees your Google sign-in; the only credential it uses is a key you "
                             "paste in yourself.")
                    ui.label("How to get a key").classes("font-semibold mt-1")
                    ui.label("1. Go to aistudio.google.com and sign in with a personal Google account.")
                    ui.label("2. Create an API key (aistudio.google.com/apikey).")
                    ui.label("3. Copy it and paste it into Setup > AI Assistant (on the PC), then press Test key. Keep "
                             "it private: do not share it, and do not paste it into prompts or support messages.")
                    ui.link("Open Google AI Studio: API keys", "https://aistudio.google.com/apikey", new_tab=True) \
                        .classes("text-sky-400")
                    ui.label("If a key does not work").classes("font-semibold mt-1")
                    for line in (
                        "A work or school Google account may have AI Studio or the Gemini API turned off by its administrator. Try a personal account.",
                        "The free tier may not be offered in every country or region.",
                        "The key may be restricted to other apps or services in Google's settings, or may have been deleted.",
                        "A typo or an extra space or line break when pasting. Copy the key again.",
                        "The free quota may be used up for now. Wait, or choose a different model.",
                        "This PC may be joined only to the LNWI Wi-Fi, which has no internet access.",
                    ):
                        ui.label("- " + line)
                    ui.label("Google's rules and limits change, so check Google's current terms. A step-by-step guide is in "
                             "the doc folder of the program: Getting your own Google AI API.pdf.").classes("text-slate-400")

        # ---- log viewer
        with ui.card().classes("w-full bg-slate-900 gap-2"):
            ui.label("Log viewer (local, this PC)").classes("text-sm font-semibold")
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

    on_mode()

    def refresh() -> None:
        rescan()
        n = app.roster.count
        roster_lbl.set_text(f"Roster: {n} locomotives loaded." if n else
                            "No roster loaded (Setup > Roster). Locomotives will show as addresses only.")
        pre = getattr(shell, "ai_question", "")
        if pre:                                   # set by the Stream page's "Send to Analysis" shortcut
            shell.ai_question = ""
            question.set_value(pre)
            render_prompt()

    return refresh
