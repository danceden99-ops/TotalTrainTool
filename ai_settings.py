"""Shared AI Assistant settings block: optional Google AI Studio and Groq keys, live key tests, model lists and the
primary and backup model choice.

Used by both the Setup dialog and the first-run wizard so they behave the same. Everything here is optional:
leaving the key empty and pressing Save changes nothing. The key is typed on the PC itself only, is never sent
back to the browser, and is shown only in masked form."""
import asyncio
import logging
from types import SimpleNamespace

from nicegui import ui

import ai_client
import ai_providers as prov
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


KEY_HELP = {
    prov.GEMINI: ("Google AI Studio key", "https://aistudio.google.com/apikey", "aistudio.google.com/apikey"),
    prov.GROQ: ("Groq key", "https://console.groq.com/keys", "console.groq.com/keys"),
}


def slot_text(slot) -> str:
    return slot.short() if slot else "-"


def build(cfg, is_local: bool, on_disable=None) -> SimpleNamespace:
    """Draw the AI settings controls in the current container. Returns validate() / apply() / finish() / reset()."""
    enabled0 = bool(getattr(cfg, "ai_enabled", True))
    if is_local:
        disable_sw = ui.switch("Disable AI functions", value=not enabled0)
        ui.label("Turn this on if you do not want any AI features. The AI Assist menu item stays in the list but is "
                 "greyed out, the program never contacts Google or Groq, and the rest of this step is skipped. You can "
                 "turn AI back on any time by running Setup again.").classes("text-xs text-slate-400")
    else:
        disable_sw = SimpleNamespace(value=not enabled0)
        ui.label("AI functions are " + ("turned off." if not enabled0 else "turned on.")
                 + " This can only be changed from the PC that runs TotalTrainTool.").classes("text-xs text-amber-400")
    with ui.column().classes("w-full gap-1") as body:
        ui.label("Optional. A free key from Google AI Studio and/or Groq is only needed for the in-app AI chat. The digest, "
                 "log viewer, copy and download on the Analysis page work without one, so you can skip this. Keys are "
                 "stored only on this PC, are never shown in full, and are never included in Submit Logs. Choose a primary "
                 "model and, if you like, a backup: when the primary is busy, over its free limit or retired, the chat "
                 "tries the backup once automatically. The backup may be on the other provider.").classes("text-xs text-slate-400")
        st = {p: {"clear": False, "tested": "", "models": {}} for p in prov.PROVIDERS}
        primary0, backup0 = prov.primary(cfg), prov.backup(cfg)
        for slot in (primary0, backup0):                           # saved choices show before any key test
            if slot:
                st[slot.provider]["models"][slot.model] = f"{slot.model}  (saved; not checked yet)"
        ctl, picks, refill_hooks = {}, {}, []
        if not is_local:
            ui.label("Keys and models can only be viewed or changed from the PC that runs TotalTrainTool "
                     "(open http://localhost:8080 on that PC).").classes("text-xs text-amber-400")
            for p in prov.PROVIDERS:
                ui.label(f"{prov.NAMES[p]}: " + ("a key is saved." if prov.key_for(cfg, p) else "no key saved.")) \
                    .classes("text-sm")
            ui.label("Primary: " + (primary0.label() if primary0 else "none") + ".   Backup: "
                     + (backup0.label() if backup0 else "none") + ".").classes("text-sm")
        else:
            def section(p: str) -> None:
                title, url, shown = KEY_HELP[p]
                c = ctl[p] = SimpleNamespace()
                ui.label(prov.NAMES[p]).classes("text-sm font-semibold mt-2")
                key = prov.key_for(cfg, p)
                c.status = ui.label(f"Saved key: {ai_client.mask_key(key)}" if key else "No key saved.").classes("text-sm")
                c.key_in = ui.input(f"{title} (paste it here)", password=True, password_toggle_button=True) \
                    .props("outlined dense clearable autocomplete=off").classes("w-full")
                c.fb = ui.label("").classes("text-xs")
                c.result = ui.label("").classes("text-xs")

                def on_key_input(_=None, p=p) -> None:
                    chk = ai_client.clean_key(ctl[p].key_in.value)
                    ctl[p].fb.set_text(chk.feedback())
                    tone(ctl[p].fb, "red" if chk.errors else ("amber" if (chk.warnings or chk.fixes) else "green"))
                    st[p]["clear"] = False

                c.key_in.on_value_change(on_key_input)

                async def test_now(p=p) -> None:
                    typed = ai_client.clean_key(ctl[p].key_in.value)
                    if typed.key and typed.errors:
                        ui.notify("Fix the key first: " + " ".join(typed.errors), type="warning")
                        return
                    k = typed.key or ("" if st[p]["clear"] else prov.key_for(cfg, p))
                    if not k:
                        ui.notify("Paste a key first.", type="warning")
                        return
                    log.info("AI key test requested (%s, %s key%s)", p, "typed" if typed.key else "saved",
                             "; paste fixes: " + " ".join(typed.fixes) if typed.fixes else "")
                    ctl[p].result.set_text(f"Testing the key with {prov.NAMES[p]}...")
                    tone(ctl[p].result, "slate")
                    res = await asyncio.to_thread(prov.test_key, p, k)
                    msg, retired = res.message, False
                    if res.ok:
                        st[p]["tested"] = k
                        st[p]["models"] = {m["id"]: m["label"] for m in res.models}
                        for hook in refill_hooks:
                            retired = hook(p) or retired
                        if retired:
                            msg += " A saved model is no longer offered; choose another below."
                        elif res.models and not (picks["primary"].model.value or picks["backup"].model.value):
                            msg += " Choose a primary model below."
                    ctl[p].result.set_text(msg)
                    tone(ctl[p].result, ("amber" if retired else "green") if res.ok else "red")

                def clear_key(p=p) -> None:
                    ctl[p].key_in.value = ""
                    st[p]["clear"] = True                  # set after the value change, which resets it
                    ctl[p].status.set_text("The saved key will be removed when you save.")
                    ctl[p].fb.set_text("")

                with ui.row().classes("gap-2 items-center flex-wrap"):
                    ui.button("Test key", icon="vpn_key", on_click=test_now).props("dense outline")
                    ui.button("Refresh models", icon="refresh", on_click=test_now).props("dense outline")
                    ui.button("Clear saved key", icon="delete", on_click=clear_key).props("dense flat")
                    ui.link(f"Get a key: {shown}", url, new_tab=True).classes("text-xs text-sky-400")

            def picker(which: str, title: str, slot, allow_none: bool) -> None:
                c = picks[which] = SimpleNamespace(saved=slot)
                ui.label(title).classes("text-sm font-semibold mt-2")
                names = {p: prov.NAMES[p] for p in prov.PROVIDERS}
                opts = ({"": "None (no backup)", **names} if allow_none else names)
                with ui.row().classes("w-full gap-2 items-start flex-wrap"):
                    c.prov = ui.select(opts, value=(slot.provider if slot else ("" if allow_none else prov.GEMINI)),
                                       label="Provider").props("outlined dense").classes("w-48")
                    c.model = ui.select({}, value=None, label="Model (press Test key to load the list)") \
                        .props("outlined dense").classes("flex-1 min-w-[260px]")

                def refill(changed: str = "", c=c) -> bool:
                    """Rebuild the model list for the chosen provider. True when the saved model is no longer offered."""
                    p = c.prov.value
                    if not p:
                        c.model.set_options({})
                        c.model.value = None
                        c.model.set_enabled(False)
                        return False
                    c.model.set_enabled(True)
                    options = dict(st[p]["models"])
                    keep = c.model.value if c.model.value in options else (
                        c.saved.model if c.saved and c.saved.provider == p and c.saved.model in options else None)
                    c.model.set_options(options)
                    c.model.value = keep
                    return bool(changed == p and st[p]["tested"] and c.saved and c.saved.provider == p
                                and c.saved.model not in options)

                c.refill = refill
                refill_hooks.append(refill)
                c.prov.on_value_change(lambda _, c=c: (setattr(c.model, "value", None), c.refill()))
                refill()

            ui.label("1. Keys").classes("text-xs uppercase tracking-wide text-slate-500 mt-2")
            for p in prov.PROVIDERS:
                section(p)
            ui.label("2. Models").classes("text-xs uppercase tracking-wide text-slate-500 mt-3")
            picker("primary", "Primary model (the chat uses it unless you pick another on the Analysis page)", primary0, False)
            picker("backup", "Backup model (tried once if the primary is busy, over its limit, retired or silent)", backup0, True)
            ui.label("Testing a key sends only that key to its provider (to ask which models it can use). No layout data is "
                     "sent. Model lists come from the provider at the time you test and are never built into the "
                     "program.").classes("text-xs text-slate-500")

    body.set_visibility(enabled0 or not is_local)

    def on_toggle(_=None) -> None:
        body.set_visibility(not disable_sw.value)
        log.info("AI functions %s in Setup (not saved until you finish)", "DISABLED" if disable_sw.value else "enabled")
        if disable_sw.value and on_disable:
            on_disable()

    if is_local:
        disable_sw.on_value_change(on_toggle)

    def reset() -> None:
        """'Skip Step': forget anything typed in this step (saved keys are left alone)."""
        if is_local:
            for p in prov.PROVIDERS:
                ctl[p].key_in.value = ""
                st[p]["clear"] = False

    def validate() -> str:
        """Empty string if it is fine to save; otherwise the reason a typed key cannot be saved."""
        if not is_local or disable_sw.value:
            return ""
        for p in prov.PROVIDERS:
            typed = ai_client.clean_key(ctl[p].key_in.value)
            if typed.key and typed.errors:
                return f"{prov.NAMES[p]}: " + " ".join(typed.errors)
        return ""

    def apply() -> dict:
        """Store the AI settings in cfg. Returns {provider: newly typed key} for keys that changed."""
        if not is_local:
            return {}
        cfg.ai_enabled = not bool(disable_sw.value)
        if not cfg.ai_enabled:                               # keep any saved keys and models, but use none of them
            log.info("AI settings saved: AI functions DISABLED (saved keys and models kept, unused)")
            return {}
        new_keys, what = {}, {}
        for p in prov.PROVIDERS:
            field = prov.KEY_FIELD[p]
            had = bool(getattr(cfg, field))
            new = ai_client.clean_key(ctl[p].key_in.value).key
            if new:
                setattr(cfg, field, new)
                new_keys[p] = new
            elif st[p]["clear"]:
                setattr(cfg, field, "")
            what[p] = "new" if new else ("cleared" if st[p]["clear"] and had else ("unchanged" if had else "none"))
        for which in ("primary", "backup"):
            c = picks[which]
            p, m = (c.prov.value or ""), str(c.model.value or "")
            if p and m and prov.key_for(cfg, p):
                setattr(cfg, f"ai_{which}_provider", p)
                setattr(cfg, f"ai_{which}_model", m)
            elif not p or not prov.key_for(cfg, p):          # no backup chosen, or its key was removed
                setattr(cfg, f"ai_{which}_provider", "")
                setattr(cfg, f"ai_{which}_model", "")
        cfg.gemini_model = ""                                # legacy field, now held in ai_primary_*
        log.info("AI settings saved: ai=enabled, gemini_key=%s, groq_key=%s, primary=%s, backup=%s", what[prov.GEMINI],
                 what[prov.GROQ], slot_text(prov.primary(cfg)), slot_text(prov.backup(cfg)))
        return new_keys

    async def finish(new_keys: dict) -> None:
        """After saving: test newly typed keys that were not tested yet and report the results."""
        for p, k in (new_keys or {}).items():
            if st[p]["tested"] != k:
                res = await asyncio.to_thread(prov.test_key, p, k)
                ui.notify(f"{prov.NAMES[p]} key: " + res.message, type="positive" if res.ok else "warning")

    def enabled_changed() -> bool:
        return is_local and (not bool(disable_sw.value)) != enabled0

    return SimpleNamespace(validate=validate, apply=apply, finish=finish, reset=reset, enabled_changed=enabled_changed)
