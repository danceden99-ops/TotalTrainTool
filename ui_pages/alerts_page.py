"""Alerts page: full filterable history, acknowledgement, details and sound settings."""
from nicegui import ui

from .common import SEV_ICON, SEV_RANK, SEV_TEXT, Selection

SOUND_JS = {
    "info": [660],
    "warning": [660, 660],
    "critical": [880, 660, 880],
}


def beep_js(severity: str) -> str:
    freqs = SOUND_JS.get(severity, [660])
    return (
        "(function(){try{var C=window.__ttAudio||(window.__ttAudio=new (window.AudioContext||window.webkitAudioContext)());"
        "if(C.state==='suspended')C.resume();var f=%s;var t=C.currentTime;"
        "f.forEach(function(fr,i){var o=C.createOscillator(),g=C.createGain();o.type='sine';o.frequency.value=fr;"
        "g.gain.setValueAtTime(0.0001,t+i*0.18);g.gain.exponentialRampToValueAtTime(0.25,t+i*0.18+0.02);"
        "g.gain.exponentialRampToValueAtTime(0.0001,t+i*0.18+0.16);o.connect(g);g.connect(C.destination);"
        "o.start(t+i*0.18);o.stop(t+i*0.18+0.18);});}catch(e){}})();" % (freqs,)
    )


def build(app, shell):
    log = app.engine.log
    last_key = [None]

    with ui.column().classes("w-full gap-3"):
        with ui.row().classes("w-full items-center gap-3"):
            sev_sel = ui.select({"all": "All severities", "critical": "Critical", "warning": "Warning", "info": "Info"},
                                value="all", label="Severity").props("dense outlined").classes("w-44")
            cat_sel = ui.select(["all"], value="all", label="Category").props("dense outlined").classes("w-44")
            unacked = ui.checkbox("Unacknowledged only", value=False)
            ui.space()
            ui.button("Acknowledge all", icon="done_all", on_click=lambda: log.ack_all()).props("dense outline")
            ui.button("Export alerts", icon="download", on_click=lambda: app.export_alerts()).props("dense outline")
            ui.button("Clear history", icon="delete_sweep", on_click=lambda: log.clear()).props("dense flat")

        with ui.row().classes("w-full items-center gap-3"):
            sound_sw = ui.switch("Browser beep on new alerts", value=shell.sound_enabled,
                                 on_change=lambda e: setattr(shell, "sound_enabled", bool(e.value)))
            ui.select({"info": "Info and above", "warning": "Warning and above", "critical": "Critical only"},
                      value=app.cfg.alert_sound_min_severity, label="Beep threshold",
                      on_change=lambda e: setattr(app.cfg, "alert_sound_min_severity", e.value)) \
                .props("dense outlined").classes("w-48")
            ui.button("Test sound", icon="volume_up",
                      on_click=lambda: ui.run_javascript(beep_js("critical"))).props("dense flat")
            ui.label("Browsers only allow sound after you have clicked on the page once.").classes("text-xs text-slate-500")

        table = ui.table(
            columns=[
                {"name": "ts", "label": "Time", "field": "ts", "align": "left"},
                {"name": "severity", "label": "Severity", "field": "severity", "align": "left"},
                {"name": "category", "label": "Category", "field": "category", "align": "left"},
                {"name": "message", "label": "Message", "field": "message", "align": "left",
                 "style": "white-space: normal"},
                {"name": "count", "label": "x", "field": "count", "align": "left"},
                {"name": "state", "label": "State", "field": "state", "align": "left"},
            ],
            rows=[], row_key="id", pagination=20,
        ).props("dense flat").classes("w-full text-xs")

        detail = ui.card().classes("w-full bg-slate-900")
        with detail:
            ui.label("Selected alert").classes("text-xs text-slate-400")
            detail_msg = ui.label("").classes("text-sm")
            with ui.row().classes("gap-2"):
                ack_btn = ui.button("Acknowledge", icon="check", on_click=lambda: _ack()).props("dense outline")
                ui.button("Show in Stream", icon="list_alt",
                          on_click=lambda: shell.navigate("stream")).props("dense flat")
                loco_btn = ui.button("Show in Locos", icon="train",
                                     on_click=lambda: shell.navigate("locos")).props("dense flat")
                lay_btn = ui.button("Show in Layout", icon="grid_view",
                                    on_click=lambda: shell.navigate("layout")).props("dense flat")
        detail.set_visibility(False)

    def _ack() -> None:
        if shell.focus_alert_id:
            log.ack(shell.focus_alert_id)

    def on_row(e) -> None:
        try:
            row = e.args[1]
            alert = log.get(int(row["id"]))
        except (IndexError, KeyError, TypeError, ValueError):
            return
        if alert is None:
            return
        shell.focus_alert_id = alert.id
        if alert.ref:
            shell.select(Selection.from_ref(alert.ref))
        shell.version += 1

    table.on("rowClick", on_row)

    def refresh() -> None:
        key = (log.version, sev_sel.value, cat_sel.value, unacked.value, shell.focus_alert_id)
        if key == last_key[0]:
            return
        last_key[0] = key

        alerts = log.all()
        cats = ["all"] + sorted({a.category for a in alerts})
        if cat_sel.options != cats:
            cat_sel.set_options(cats, value=cat_sel.value if cat_sel.value in cats else "all")

        rows = []
        for a in alerts:
            if sev_sel.value != "all" and a.severity != sev_sel.value:
                continue
            if cat_sel.value != "all" and a.category != cat_sel.value:
                continue
            if unacked.value and a.ack:
                continue
            rows.append({
                "id": a.id, "ts": a.ts, "severity": a.severity.upper(), "category": a.category,
                "message": a.message, "count": a.count,
                "state": "ACTIVE" if a.active else ("acknowledged" if a.ack else "new"),
            })
        table.rows = rows
        table.update()

        focus = log.get(shell.focus_alert_id) if shell.focus_alert_id else None
        detail.set_visibility(focus is not None)
        if focus is not None:
            detail_msg.set_text(f"[{focus.severity.upper()}] {focus.ts}  {focus.message}"
                                + (f"  (seen {focus.count} times)" if focus.count > 1 else ""))
            ack_btn.set_visibility(not focus.ack)
            loco_btn.set_visibility(focus.ref.startswith("loco:"))
            lay_btn.set_visibility(focus.ref.startswith(("switch:", "sensor:", "zone:")))

    return refresh
