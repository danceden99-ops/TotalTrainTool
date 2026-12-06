"""AI Assist page (DIAGNOSE group): get an AI's view of the data, two ways. Everything on the Analysis page is local; this
page is where data can leave the PC, and only by something you do:

  * copy and paste: the page builds a prompt and you paste it into gemini.google.com yourself (nothing is sent by the app);
  * the API chat: with your own free Google AI Studio or Groq key, the Send button sends your question, and on the first
    message the digest and relevant event rows, to the provider you chose.

The page has its own data picker. It starts from whatever was last analyzed on the Analysis page and can be overridden
by choosing other data here and pressing Analyze. The page only reads log files; it never changes layout state."""
import asyncio
import hashlib
import logging
import time
from datetime import datetime
from pathlib import Path

from nicegui import ui

import ai_chat
import ai_client
import ai_digest as ad
import ai_providers as prov
import ai_settings
from config import save_config
from ui_pages.ai_source import SourcePanel

log = logging.getLogger("totaltraintool")
GEMINI_URL = "https://gemini.google.com"
MAX_SAVED_PROMPTS = ai_chat.MAX_SAVED_PROMPTS   # newest copies of sent prompts kept in <log folder>/ai_prompts

# Copy and download run in the browser inside the tap itself. iPadOS Safari only allows clipboard access
# directly from a user gesture, so these do not go through the server.
COPY_JS = """() => {
  const t = document.getElementById('ttt-ai-prompt'); if (!t) return;
  t.focus(); t.select(); t.setSelectionRange(0, t.value.length);
  let ok = false; try { ok = document.execCommand('copy'); } catch (e) {}
  if (!ok && navigator.clipboard) { navigator.clipboard.writeText(t.value); }
}"""


def _download_js(filename: str) -> str:
    return ("() => { const t = document.getElementById('ttt-ai-prompt'); if (!t) return;"
            " const b = new Blob([t.value], {type: 'text/markdown'}); const a = document.createElement('a');"
            f" a.href = URL.createObjectURL(b); a.download = '{filename}'; document.body.appendChild(a);"
            " a.click(); a.remove(); }")




def build(app, shell):
    cfg = app.cfg
    if not cfg.ai_enabled:                      # "Disable AI functions" in Setup: no controls, no timers, no network
        ui.label("AI Assist is turned off. Run the Setup Wizard again to enable it.").classes("text-sm text-slate-400")
        return lambda: None
    panel = SourcePanel(app, shell, "assist", on_built=lambda: render())
    st = panel.st

    def persist_rows(_=None) -> None:
        try:
            cfg.ai_max_rows = max(20, min(400, int(rows_in.value or 150)))
        except (TypeError, ValueError):
            cfg.ai_max_rows = 150
        save_config(cfg)

    # ------------------------------------------------------------------ AI chat (card 4)
    chat = ai_chat.ChatSession()
    cst = {"busy": False, "limit": 0, "limit_for": ("", ""), "sends": 0, "loading": {}, "loaded": set(), "opts": None}
    pmodels = {p: {} for p in prov.PROVIDERS}            # provider -> {model id: label} for the model drop-down
    for slot0 in (prov.primary(cfg), prov.backup(cfg)):
        if slot0:
            pmodels[slot0.provider][slot0.model] = slot0.model
    is_local = ai_settings.is_local_client()

    def chosen():
        """The provider and model picked on the card, or None."""
        p, m = (prov_sel.value or ""), (model_sel.value or "")
        return prov.Slot(p, str(m)) if p in prov.PROVIDERS and m else None

    def chat_ready() -> bool:
        return prov.ready(cfg, chosen())

    def chat_model() -> str:
        sl = chosen()
        return sl.model if sl else ""

    async def ensure_limit() -> None:
        sl = chosen()
        if not sl or not chat_ready() or cst["limit_for"] == (sl.provider, sl.model):
            return
        cst["limit_for"] = (sl.provider, sl.model)
        cst["limit"] = await asyncio.to_thread(prov.input_limit, sl.provider, prov.key_for(cfg, sl.provider), sl.model)
        update_meter()

    def fill_models(provider: str, keep: str = "") -> None:
        opts = dict(pmodels.get(provider, {}))
        model_sel.set_options(opts)
        pick = keep if keep in opts else next((s0.model for s0 in (prov.primary(cfg), prov.backup(cfg))
                                               if s0 and s0.provider == provider and s0.model in opts), None)
        model_sel.value = pick

    async def on_choice(_=None) -> None:
        sl = chosen()
        usage_link.set_text(prov.usage_label(sl.provider if sl else prov_sel.value or prov.GEMINI))
        usage_link.props(f"href={prov.usage_url(sl.provider if sl else prov_sel.value or prov.GEMINI)}")
        cst["limit"], cst["limit_for"] = 0, ("", "")
        update_notes()
        await ensure_limit()

    async def on_provider(_=None) -> None:
        fill_models(prov_sel.value or "")
        p = prov_sel.value or ""
        if p and p not in cst["loaded"]:
            await load_models(p, announce=False)

    async def load_models(p: str, announce: bool = True) -> None:
        """Fetch a provider's current model list so any of its models can be chosen here."""
        if not p or not prov.key_for(cfg, p) or cst["loading"].get(p):
            return
        cst["loading"][p] = True
        try:
            if announce:
                test_lbl.set_text(f"Loading the {prov.NAMES[p]} model list...")
            res = await asyncio.to_thread(prov.test_key, p, prov.key_for(cfg, p))
        finally:
            cst["loading"][p] = False
        if res.ok:
            pmodels[p] = {m["id"]: m["label"] for m in res.models}
            cst["loaded"].add(p)
            if (prov_sel.value or "") == p:
                fill_models(p, model_sel.value or "")
            if announce:
                test_lbl.set_text(f"{len(res.models)} {prov.NAMES[p]} models loaded.")
                test_lbl.classes(remove="text-red-300", add="text-green-400")
        elif announce:
            test_lbl.set_text(res.message)
            test_lbl.classes(remove="text-green-400", add="text-red-300")

    async def refresh_models() -> None:
        p = prov_sel.value or ""
        if not p or not prov.key_for(cfg, p):
            ui.notify("Choose a provider that has a key saved in Setup > AI Assistant.", type="warning")
            return
        await load_models(p)

    async def load_all_models() -> None:
        for p in prov.providers_with_key(cfg):
            if p not in cst["loaded"]:
                await load_models(p, announce=False)

    def sync_providers() -> None:
        """Keys can be added in Setup while this page is open: keep the provider list current."""
        keyed_now = prov.providers_with_key(cfg)
        opts = {p: prov.NAMES[p] for p in keyed_now}
        if opts != cst.get("opts"):
            cst["opts"] = opts
            prov_sel.set_options(opts)
            if (prov_sel.value or "") not in opts:
                st0 = prov.primary(cfg) if prov.ready(cfg, prov.primary(cfg)) else None
                prov_sel.value = st0.provider if st0 else (keyed_now[0] if keyed_now else None)
            for sl in (prov.primary(cfg), prov.backup(cfg)):          # models saved in Setup are always selectable
                if sl:
                    pmodels[sl.provider].setdefault(sl.model, sl.model)
            fill_models(prov_sel.value or "", model_sel.value or "")
            asyncio.ensure_future(load_all_models())

    def update_attach() -> None:
        """Say what the FIRST message will carry (or did carry), so nothing is a surprise before Send."""
        d = st["digest"]
        if chat.started:
            first = next((m for m in chat.messages if m.role == "user"), None)
            attach_lbl.set_text(f"The first message of this conversation carried the digest and {first.data_rows} event "
                                f"rows. Later messages carry only your text, with the conversation so far." if first
                                and first.with_data else "No log data was attached to this conversation.")
            return
        if not data_sw.value:
            attach_lbl.set_text("The first message will go WITHOUT log data (the switch above is off).")
            return
        if d is None or not d.has_data():
            attach_lbl.set_text("The first message will go without log data. Press Analyze above first if you want "
                                "the AI to see it.")
            return
        q = (chat_in.value or "").strip() or (question.value or "").strip()
        key = (q, len(st["events"]), len(st["alerts"]), int(cfg.ai_max_rows or 150), st["built"])
        if cst.get("attach_key") != key:
            cst["attach_key"] = key
            cst["attach_rows"] = len(ad.select_rows(st["events"], q, int(cfg.ai_max_rows or 150), st["alerts"]))
        attach_lbl.set_text(
            f"The first message will attach: the session digest, {cst['attach_rows']} event rows (of "
            f"{len(st['events']):,}), the context around {len(st['alerts'])} alert rows, roster names "
            f"{'on' if roster_sw.value else 'off'}, from {st['source'] or 'the analysis'}. Rows are chosen by the "
            "power/error rows, the events around each alert, and any loco, slot or turnout number in your question; "
            "set the limit with 'Event rows in prompt' in the copy-and-paste card above.")

    def update_meter(_=None) -> None:
        update_attach()
        pending = chat_in.value or ""
        if chat.started is False and pending and st["digest"] is not None and st["digest"].has_data() and data_sw.value:
            pending = pending + "x" * 4 * 600          # the data block added to the first message (rough allowance)
        status = chat.size_status(cst["limit"], pending)
        meter_lbl.set_text(status.text)
        meter_lbl.classes(remove="text-slate-500 text-amber-400 text-red-400",
                          add={"ok": "text-slate-500", "warn": "text-amber-400", "over": "text-red-400"}[status.level])
        can = chat_ready() and is_local and not cst["busy"] and status.can_send
        send_btn.set_enabled(can)

    def update_notes() -> None:
        if not chat_ready():
            note = ("Add a Google AI Studio or Groq key and choose a model in Setup > AI Assistant (on the PC) to use the "
                    "chat." if not prov.providers_with_key(cfg) else "Choose a provider and model above.")
        elif not is_local:
            note = "The chat can only be used from the PC running TotalTrainTool, because it uses the key stored there."
        else:
            note = ""
        chat_note.set_text(note)
        bk = prov.backup(cfg)
        model_lbl.set_text("Backup if this one fails: " + (bk.label() if bk and bk != chosen() else "none"))
        d = st["digest"]
        if chat.has_data and st["built"] != chat.data_stamp:
            stale_lbl.set_text(f"The log data in this conversation was built at {chat.data_stamp}. The Analysis was rebuilt "
                               f"at {st['built'] or 'none'}. Press Clear to start a new conversation with the newer data.")
        elif not chat.started and (d is None or not d.has_data()) and data_sw.value:
            stale_lbl.set_text("No analysis yet, so the first message will go without log data. Press Analyze first "
                               "if you want the AI to see it.")
        else:
            stale_lbl.set_text("")
        update_meter()

    def render_chat() -> None:
        chat_area.clear()
        with chat_area:
            if not chat.messages:
                ui.label("No messages yet. Type a question below. The first message also carries your session digest "
                         "and the relevant event rows (names, addresses and paths scrubbed) unless you turn that off."
                         ).classes("text-xs text-slate-500")
            for m in chat.messages:
                if m.role == "user":
                    with ui.chat_message(name="You", stamp=m.stamp, sent=True).props("bg-color=blue-grey-8 text-color=white"):
                        ui.label(m.text).classes("whitespace-pre-wrap text-white")
                        if m.with_data:
                            with ui.expansion(f"Sent with log data: digest and {m.data_rows} event rows (show exactly what was sent)") \
                                    .classes("text-xs w-full"):
                                ui.label(m.sent_text).classes("whitespace-pre-wrap font-mono text-xs text-white") \
                                    .style("max-height:260px;overflow:auto")
                elif m.role == "model":
                    with ui.chat_message(name=m.source or "AI", stamp=m.stamp):
                        ui.label(m.text).classes("whitespace-pre-wrap")
                        if m.note:
                            ui.label(m.note).classes("text-xs text-amber-400")
                else:
                    with ui.chat_message(name="Problem", stamp=m.stamp).props("bg-color=red-10 text-color=white"):
                        ui.label(m.text).classes("whitespace-pre-wrap text-white")
            if cst["busy"]:
                with ui.row().classes("items-center gap-2"):
                    ui.spinner(size="sm")
                    cst["wait_lbl"] = ui.label("Waiting for the AI...").classes("text-xs text-slate-400")
                tick()
        chat_scroll.scroll_to(percent=1.0)
        update_notes()

    def tick() -> None:
        """Once a second while a request is out: show a moving dots and seconds counter so it is clear the app is
        working, not frozen. The wait itself is unchanged (free tiers can be slow)."""
        if not cst["busy"] or not cst.get("t0"):
            return
        n = int(time.monotonic() - cst["t0"])
        dots = "." * (1 + n % 6)
        if cst.get("testing"):
            test_lbl.set_text(f"Testing{dots}  {n} s")
            return
        lbl = cst.get("wait_lbl")
        if lbl is None:
            return
        extra = ""
        if n >= 15:
            bk = prov.backup(cfg)
            extra = ("  Free tiers can be slow" + ("; the backup model is tried if this one fails." if bk else "."))
        lbl.set_text(f"Waiting for {cst.get('who') or 'the AI'}{dots}  {n} s{extra}")

    async def chat_send() -> None:
        if cst["busy"]:
            return
        text = (chat_in.value or "").strip()
        if not text and not chat.started:
            text = (question.value or "").strip()          # card 3's question, when this box is empty
        if not text:
            ui.notify("Type a question first.", type="warning")
            return
        if not chat_ready():
            ui.notify("Add a key and choose a model in Setup > AI Assistant first.", type="warning")
            return
        if not is_local:
            ui.notify("The chat can only be used from the PC running TotalTrainTool.", type="warning")
            return
        await ensure_limit()
        slot = chosen()
        model = slot.short()
        first = not chat.started
        data_text, rows = None, 0
        d = st["digest"]
        if first and data_sw.value and d is not None and d.has_data():
            data_text, rows = ad.build_data_text(d, st["events"], text, app.roster, include_roster=bool(roster_sw.value),
                                                 max_rows=int(cfg.ai_max_rows or 150), alerts=st["alerts"])
        status = chat.size_status(cst["limit"], data_text or text)
        if not status.can_send:
            ui.notify(status.text, type="warning")
            return
        chat.add_user(text, data_text, rows, st["built"])
        cst["sends"] += 1
        number = cst["sends"]
        chat_in.value = ""
        cst["busy"], cst["t0"], cst["who"], cst["testing"] = True, time.monotonic(), slot.short(), False
        render_chat()
        try:
            await asyncio.to_thread(ai_chat.save_sent_copy, Path(app._log_dir()) / "ai_prompts", chat.system_text,
                                    chat.messages[-1].sent_text, number, model, first)
        except OSError as exc:
            log.warning("AI CHAT could not save a copy of the message: %s", exc)
        try:
            resp = await asyncio.to_thread(prov.send, cfg, slot, chat.system_text, chat.turns())
        except Exception as exc:                  # ai_client.chat should never raise; keep the page alive anyway
            log.warning("AI CHAT send failed unexpectedly: %s: %s", type(exc).__name__, ai_client.safe_detail(str(exc)))
            resp = ai_client.AIResponse(error_message="Something went wrong sending the message. Try again.", status="error")
        if resp.success:
            chat.add_reply(resp)
            rate_lbl.set_text(prov.rate_text(resp.rate_info) if resp.provider == prov.GROQ else "")
        else:
            back = chat.fail_last(resp.error_message or "The AI did not answer. Try again.")
            chat_in.value = back
        cst["busy"] = False
        render_chat()

    def chat_clear() -> None:
        if cst["busy"]:
            return
        n = len(chat.messages)
        chat.clear()
        transcript_link.set_visibility(False)
        log.info("AI CHAT cleared: %d messages", n)
        render_chat()

    async def chat_save() -> None:
        if not chat.messages:
            ui.notify("There is nothing to save yet.", type="warning")
            return
        from version import __version__
        text = chat.transcript_text(chat_model(), __version__)
        try:
            name = await asyncio.to_thread(ai_chat.save_transcript, Path(app._log_dir()) / "ai_transcripts", text)
        except OSError as exc:
            log.warning("AI CHAT transcript could not be saved: %s", exc)
            ui.notify(f"Could not save the transcript: {exc}", type="negative")
            return
        log.info("AI CHAT transcript saved: ai_transcripts/%s messages=%d chars=%d", name, len(chat.messages), len(text))
        transcript_link.set_content(f"[Download again: {name}](/ai/transcript/{name})")
        transcript_link.set_visibility(True)
        ui.download(f"/ai/transcript/{name}")
        ui.notify("Transcript saved to the ai_transcripts folder in your log folder.", type="positive")

    async def chat_test() -> None:
        if cst["busy"]:
            return
        if not chat_ready():
            ui.notify("Add a key and choose a model in Setup > AI Assistant first.", type="warning")
            return
        if not is_local:
            ui.notify("The chat test can only be used from the PC running TotalTrainTool.", type="warning")
            return
        cst["busy"], cst["t0"], cst["testing"] = True, time.monotonic(), True
        update_meter()
        test_lbl.set_text("Testing.  0 s")
        slot = chosen()
        lines, ok_all = [], True
        try:
            targets = [slot]
            bk = prov.backup(cfg)
            if bk and bk != slot and prov.ready(cfg, bk):
                targets.append(bk)
            for i, t in enumerate(targets):
                resp = await asyncio.to_thread(prov.test_chat, t, prov.key_for(cfg, t.provider))
                ok_all = ok_all and resp.success
                who = ("Chosen model" if i == 0 else "Backup model") + f" {t.label()}"
                lines.append(f"{who}: " + ("works." if resp.success else (resp.error_message or "the test failed.")))
        finally:
            cst["busy"], cst["testing"] = False, False
        test_lbl.set_text("\n".join(lines))
        test_lbl.classes(remove="text-green-400 text-red-300 text-amber-400",
                         add="text-green-400" if ok_all else "text-red-300")
        update_meter()

    def make_prompt() -> str:
        d = st["digest"]
        if d is None or not d.has_data():
            return ""
        return ad.build_prompt(d, st["events"], question.value or "", app.roster,
                               include_roster=bool(roster_sw.value), max_rows=int(cfg.ai_max_rows or 150),
                               alerts=st["alerts"])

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
        panel.update_labels()
        d = st["digest"]
        if d is None or not d.has_data():
            loaded_lbl.set_text("No data loaded yet. Pick log files or the live buffer and press Analyze, or press "
                                "'Use the Analysis page data' if you analyzed there.")
        else:
            loaded_lbl.set_text(f"Loaded: {d.packet_count:,} events and {d.alert_total} alerts from {st['source']}"
                                + (f" (taken from {st['origin']})." if st["origin"] else "."))
        render_prompt()
        update_notes()

    # ------------------------------------------------------------------ layout
    with ui.column().classes("w-full gap-3"):
        ui.label("AI Assist").classes("text-base font-semibold")
        ui.label("Two ways to get an AI's view of your data, both optional. (1) COPY AND PASTE: this page builds a "
                 "prompt and you paste it into gemini.google.com yourself; TotalTrainTool sends nothing. (2) API CHAT: "
                 "with your own free Google AI Studio or Groq key (Setup > AI Assistant), the Send button below sends "
                 "your question, and on the first message the data, to the provider you pick. The Analysis page is "
                 "local only and never sends anything.").classes("text-xs text-slate-400")

        with ui.row().classes("w-full gap-3 items-stretch flex-wrap"):
            panel.build_card("1. Data for the AI (local until you copy or send it)")
            roster_sw = panel.roster_sw
            with ui.card().classes("flex-[2] min-w-[300px] bg-slate-900 gap-2"):
                ui.label("What is loaded").classes("text-sm font-semibold")
                loaded_lbl = ui.label("").classes("text-sm")
                ui.label("This page starts from the data you last analyzed on the Analysis page. To use different data, "
                         "choose it on the left and press Analyze here; the Analysis page is not changed.") \
                    .classes("text-xs text-slate-400")
                ui.button("Use the Analysis page data", icon="sync", on_click=lambda: panel.adopt(announce=True)) \
                    .props("dense outline")

        # ---- question + prompt
        with ui.card().classes("w-full bg-slate-900 gap-2"):
            ui.label("2. Prompt to copy and paste into Gemini (you paste it yourself)").classes("text-sm font-semibold")
            with ui.row().classes("gap-2 flex-wrap"):
                for label, text in ad.QUICK_PROMPTS.items():
                    ui.button(label, on_click=lambda t=text: (question.set_value(t), render_prompt())) \
                        .props("dense outline no-caps size=sm")
            question = ui.input("Your question (mention a loco address, slot or turnout number to focus on it)") \
                .props("outlined dense clearable").classes("w-full")
            question.on("blur", render_prompt)
            # Enter sends on a keyboard; in touch mode it is ignored (an accidental tap on the on-screen keyboard).
            question.on("keydown.enter", render_prompt,
                        js_handler="(e) => { if (!window.ttTouch) emit(e); }")
            with ui.row().classes("items-center gap-3"):
                rows_in = ui.number("Event rows in prompt", value=int(cfg.ai_max_rows or 150), min=20, max=400,
                                    format="%.0f", on_change=persist_rows).props("dense outlined").classes("w-44")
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
                    ui.label("The copy-and-paste card needs no key and no sign-in. The API chat card below uses your own "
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

        # ---- in-app chat
        with ui.card().classes("w-full bg-slate-900 gap-2"):
            ui.label("3. Ask an AI through the API (this app sends your question and data to Google or Groq)").classes("text-sm font-semibold")
            keyed = prov.providers_with_key(cfg)
            start = prov.primary(cfg) if prov.ready(cfg, prov.primary(cfg)) else None
            with ui.row().classes("items-center gap-3 flex-wrap w-full"):
                prov_sel = ui.select({p: prov.NAMES[p] for p in keyed}, label="Provider",
                                     value=(start.provider if start else (keyed[0] if keyed else None))) \
                    .props("outlined dense").classes("w-44")
                model_sel = ui.select({}, label="Model", value=None).props("outlined dense").classes("flex-1 min-w-[240px]")
                ui.button("Refresh models", icon="refresh", on_click=refresh_models).props("dense outline")
            fill_models(prov_sel.value or "", start.model if start else "")
            prov_sel.on_value_change(on_provider)
            prov_sel.on_value_change(on_choice)
            model_sel.on_value_change(on_choice)
            with ui.row().classes("items-center gap-3 flex-wrap"):
                model_lbl = ui.label("").classes("text-xs text-slate-400")
                data_sw = ui.switch("Include my analysis in the first message", value=True,
                                    on_change=lambda _: update_notes())
            chat_note = ui.label("").classes("text-xs text-amber-400")
            stale_lbl = ui.label("").classes("text-xs text-amber-400")
            chat_scroll = ui.scroll_area().classes("w-full border border-slate-700 rounded").style("height:400px")
            with chat_scroll:
                chat_area = ui.column().classes("w-full gap-2 p-2")
            attach_lbl = ui.label("").classes("text-xs text-sky-300")
            with ui.row().classes("gap-2 flex-wrap"):
                for qlabel, qtext in ad.QUICK_PROMPTS.items():
                    ui.button(qlabel, on_click=lambda t=qtext: chat_in.set_value(t)) \
                        .props("dense outline no-caps size=sm")
            chat_in = ui.textarea("Your message to the AI (leave empty to use the question from the copy-and-paste card)").props("outlined dense autogrow clearable "
                                                                    "input-style='max-height:160px'").classes("w-full")
            chat_in.on_value_change(update_meter)
            meter_lbl = ui.label("").classes("text-xs text-slate-500")
            with ui.row().classes("gap-2 items-center flex-wrap"):
                send_btn = ui.button("Send", icon="send", on_click=chat_send).props("color=primary")
                ui.button("Clear", icon="delete_sweep", on_click=chat_clear).props("dense outline")
                ui.button("Save transcript", icon="save", on_click=chat_save).props("dense outline")
                ui.button("Test chat", icon="check_circle", on_click=chat_test).props("dense outline")
                usage_link = ui.link(prov.usage_label(prov_sel.value or prov.GEMINI),
                                     prov.usage_url(prov_sel.value or prov.GEMINI), new_tab=True) \
                    .classes("text-sm px-3 py-1 rounded bg-slate-700 no-underline text-white")
            test_lbl = ui.label("").classes("text-xs whitespace-pre-wrap")
            rate_lbl = ui.label("").classes("text-xs text-slate-400")
            transcript_link = ui.markdown("").classes("text-xs")
            transcript_link.set_visibility(False)
            ui.label("Each send resends the whole conversation, so long chats use more of your quota. The conversation "
                     "is kept in memory only: it is gone when you leave this page or press Clear, unless you save a "
                     "transcript. A copy of every message sent is kept in the ai_prompts folder. If the chosen model is "
                     "busy or over its free limit, the backup model chosen in Setup is tried once and the answer says "
                     "which model replied. Google's usage page shows how much of your free limit is used (the app "
                     "cannot read that figure); Groq reports what is left after each reply, shown here.") \
                .classes("text-xs text-slate-500")


    render()
    render_chat()
    cst["opts"] = {p: prov.NAMES[p] for p in prov.providers_with_key(cfg)}
    ui.timer(0.5, ensure_limit, once=True)
    ui.timer(1.0, load_all_models, once=True)
    ui.timer(1.0, tick)

    def refresh() -> None:
        panel.rescan()
        panel.refresh_roster_label()
        panel.maybe_adopt()
        sync_providers()
        if not cst["busy"]:
            update_notes()
        pre = getattr(shell, "ai_question", "")
        if pre:                                   # set by the Messages page's "Send to AI Assist" shortcut
            shell.ai_question = ""
            question.set_value(pre)
            render_prompt()

    return refresh
