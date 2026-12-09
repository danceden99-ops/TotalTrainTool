"""Submit Logs to Developer dialog (zips recent logs + sanitized config under 4.5 MB and posts to staticforms.dev)."""
import asyncio
from datetime import datetime
from types import SimpleNamespace

from nicegui import ui

from config import APP_DIR, CONFIG_FILE
from log_submitter import (
    build_submission_zip,
    check_connectivity,
    find_recent_capture_and_log_files,
    init_program_logger,
    log_program_event,
    provider_zip_limit,
    submit_logs,
)


def build(app_state):
    with ui.dialog() as dialog, ui.card().classes("w-[540px] max-w-full"):
        ui.label("Submit Logs to Developer").classes("text-lg font-bold")
        summary_lbl = ui.label("").classes("text-xs text-slate-300")
        files_lbl = ui.label("").classes("text-xs text-slate-400 font-mono whitespace-pre-wrap")

        name_in = ui.input("Your Name (optional)").classes("w-full")
        email_in = ui.input("Your Email (optional, for reply)").classes("w-full")
        note_in = ui.textarea(
            "Description / Short Note",
            placeholder="Describe what happened (e.g., loco stopped responding, SLOTMAX error, LNWI disconnect)...",
        ).props("rows=4").classes("w-full")

        status_lbl = ui.label("").classes("text-xs text-amber-300")
        status_lbl.set_visibility(False)

        with ui.row().classes("w-full justify-end gap-2 mt-2"):
            cancel_btn = ui.button("Cancel", on_click=dialog.close).props("flat")
            send_btn = ui.button("Submit Logs", icon="send", color="primary")

        def _collect_files():
            log_dir = app_state._log_dir()
            init_program_logger(log_dir)
            found = list(find_recent_capture_and_log_files(log_dir))
            seen = {p.resolve() for p in found}
            for fallback_dir in (APP_DIR / "logs", APP_DIR):
                for p in find_recent_capture_and_log_files(fallback_dir):
                    if fallback_dir == APP_DIR and p.suffix.lower() != ".log":
                        continue
                    rp = p.resolve()
                    if rp not in seen:
                        seen.add(rp)
                        found.append(p)
            return found

        def open_dialog() -> None:
            try:
                app_state.stream_logger.flush()
            except Exception:
                pass
            files = _collect_files()
            if not files:
                ui.notify(
                    f"No capture or log files found in {app_state._log_dir()}. Capture or export logs before submitting.",
                    type="warning",
                )
                return
            total_kb = sum(p.stat().st_size for p in files) / 1024.0
            summary_lbl.set_text(
                f"Found {len(files)} capture/log file(s) ({total_kb:.1f} KB uncompressed). "
                "The program log (with its two older backups) and a sanitized sniffer_config.json (Wi-Fi passwords and API keys redacted) are always included, "
                "and the zip will be trimmed if needed to stay under 4.5 MB."
            )
            preview = [p.name for p in files[:6]]
            if len(files) > 6:
                preview.append(f"... and {len(files) - 6} more")
            files_lbl.set_text("Files: " + ", ".join(preview))
            status_lbl.set_visibility(False)
            send_btn.enable()
            cancel_btn.enable()
            dialog.open()

        async def do_submit() -> None:
            try:
                app_state.stream_logger.flush()
            except Exception:
                pass
            log_program_event(
                "USER SUBMIT LOGS",
                app_state.cfg,
                app_state.l2_status,
                app_state.l3_metrics,
                app_state.pkt_count,
                app_state.err_count,
                log_dir=app_state._log_dir(),
            )
            files = _collect_files()
            if not files:
                dialog.close()
                ui.notify(
                    f"No capture or log files found in {app_state._log_dir()}. Capture or export logs before submitting.",
                    type="warning",
                )
                return

            send_btn.disable()
            cancel_btn.disable()
            status_lbl.set_text("Checking Internet connectivity...")
            status_lbl.set_visibility(True)

            try:
                internet_ok, lnwi_ok = await asyncio.to_thread(
                    check_connectivity,
                    app_state.cfg.withrottle_host,
                    app_state.cfg.withrottle_port,
                )
                if not internet_ok:
                    if lnwi_ok:
                        msg = (
                            "No Internet connection detected while connected to the WiThrottle/LNWI network "
                            "(192.168.7.1). Please disconnect from the WiThrottle Wi-Fi, reconnect to your "
                            "regular Internet network, and submit your logs again."
                        )
                    else:
                        msg = (
                            "Cannot reach the log submission servers. Please check your Internet connection "
                            "and try submitting your logs again."
                        )
                    status_lbl.set_text(msg)
                    ui.notify(msg, type="warning", timeout=8000)
                    return

                status_lbl.set_text("Packaging and uploading logs...")
                zip_bytes, included, notes = await asyncio.to_thread(
                    build_submission_zip,
                    files,
                    CONFIG_FILE,
                    app_state.cfg,
                    provider_zip_limit(),
                )
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                zip_name = f"TotalTrainTool_logs_{stamp}.zip"
                ok, msg = await asyncio.to_thread(
                    submit_logs,
                    name_in.value or "",
                    email_in.value or "",
                    note_in.value or "",
                    zip_bytes,
                    zip_name,
                    included,
                    notes,
                )
                if ok:
                    dialog.close()
                    note_in.value = ""
                    ui.notify(f"{msg} ({len(zip_bytes) / 1024:.1f} KB sent)", type="positive")
                else:
                    status_lbl.set_text(f"Submission failed: {msg}")
                    ui.notify(f"Submission failed: {msg}", type="negative")
            except Exception as exc:
                status_lbl.set_text(f"Submission error: {exc}")
                ui.notify(f"Submission error: {exc}", type="negative")
            finally:
                send_btn.enable()
                cancel_btn.enable()

        send_btn.on_click(do_submit)

    return SimpleNamespace(open=open_dialog)
