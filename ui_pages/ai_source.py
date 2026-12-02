"""The data-source card shared by the Analysis and AI Assist pages: choose saved logs or the live buffer, press Analyze,
and keep the result (events, alerts, digest) for the page that owns the panel.

Each page has its own panel and its own result, so changing the data on one page never changes the other. The Analysis
page publishes what it last analyzed (shell.analysis_shared); the AI Assist panel starts from that and can be overridden
by choosing other data there and pressing Analyze. Everything here is local: nothing is sent anywhere."""
import asyncio
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from nicegui import ui

import ai_digest as ad
import housekeeping as hk
from config import save_config

log = logging.getLogger("totaltraintool")
RESCAN_S = 5.0


class SourcePanel:
    def __init__(self, app, shell, name: str, on_built: Callable[[], None], publish: bool = False) -> None:
        self.app, self.shell, self.cfg = app, shell, app.cfg
        self.name = name                      # "analysis" or "assist": used in log lines
        self.on_built = on_built              # the page redraws itself when new data arrives
        self.publish = publish                # the Analysis page shares its result with AI Assist
        self.st = {"events": [], "alerts": [], "digest": None, "source": "", "problems": [], "busy": False,
                   "files_sig": None, "last_scan": 0.0, "built": "", "own": False, "adopted": 0.0, "origin": ""}

    # ------------------------------------------------------------------ card
    def build_card(self, title: str = "1. Data source (local, this PC)") -> None:
        cfg = self.cfg
        with ui.card().classes("flex-1 min-w-[300px] bg-slate-900 gap-2"):
            ui.label(title).classes("text-sm font-semibold")
            self.mode = ui.toggle({"files": "Saved logs", "live": "Live buffer"}, value="files", on_change=self.on_mode)
            with ui.column().classes("w-full gap-1") as self.files_box:
                self.file_select = ui.select({}, multiple=True, label="Log files (stream and alert logs)") \
                    .props("use-chips dense outlined").classes("w-full")
                self.files_hint = ui.label("").classes("text-xs text-amber-400")
                with ui.row().classes("gap-2 items-center"):
                    ui.button("Download selected", icon="download",
                              on_click=lambda: [ui.download(f"/ai/logfile/{n}") for n in (self.file_select.value or [])]) \
                        .props("dense outline")
            with ui.column().classes("w-full gap-1") as self.live_box:
                ui.label(f"The live buffer holds only the newest {int(cfg.max_log_messages)} events and the alert "
                         "history. For a longer view, save it to a log first.").classes("text-xs text-slate-400")
            self.live_box.set_visibility(False)
            ui.button("Save live buffer to logs, then analyze", icon="save", on_click=self.save_live_and_analyze) \
                .props("dense outline").classes("w-full")
            self.roster_lbl = ui.label("").classes("text-xs text-slate-400")
            self.roster_sw = ui.switch("Include JMRI roster names", value=bool(cfg.ai_include_roster),
                                       on_change=self.persist)
            with ui.row().classes("items-center gap-2"):
                ui.button("Analyze", icon="analytics", on_click=self.analyze).props("color=primary")
                self.spinner = ui.spinner(size="sm")
                self.spinner.set_visibility(False)
                self.built_lbl = ui.label("").classes("text-xs text-slate-500")
            self.problem_lbl = ui.label("").classes("text-xs text-red-400")
        self.on_mode(quiet=True)

    # ------------------------------------------------------------------ helpers
    def log_dir(self) -> Path:
        return Path(self.app._log_dir())

    def rescan(self, force: bool = False) -> None:
        st = self.st
        if not force and time.monotonic() - st["last_scan"] < RESCAN_S:
            return
        st["last_scan"] = time.monotonic()
        rows = [r for r in hk.list_files(self.app._log_dir(), protect=self.app.stream_logger.open_files())
                if ad.classify(r["name"])]
        rows.sort(key=lambda r: (r["mtime"], r["name"]), reverse=True)
        sig = tuple((r["name"], r["size"]) for r in rows)
        if sig == st["files_sig"]:
            return
        first = st["files_sig"] is None
        st["files_sig"] = sig
        opts = {r["name"]: f"{r['name']}  ({hk.fmt_size(r['size'])}, {hk.fmt_time(r['mtime'])})" for r in rows}
        self.file_select.set_options(opts)
        keep = [n for n in (self.file_select.value or []) if n in opts]
        if first and not keep:                   # default: newest stream log + newest alert log
            ev = next((r["name"] for r in rows if ad.classify(r["name"]) == "events"), None)
            al = next((r["name"] for r in rows if ad.classify(r["name"]) == "alerts"), None)
            keep = [n for n in (ev, al) if n]
        self.file_select.value = keep
        self.files_hint.set_text("" if rows else "No saved logs yet. Turn on 'Continuous log to file' on the Message "
                                                 "Stream page, or use 'Save live buffer to logs' below.")

    def refresh_roster_label(self) -> None:
        n = self.app.roster.count
        self.roster_lbl.set_text(f"Roster: {n} locomotives loaded." if n else
                                 "No roster loaded (Setup > Roster). Locomotives will show as addresses only.")

    def has_data(self) -> bool:
        d = self.st["digest"]
        return d is not None and d.has_data()

    # ------------------------------------------------------------------ actions
    async def analyze(self) -> None:
        st = self.st
        if st["busy"]:
            return
        st["busy"] = True
        self.spinner.set_visibility(True)
        try:
            include = bool(self.roster_sw.value)
            if self.mode.value == "live":
                events = ad.events_from_live(self.app.events)
                alerts = ad.alerts_from_live(self.app.engine.log.all())
                source, problems = "live buffer", []
            else:
                names = list(self.file_select.value or [])
                paths = [self.log_dir() / n for n in names]
                events, alerts, problems = await asyncio.to_thread(ad.load_files, paths)
                source = ", ".join(names) if names else "no files selected"
            digest = await asyncio.to_thread(ad.build_digest, events, alerts, self.app.roster, source, include)
            st.update(events=events, alerts=alerts, digest=digest, source=source, problems=problems,
                      built=datetime.now().strftime("%H:%M:%S"), own=True, origin="")
            log.info("AI ANALYSIS built (%s): mode=%s files=%d events=%d alerts=%d problems=%d", self.name,
                     self.mode.value, len(self.file_select.value or []) if self.mode.value != "live" else 0,
                     len(events), len(alerts), len(problems))
            if self.publish:
                self.shell.analysis_shared = {
                    "mode": self.mode.value, "files": list(self.file_select.value or []),
                    "roster": include, "events": events, "alerts": alerts, "digest": digest, "source": source,
                    "problems": problems, "built": st["built"], "token": time.monotonic()}
            self.on_built()
        except Exception as exc:                 # never let a bad file break the page
            log.warning("ANALYSIS failed: %s: %s", type(exc).__name__, exc)
            ui.notify(f"Could not analyze: {exc}", type="negative")
        finally:
            st["busy"] = False
            self.spinner.set_visibility(False)

    async def save_live_and_analyze(self) -> None:
        app = self.app
        if not app.events and not app.engine.log.all():
            ui.notify("The live buffer is empty. Start a capture first.", type="warning")
            return
        try:
            a = app.export_alerts(notify=False)
            p = app.export_logs("csv", notify=False)
        except OSError as exc:
            ui.notify(f"Could not save logs: {exc}", type="negative")
            return
        self.rescan(force=True)
        names = [x.name for x in (p, a) if x and x.exists()]
        log.info("ANALYSIS live buffer saved to logs: %s", ", ".join(names) or "nothing written")
        self.mode.value = "files"
        self.file_select.value = names
        ui.notify("Saved the live buffer to the log folder. Analyzing the saved files.", type="positive")
        await self.analyze()

    def on_mode(self, _=None, quiet: bool = False) -> None:
        is_live = self.mode.value == "live"
        if not quiet:
            log.info("ANALYSIS data source (%s): %s", self.name, "live buffer" if is_live else "saved logs")
        self.files_box.set_visibility(not is_live)
        self.live_box.set_visibility(is_live)

    def persist(self, _=None) -> None:
        self.cfg.ai_include_roster = bool(self.roster_sw.value)
        save_config(self.cfg)

    # ------------------------------------------------------------------ AI Assist starts from the Analysis page
    def can_adopt(self) -> bool:
        sh = getattr(self.shell, "analysis_shared", None)
        return bool(sh) and sh["token"] != self.st["adopted"]

    def adopt(self, announce: bool = False) -> bool:
        """Take the selections and result of the Analysis page as this panel's data (the default offer)."""
        sh = getattr(self.shell, "analysis_shared", None)
        if not sh:
            if announce:
                ui.notify("Nothing has been analyzed on the Analysis page yet.", type="warning")
            return False
        self.rescan(force=True)
        self.mode.value = sh["mode"]
        keep = [n for n in sh["files"] if n in (self.file_select.options or {})]
        self.file_select.value = keep
        self.roster_sw.value = sh["roster"]
        self.st.update(events=sh["events"], alerts=sh["alerts"], digest=sh["digest"], source=sh["source"],
                       problems=sh["problems"], built=sh["built"], adopted=sh["token"], own=False,
                       origin=f"the Analysis page (built {sh['built']})")
        log.info("AI ASSIST data taken from the Analysis page: events=%d alerts=%d", len(sh["events"]), len(sh["alerts"]))
        self.on_built()
        return True

    def maybe_adopt(self) -> None:
        """Called regularly by AI Assist: until the user analyzes here, follow the Analysis page."""
        if not self.st["own"] and self.can_adopt():
            self.adopt()

    def update_labels(self) -> None:
        st = self.st
        self.built_lbl.set_text((f"Using data from {st['origin']}" if st["origin"] else f"Built {st['built']}")
                                if st["built"] else "")
        self.problem_lbl.set_text("; ".join(st["problems"]))
