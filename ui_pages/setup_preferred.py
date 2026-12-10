"""The wizard's 'preferred setup' prompt: tells the user which of JMRI's Layer 2, Layer 3 and roster services are
working and which are not, then offers to quit the wizard (so JMRI can be set up first) or to carry on with the
alternate setup that reads the DCS52's USB port and the LNWI directly. Passive and read-only: it only reports what the
scan found and changes the wizard's own choices."""
from typing import Callable

from nicegui import ui

import jmri_info

STATE_ICON = {"ok": ("check_circle", "text-emerald-300"), "empty": ("warning", "text-amber-300")}


def build(on_rescan: Callable, on_quit: Callable, on_continue: Callable):
    """Create the prompt dialog. Returns an object with render(status, plan), open(), close() and is_open()."""
    with ui.dialog().props("persistent") as dialog, ui.card().classes("w-[640px] max-w-full"):
        ui.label("Is JMRI serving Layer 2, Layer 3 and the roster?").classes("text-lg font-bold")
        ui.label("The preferred setup is for JMRI to hold the DCS52's USB port and serve LocoNet (Layer 2), WiThrottle "
                 "(Layer 3) and the roster on its default ports, with TotalTrainTool only listening to those services. "
                 "This is what the scan of this PC found:").classes("text-xs text-slate-300")
        body = ui.column().classes("w-full gap-1 bg-slate-900 border border-slate-700 rounded p-2")
        plan_box = ui.column().classes("w-full gap-1 bg-slate-900 border border-slate-700 rounded p-2")
        with ui.row().classes("w-full justify-end gap-2 mt-2"):
            ui.button("Quit setup so I can set up JMRI", icon="logout", on_click=on_quit).props("flat no-caps")
            ui.button("Re-scan", icon="refresh", on_click=on_rescan).props("outline no-caps")
            continue_btn = ui.button("Continue with direct DCS52 USB / LNWI", icon="usb", color="primary",
                                     on_click=on_continue).props("no-caps")

    def render(status: jmri_info.PreferredSetup, plan: jmri_info.DirectAttachPlan) -> None:
        jmri_core = jmri_info.core_ok(status)
        continue_btn.set_text("Continue with JMRI's services" if jmri_core else "Continue with direct DCS52 USB / LNWI")
        continue_btn.props("icon=check" if jmri_core else "icon=usb")
        body.clear()
        with body:
            if not status.jmri_present:
                ui.label("JMRI was not found on this PC.").classes("text-xs text-amber-300")
            elif not status.jmri_running:
                ui.label("None of JMRI's services answered, so JMRI does not look like it is running. Start JMRI "
                         "(which should also start its services), then press Re-scan.").classes("text-xs text-amber-300")
            for s in status.services:
                icon, colour = STATE_ICON.get(s.state, ("cancel", "text-red-300"))
                with ui.row().classes("w-full items-start gap-2 no-wrap"):
                    ui.icon(icon).classes(f"{colour} text-base mt-0.5")
                    with ui.column().classes("gap-0"):
                        ui.label(s.label).classes(f"text-xs font-bold {colour}")
                        ui.label(s.detail).classes("text-xs text-slate-300")
        plan_box.clear()
        with plan_box:
            ui.label("If you continue with JMRI's services:" if jmri_core
                     else "If you continue without JMRI's services:").classes("text-xs font-bold text-slate-200")
            if jmri_core:
                ui.label("• Layer 2 and Layer 3 will be read from JMRI. Nothing about them changes.").classes("text-xs text-slate-300")
            if not status.failing:
                ui.label("• Nothing to change: everything is served by JMRI.").classes("text-xs text-slate-300")
            for note in plan.notes:
                ui.label("• " + note).classes("text-xs text-slate-300")
            ui.label("Nothing is written to JMRI either way. Quitting leaves TotalTrainTool's own settings unsaved, so "
                     "the wizard opens again the next time you start it, or from Setup > Run Setup Wizard.") \
                .classes("text-xs text-slate-400")

    return type("PreferredPrompt", (), {
        "render": staticmethod(render),
        "open": staticmethod(dialog.open),
        "close": staticmethod(dialog.close),
        "is_open": staticmethod(lambda: bool(dialog.value)),
    })
