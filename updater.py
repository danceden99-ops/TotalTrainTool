"""Scan GitHub Releases for TotalTrainTool, download selected .exe, and restart in-place keeping settings."""
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from version import __version__

log = logging.getLogger("totaltraintool")

GITHUB_RELEASES_URL = "https://api.github.com/repos/danceden99-ops/TotalTrainTool/releases?per_page=20"
EXE_ASSET_NAME = "TotalTrainTool.exe"


def parse_version(tag: str) -> Tuple[int, ...]:
    """Parse a tag like 'v3.1.1' or '3.1.1' into a comparable tuple of ints."""
    cleaned = (tag or "").strip().lstrip("vV")
    parts: List[int] = []
    for seg in cleaned.split("."):
        m = re.match(r"(\d+)", seg.strip())
        if m:
            parts.append(int(m.group(1)))
    return tuple(parts) if parts else (0,)


def is_newer_version(candidate_tag: str, current_version: str = __version__) -> bool:
    """Return True if candidate_tag is strictly newer than current_version."""
    return parse_version(candidate_tag) > parse_version(current_version)


def is_frozen_exe() -> bool:
    """Return True when running from a PyInstaller-bundled executable."""
    return bool(getattr(sys, "frozen", False))


def fetch_github_releases(
    url: str = GITHUB_RELEASES_URL,
    current_version: str = __version__,
    timeout: float = 10.0,
) -> List[Dict[str, Any]]:
    """Fetch published GitHub releases and locate the TotalTrainTool.exe asset for each."""
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"TotalTrainTool/{current_version}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = json.loads(resp.read().decode("utf-8", errors="replace"))

    if not isinstance(raw, list):
        return []

    cur_tuple = parse_version(current_version)
    releases: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict) or item.get("draft"):
            continue
        tag = str(item.get("tag_name") or "").strip()
        if not tag:
            continue
        assets = item.get("assets") or []
        exe_asset = None
        for a in assets:
            if not isinstance(a, dict):
                continue
            name = str(a.get("name") or "")
            if name.lower() == EXE_ASSET_NAME.lower():
                exe_asset = a
                break
            if name.lower().endswith(".exe") and exe_asset is None:
                exe_asset = a

        tag_tuple = parse_version(tag)
        published = str(item.get("published_at") or "")[:10]
        releases.append({
            "tag_name": tag,
            "name": str(item.get("name") or tag),
            "published_at": published,
            "body": str(item.get("body") or "").strip(),
            "prerelease": bool(item.get("prerelease")),
            "asset_name": str(exe_asset.get("name") or "") if exe_asset else "",
            "asset_url": str(exe_asset.get("browser_download_url") or "") if exe_asset else "",
            "asset_size": int(exe_asset.get("size") or 0) if exe_asset else 0,
            "is_current": tag_tuple == cur_tuple,
            "is_newer": tag_tuple > cur_tuple,
        })
    return releases


def download_release_exe(
    asset_url: str,
    dest_path: Path,
    on_progress: Optional[Callable[[int, int], None]] = None,
    timeout: float = 120.0,
) -> Path:
    """Download a release .exe to dest_path atomically and verify PE ('MZ') header."""
    if not asset_url:
        raise ValueError("No downloadable .exe asset URL for this release.")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_name(dest_path.name + ".part")

    req = urllib.request.Request(
        asset_url,
        headers={"User-Agent": f"TotalTrainTool/{__version__}"},
    )
    downloaded = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            with part_path.open("wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if on_progress:
                        on_progress(downloaded, total)

        with part_path.open("rb") as fh:
            magic = fh.read(2)
        if magic != b"MZ":
            raise ValueError("Downloaded file is not a valid Windows executable.")

        part_path.replace(dest_path)
        return dest_path
    except Exception:
        part_path.unlink(missing_ok=True)
        raise


def build_restart_batch_script(
    new_exe: Path,
    current_exe: Path,
    pid: int,
    log_file: Optional[Path] = None,
) -> str:
    """Return a Windows batch script that waits for pid, replaces current_exe, logs progress, and relaunches it."""
    app_dir = current_exe.parent
    upd_log = log_file or (app_dir / "logs" / "updater.log")
    return (
        "@echo off\r\n"
        "setlocal\r\n"
        f"set PID={int(pid)}\r\n"
        f'set NEW_EXE="{new_exe}"\r\n'
        f'set CUR_EXE="{current_exe}"\r\n'
        f'set APP_DIR="{app_dir}"\r\n'
        f'set LOG_FILE="{upd_log}"\r\n'
        f'if not exist "{upd_log.parent}" mkdir "{upd_log.parent}" >NUL 2>&1\r\n'
        'echo [%DATE% %TIME%] Updater started: PID=%PID% NEW=%NEW_EXE% CUR=%CUR_EXE% >> %LOG_FILE%\r\n'
        "set /a TRIES=0\r\n"
        ":waitloop\r\n"
        'tasklist /FI "PID eq %PID%" 2>NUL | find /I "%PID%" >NUL\r\n'
        "if not errorlevel 1 (\r\n"
        "    set /a TRIES+=1\r\n"
        "    if %TRIES% LSS 30 (\r\n"
        "        ping -n 2 127.0.0.1 >NUL\r\n"
        "        goto waitloop\r\n"
        "    )\r\n"
        ")\r\n"
        'echo [%DATE% %TIME%] Wait loop finished after %TRIES% tries >> %LOG_FILE%\r\n'
        'tasklist /FI "IMAGENAME eq TotalTrainTool.exe" >> %LOG_FILE% 2>&1\r\n'
        "set /a MTRIES=0\r\n"
        ":moveloop\r\n"
        "move /Y %NEW_EXE% %CUR_EXE% >> %LOG_FILE% 2>&1\r\n"
        "if errorlevel 1 (\r\n"
        "    set /a MTRIES+=1\r\n"
        '    echo [%DATE% %TIME%] move attempt %MTRIES% failed >> %LOG_FILE%\r\n'
        "    if %MTRIES% LSS 30 (\r\n"
        "        ping -n 2 127.0.0.1 >NUL\r\n"
        "        goto moveloop\r\n"
        "    )\r\n"
        '    echo [%DATE% %TIME%] ERROR: Failed to replace %CUR_EXE% after %MTRIES% attempts >> %LOG_FILE%\r\n'
        '    tasklist /FI "IMAGENAME eq TotalTrainTool.exe" >> %LOG_FILE% 2>&1\r\n'
        "    exit /b 1\r\n"
        ")\r\n"
        'echo [%DATE% %TIME%] Replaced %CUR_EXE% on attempt %MTRIES%; launching... >> %LOG_FILE%\r\n'
        'start "" /D %APP_DIR% %CUR_EXE%\r\n'
        'echo [%DATE% %TIME%] Relaunch issued (errorlevel=%ERRORLEVEL%) >> %LOG_FILE%\r\n'
        'del "%~f0" >NUL 2>&1\r\n'
    )


def launch_self_update_and_restart(
    new_exe_path: Path,
    current_exe_path: Optional[Path] = None,
    pid: Optional[int] = None,
    log_dir: Optional[Path] = None,
) -> Tuple[bool, str]:
    """Spawn a detached Windows batch helper to swap the .exe and relaunch with existing settings."""
    if not is_frozen_exe() and current_exe_path is None:
        return False, f"Downloaded to {new_exe_path} (not running as frozen .exe)."

    cur_exe = (current_exe_path or Path(sys.executable)).resolve()
    proc_pid = pid if pid is not None else os.getpid()
    ppid = os.getppid() if hasattr(os, "getppid") else 0
    upd_log = (log_dir / "updater.log") if log_dir else (cur_exe.parent / "logs" / "updater.log")
    script = build_restart_batch_script(new_exe_path.resolve(), cur_exe, proc_pid, log_file=upd_log)

    bat_path = Path(tempfile.gettempdir()) / f"ttt_update_{proc_pid}.bat"
    bat_path.write_text(script, encoding="utf-8")

    log.info(
        "UPDATE launch batch: pid=%s ppid=%s cur_exe=%s new_exe=%s bat=%s upd_log=%s",
        proc_pid, ppid, cur_exe, new_exe_path.resolve(), bat_path, upd_log,
    )

    flags = (
        getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    proc = subprocess.Popen(
        ["cmd.exe", "/c", str(bat_path)],
        cwd=str(bat_path.parent),
        creationflags=flags,
        close_fds=True,
    )
    log.info("UPDATE batch spawned: cmd_pid=%s", proc.pid)
    return True, f"Updater launched; restarting {cur_exe.name}..."
