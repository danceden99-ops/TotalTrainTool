"""Shared AI Assistant settings block (optional Google AI Studio key, live key test, model list).

Used by both the Setup dialog and the first-run wizard so they behave the same. Everything here is optional:
leaving the key empty and pressing Save changes nothing. The key is typed on the PC itself only, is never sent
back to the browser, and is shown only in masked form."""
import asyncio
import logging
from types import SimpleNamespace

from nicegui import ui

import ai_client
from localclient import is_local_host

log = logging.getLogger("totaltraintool")


def is_local_client() -> bool:
    """True only for a browser on the PC running TotalTrainTool. Anything uncertain counts as not local.
    (Behind a reverse proxy every client looks local; TotalTrainTool is not normally run that way.)"""
    try:
        return is_local_host(ui.context.client.request.client.host)
    except Exception:
        return False


def tone(label, color: str) -> None:
    label.classes(remove="text-green-400 text-amber-400 text-red-400 text-slate-400", add=f"text-{color}-400")


def build(cfg, is_local: bool) -> SimpleNamespace:
    """Draw the AI settings controls in the current container. Returns validate() / apply() / finish()."""
    state = {"clear": False, "tested": ""}
    ui.label("Optional. A free Google AI Studio key is only needed for the in-app AI chat. The digest, log viewer, "
             "copy and download on the Analysis page work without one, so you can skip this. The key is stored only "
             "on this PC, is never shown in full, and is never included in Submit Logs.").classes("text-xs text-slate-400")
    key_status = ui.label("").classes("text-sm")
    key_status.set_text((f"Saved key: {ai_client.mask_key(cfg.gemini_api_key)}" if is_local else "A key is saved.")
                        if cfg.gemini_api_key else "No key saved.")
    key_in = model_sel = None
    if not is_local:
        ui.label("The key and model can only be viewed or changed from the PC that runs TotalTrainTool "
                 "(open http://localhost:8080 on that PC).").classes("text-xs text-amber-400")
    else:
        key_in = ui.input("Google AI Studio key (paste it here)", password=True, password_toggle_button=True) \
            .props("outlined dense clearable autocomplete=off").classes("w-full")
        key_fb = ui.label("").classes("text-xs")
        result_lbl = ui.label("").classes("text-xs")
        model_sel = ui.select(
            {cfg.gemini_model: f"{cfg.gemini_model}  (saved; not checked yet)"} if cfg.gemini_model else {},
            value=cfg.gemini_model or None, label="Gemini model (press Test key to load the list)",
        ).props("outlined dense").classes("w-full")

        def on_key_input(_=None) -> None:
            chk = ai_client.clean_key(key_in.value)
            key_fb.set_text(chk.feedback())
            tone(key_fb, "red" if chk.errors else ("amber" if (chk.warnings or chk.fixes) else "green"))
            state["clear"] = False

        key_in.on_value_change(on_key_input)

        async def test_now() -> None:
            typed = ai_client.clean_key(key_in.value)
            if typed.key and typed.errors:
                ui.notify("Fix the key first: " + " ".join(typed.errors), type="warning")
                return
            key = typed.key or ("" if state["clear"] else cfg.gemini_api_key)
            if not key:
                ui.notify("Paste a key first.", type="warning")
                return
            log.info("AI key test requested (%s key%s)", "typed" if typed.key else "saved",
                     "; paste fixes: " + " ".join(typed.fixes) if typed.fixes else "")
            result_lbl.set_text("Testing the key with Google...")
            tone(result_lbl, "slate")
            res = await asyncio.to_thread(ai_client.test_key, key)
            msg, retired = res.message, False
            if res.ok:
                state["tested"] = key
                current = model_sel.value
                model_sel.set_options({m["id"]: m["label"] for m in res.models})
                warn = ai_client.check_saved_model(current or "", res.models) if current else ""
                retired = bool(warn)
                model_sel.value = current if current and not warn else None
                if warn:
                    msg += " " + warn
                elif not current and res.models:
                    msg += " Choose a model below."
            result_lbl.set_text(msg)
            tone(result_lbl, ("amber" if retired else "green") if res.ok else "red")

        def clear_key() -> None:
            key_in.value = ""
            state["clear"] = True                 # set after the value change, which resets it
            key_status.set_text("The saved key will be removed when you save.")
            key_fb.set_text("")

        with ui.row().classes("gap-2"):
            ui.button("Test key", icon="vpn_key", on_click=test_now).props("dense outline")
            ui.button("Refresh models", icon="refresh", on_click=test_now).props("dense outline")
            ui.button("Clear saved key", icon="delete", on_click=clear_key).props("dense flat")
        ui.label("Testing sends only your key to Google (to ask which models it can use). No layout data is "
                 "sent.").classes("text-xs text-slate-500")

    def reset() -> None:
        """'Skip Step': forget anything typed in this step (a saved key is left alone)."""
        if is_local and key_in is not None:
            key_in.value = ""
            state["clear"] = False

    def validate() -> str:
        """Empty string if it is fine to save; otherwise the reason a typed key cannot be saved."""
        if not is_local:
            return ""
        typed = ai_client.clean_key(key_in.value)
        return " ".join(typed.errors) if (typed.key and typed.errors) else ""

    def apply() -> str:
        """Store the AI settings in cfg. Returns the newly typed key ('' if none was typed)."""
        if not is_local:
            return ""
        had_key = bool(cfg.gemini_api_key)
        new_key = ai_client.clean_key(key_in.value).key
        if new_key:
            cfg.gemini_api_key = new_key
        elif state["clear"]:
            cfg.gemini_api_key, cfg.gemini_model = "", ""
        if cfg.gemini_api_key and model_sel.value:
            cfg.gemini_model = str(model_sel.value)
        what = "new" if new_key else ("cleared" if state["clear"] and had_key else ("unchanged" if had_key else "none"))
        log.info("AI settings saved: key=%s, model=%s", what, cfg.gemini_model or "-")
        return new_key

    async def finish(new_key: str) -> None:
        """After saving: test a newly typed key that was not tested yet and report the result."""
        if new_key and state["tested"] != new_key:
            res = await asyncio.to_thread(ai_client.test_key, new_key)
            ui.notify("AI key: " + res.message, type="positive" if res.ok else "warning")

    return SimpleNamespace(validate=validate, apply=apply, finish=finish, reset=reset)
