"""Check for Updates dialog: scans GitHub Releases, downloads selected .exe, and restarts keeping settings."""
import asyncio
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

from nicegui import app, ui

from config import APP_DIR, save_config
from updater import (
    download_release_asset,
    extract_release_zip,
    fetch_github_releases,
    is_frozen_exe,
    launch_self_update_and_restart,
)
from version import __version__

log = logging.getLogger("totaltraintool")


def _flush_logs() -> None:
    for h in log.handlers:
        try:
            h.flush()
        except Exception:
            pass


def build(app_state):
    releases_by_tag: Dict[str, Dict[str, Any]] = {}

    with ui.dialog() as dialog, ui.card().classes("w-[600px] max-w-full"):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("Check for Updates (GitHub Releases)").classes("text-lg font-bold")
            ui.badge(f"Current: v{__version__}", color="blue").classes("text-xs")

        mode_txt = "Standalone .exe (supports automatic restart & replace)" if is_frozen_exe() else (
            "Running from Python source (downloads .exe to dist/)"
        )
        ui.label(
            f"Mode: {mode_txt}. Your current sniffer_config.json and settings are preserved."
        ).classes("text-xs text-slate-400 mb-1")

        status_lbl = ui.label("Ready to scan GitHub.").classes("text-xs text-amber-300")
        release_select = ui.select({}, label="Available GitHub Releases").classes("w-full")
        notes_area = ui.textarea("Release Notes").props("readonly rows=5").classes("w-full font-mono text-xs")

        with ui.row().classes("w-full justify-between items-center mt-2"):
            scan_btn = ui.button("Scan GitHub", icon="refresh").props("flat no-caps")
            with ui.row().classes("gap-2"):
                close_btn = ui.button("Close", on_click=dialog.close).props("flat")
                update_btn = ui.button("Download & Update", icon="system_update", color="primary")

        def _update_notes() -> None:
            tag = release_select.value
            rel = releases_by_tag.get(tag or "")
            if not rel:
                notes_area.value = ""
                update_btn.disable()
                return
            size_mb = rel["asset_size"] / (1024 * 1024) if rel["asset_size"] else 0.0
            header = f"{rel['name']} ({rel['published_at'] or 'n/a'})"
            if rel["asset_url"]:
                header += f" — {rel['asset_name']} ({size_mb:.1f} MB)"
                update_btn.enable()
            else:
                header += " — No .exe asset attached to this release"
                update_btn.disable()
            notes_area.value = f"{header}\n\n{rel['body'] or '(No release notes)'}"

        release_select.on_value_change(lambda _: _update_notes())

        async def do_scan() -> None:
            scan_btn.disable()
            update_btn.disable()
            status_lbl.set_text("Scanning GitHub Releases...")
            try:
                rels: List[Dict[str, Any]] = await asyncio.to_thread(fetch_github_releases)
                releases_by_tag.clear()
                options: Dict[str, str] = {}
                newest_tag = None
                for r in rels:
                    tag = r["tag_name"]
                    releases_by_tag[tag] = r
                    badge = "[NEW] " if r["is_newer"] else "[Current] " if r["is_current"] else ""
                    options[tag] = f"{badge}{tag} — {r['published_at'] or 'n/a'}"
                    if r["is_newer"] and newest_tag is None:
                        newest_tag = tag

                release_select.options = options
                if options:
                    first = newest_tag or next(iter(options))
                    release_select.value = first
                    release_select.update()
                    _update_notes()
                    if newest_tag:
                        status_lbl.set_text(f"Update available: {newest_tag} (current is v{__version__}).")
                    else:
                        status_lbl.set_text(f"You are on the latest release (v{__version__}). You can still re-install or switch versions.")
                else:
                    release_select.value = None
                    release_select.update()
                    _update_notes()
                    status_lbl.set_text("No published releases found on GitHub.")
            except Exception as exc:
                status_lbl.set_text(f"GitHub scan failed: {exc}")
                ui.notify(f"Update scan failed: {exc}", type="warning")
            finally:
                scan_btn.enable()

        async def do_update() -> None:
            tag = release_select.value
            rel = releases_by_tag.get(tag or "")
            if not rel or not rel.get("asset_url"):
                ui.notify("Select a release with a TotalTrainTool.exe asset.", type="warning")
                return

            scan_btn.disable()
            update_btn.disable()
            close_btn.disable()
            status_lbl.set_text(f"Downloading {rel['tag_name']} ({rel['asset_name']})...")

            try:
                save_config(app_state.cfg)
                try:
                    app_state.stream_logger.flush()
                except Exception:
                    pass

                kind = rel.get("asset_kind") or ("zip" if rel["asset_name"].lower().endswith(".zip") else "exe")
                if is_frozen_exe():
                    cur_exe = Path(sys.executable).resolve()
                    dest = (
                        cur_exe.with_name("TotalTrainTool_update.zip")
                        if kind == "zip"
                        else cur_exe.with_name(cur_exe.name + ".new")
                    )
                else:
                    ext = ".zip" if kind == "zip" else ".exe"
                    dest = APP_DIR / "dist" / f"TotalTrainTool_{rel['tag_name']}{ext}"

                log.info(
                    "UPDATE download start: current=v%s target=%s kind=%s frozen=%s sys_exe=%s dest=%s",
                    __version__, rel["tag_name"], kind, is_frozen_exe(), sys.executable, dest,
                )
                await asyncio.to_thread(download_release_asset, rel["asset_url"], dest, kind)
                log.info(
                    "UPDATE download complete: dest=%s size=%s bytes",
                    dest, dest.stat().st_size if dest.exists() else 0,
                )

                if is_frozen_exe():
                    app_state.stop_capture()
                    if kind == "zip":
                        staging_root = cur_exe.parent / "_update_staging"
                        status_lbl.set_text(f"Extracting {rel['asset_name']}...")
                        src_dir = await asyncio.to_thread(extract_release_zip, dest, staging_root)
                        ok, msg = launch_self_update_and_restart(
                            src_dir,
                            log_dir=app_state._log_dir(),
                            is_dir_update=True,
                            zip_path=dest,
                            staging_root=staging_root,
                        )
                    else:
                        ok, msg = launch_self_update_and_restart(dest, log_dir=app_state._log_dir())
                    log.info("UPDATE self-restart result: ok=%s msg=%s", ok, msg)
                    _flush_logs()
                    if ok:
                        status_lbl.set_text(f"{msg} Restarting now...")
                        ui.notify(f"Updating to {rel['tag_name']} and restarting...", type="positive")

                        def _exit_soon() -> None:
                            log.info("UPDATE exiting process pid=%s for replacement", os.getpid())
                            _flush_logs()
                            try:
                                app.shutdown()
                            except Exception:
                                pass
                            os._exit(0)

                        ui.timer(0.8, _exit_soon, once=True)
                        return
                    status_lbl.set_text(msg)
                else:
                    _flush_logs()
                    status_lbl.set_text(f"Downloaded {rel['tag_name']} to {dest}")
                    ui.notify(f"Downloaded {rel['tag_name']} to {dest}", type="positive")
            except Exception as exc:
                log.exception("UPDATE failed")
                _flush_logs()
                status_lbl.set_text(f"Download/update failed: {exc}")
                ui.notify(f"Update failed: {exc}", type="negative")
            finally:
                scan_btn.enable()
                update_btn.enable()
                close_btn.enable()

        scan_btn.on_click(do_scan)
        update_btn.on_click(do_update)

        def open_dialog() -> None:
            dialog.open()
            asyncio.create_task(do_scan())

    return SimpleNamespace(open=open_dialog)
