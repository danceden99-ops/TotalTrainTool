"""Scan GitHub Releases for TotalTrainTool, download selected .exe, and restart in-place keeping settings."""
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from version import __version__

log = logging.getLogger("totaltraintool")

GITHUB_RELEASES_URL = "https://api.github.com/repos/danceden99-ops/TotalTrainTool/releases?per_page=20"
ZIP_ASSET_NAME = "TotalTrainTool.zip"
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
        chosen_asset = None
        asset_kind = ""
        for target_name, kind in ((ZIP_ASSET_NAME, "zip"), (EXE_ASSET_NAME, "exe")):
            for a in assets:
                if isinstance(a, dict) and str(a.get("name") or "").lower() == target_name.lower():
                    chosen_asset = a
                    asset_kind = kind
                    break
            if chosen_asset:
                break
        if not chosen_asset:
            for a in assets:
                if not isinstance(a, dict):
                    continue
                name = str(a.get("name") or "").lower()
                if name.endswith(".zip"):
                    chosen_asset, asset_kind = a, "zip"
                    break
                if name.endswith(".exe"):
                    chosen_asset, asset_kind = a, "exe"
                    break

        tag_tuple = parse_version(tag)
        published = str(item.get("published_at") or "")[:10]
        releases.append({
            "tag_name": tag,
            "name": str(item.get("name") or tag),
            "published_at": published,
            "body": str(item.get("body") or "").strip(),
            "prerelease": bool(item.get("prerelease")),
            "asset_name": str(chosen_asset.get("name") or "") if chosen_asset else "",
            "asset_url": str(chosen_asset.get("browser_download_url") or "") if chosen_asset else "",
            "asset_size": int(chosen_asset.get("size") or 0) if chosen_asset else 0,
            "asset_kind": asset_kind,
            "is_current": tag_tuple == cur_tuple,
            "is_newer": tag_tuple > cur_tuple,
        })
    return releases


def download_release_asset(
    asset_url: str,
    dest_path: Path,
    expected_kind: str = "zip",
    on_progress: Optional[Callable[[int, int], None]] = None,
    timeout: float = 120.0,
) -> Path:
    """Download a release .zip or .exe to dest_path atomically and validate its header."""
    if not asset_url:
        raise ValueError("No downloadable release asset URL.")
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

        if expected_kind == "zip":
            if not zipfile.is_zipfile(part_path):
                raise ValueError("Downloaded file is not a valid ZIP archive.")
        else:
            with part_path.open("rb") as fh:
                magic = fh.read(2)
            if magic != b"MZ":
                raise ValueError("Downloaded file is not a valid Windows executable.")

        part_path.replace(dest_path)
        return dest_path
    except Exception:
        part_path.unlink(missing_ok=True)
        raise


def download_release_exe(
    asset_url: str,
    dest_path: Path,
    on_progress: Optional[Callable[[int, int], None]] = None,
    timeout: float = 120.0,
) -> Path:
    """Backward-compatible wrapper for downloading a single .exe release asset."""
    return download_release_asset(asset_url, dest_path, expected_kind="exe", on_progress=on_progress, timeout=timeout)


def extract_release_zip(zip_path: Path, staging_dir: Path) -> Path:
    """Safely extract a TotalTrainTool.zip bundle into staging_dir and return the folder containing TotalTrainTool.exe."""
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = staging_dir.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            rel = Path(member.filename)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Unsafe path in release zip: {member.filename}")
            target = (staging_dir / rel).resolve()
            if target != root_resolved and root_resolved not in target.parents:
                raise ValueError(f"Unsafe extraction target: {member.filename}")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)

    if (staging_dir / EXE_ASSET_NAME).is_file():
        return staging_dir
    for candidate in staging_dir.rglob(EXE_ASSET_NAME):
        if candidate.is_file():
            return candidate.parent
    raise ValueError(f"{EXE_ASSET_NAME} not found inside {zip_path.name}.")


def build_restart_batch_script(
    new_source: Path,
    current_exe: Path,
    pid: int,
    log_file: Optional[Path] = None,
    is_dir_update: bool = False,
    zip_path: Optional[Path] = None,
    staging_root: Optional[Path] = None,
) -> str:
    """Return a Windows batch script that waits for pid, replaces app files, logs progress, and relaunches."""
    app_dir = current_exe.parent
    upd_log = log_file or (app_dir / "logs" / "updater.log")
    lines = [
        "@echo off",
        "setlocal",
        f"set PID={int(pid)}",
        f'set "NEW_SRC={new_source}"',
        f'set "CUR_EXE={current_exe}"',
        f'set "APP_DIR={app_dir}"',
        f'set "LOG_FILE={upd_log}"',
        'if not exist "%LOG_FILE%\\.." mkdir "%LOG_FILE%\\.." >NUL 2>&1',
        'echo [%DATE% %TIME%] Updater started: PID=%PID% SRC="%NEW_SRC%" CUR="%CUR_EXE%" >> "%LOG_FILE%"',
        "set /a TRIES=0",
        ":waitloop",
        'tasklist /FI "PID eq %PID%" 2>NUL | find /I "%PID%" >NUL',
        "if not errorlevel 1 (",
        "    set /a TRIES+=1",
        "    if %TRIES% LSS 30 (",
        "        ping -n 2 127.0.0.1 >NUL",
        "        goto waitloop",
        "    )",
        ")",
        'echo [%DATE% %TIME%] Wait loop finished after %TRIES% tries >> "%LOG_FILE%"',
        'tasklist /FI "IMAGENAME eq TotalTrainTool.exe" >> "%LOG_FILE%" 2>&1',
        "set /a MTRIES=0",
        ":moveloop",
    ]
    if is_dir_update:
        lines.append('xcopy /E /Y /I /Q "%NEW_SRC%\\*" "%APP_DIR%\\" >> "%LOG_FILE%" 2>&1')
    else:
        lines.append('move /Y "%NEW_SRC%" "%CUR_EXE%" >> "%LOG_FILE%" 2>&1')
    lines += [
        "if errorlevel 1 (",
        "    set /a MTRIES+=1",
        '    echo [%DATE% %TIME%] replace attempt %MTRIES% failed >> "%LOG_FILE%"',
        "    if %MTRIES% LSS 30 (",
        "        ping -n 2 127.0.0.1 >NUL",
        "        goto moveloop",
        "    )",
        '    echo [%DATE% %TIME%] ERROR: Failed to replace "%CUR_EXE%" after %MTRIES% attempts >> "%LOG_FILE%"',
        '    tasklist /FI "IMAGENAME eq TotalTrainTool.exe" >> "%LOG_FILE%" 2>&1',
        "    exit /b 1",
        ")",
        'echo [%DATE% %TIME%] Replaced "%CUR_EXE%" on attempt %MTRIES%; cleaning staging... >> "%LOG_FILE%"',
    ]
    if staging_root:
        lines.append(f'rmdir /S /Q "{staging_root}" >NUL 2>&1')
    if zip_path:
        lines.append(f'del /Q "{zip_path}" >NUL 2>&1')
    lines += [
        'start "" /D "%APP_DIR%" "%CUR_EXE%"',
        'echo [%DATE% %TIME%] Relaunch issued (errorlevel=%ERRORLEVEL%) >> "%LOG_FILE%"',
        'del "%~f0" >NUL 2>&1',
    ]
    return "\r\n".join(lines) + "\r\n"


def launch_self_update_and_restart(
    new_source_path: Path,
    current_exe_path: Optional[Path] = None,
    pid: Optional[int] = None,
    log_dir: Optional[Path] = None,
    is_dir_update: bool = False,
    zip_path: Optional[Path] = None,
    staging_root: Optional[Path] = None,
) -> Tuple[bool, str]:
    """Spawn a detached Windows batch helper to swap app files and relaunch with existing settings."""
    if not is_frozen_exe() and current_exe_path is None:
        return False, f"Downloaded to {new_source_path} (not running as frozen .exe)."

    cur_exe = (current_exe_path or Path(sys.executable)).resolve()
    proc_pid = pid if pid is not None else os.getpid()
    ppid = os.getppid() if hasattr(os, "getppid") else 0
    upd_log = (log_dir / "updater.log") if log_dir else (cur_exe.parent / "logs" / "updater.log")
    try:
        upd_log.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        upd_log = cur_exe.parent / "logs" / "updater.log"
        upd_log.parent.mkdir(parents=True, exist_ok=True)
    script = build_restart_batch_script(
        new_source_path.resolve(),
        cur_exe,
        proc_pid,
        log_file=upd_log,
        is_dir_update=is_dir_update,
        zip_path=zip_path.resolve() if zip_path else None,
        staging_root=staging_root.resolve() if staging_root else None,
    )

    bat_path = Path(tempfile.gettempdir()) / f"ttt_update_{proc_pid}.bat"
    bat_path.write_text(script, encoding="utf-8")

    log.info(
        "UPDATE launch batch: pid=%s ppid=%s is_dir=%s cur_exe=%s new_src=%s bat=%s upd_log=%s",
        proc_pid, ppid, is_dir_update, cur_exe, new_source_path.resolve(), bat_path, upd_log,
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
