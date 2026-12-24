"""Stop a second copy of TotalTrainTool from starting (two copies fight over port 8080 and the capture files).

Two checks: an operating-system lock on a small file (released automatically when the program ends, even after a
crash), and asking whoever holds the web port whether it is TotalTrainTool (catches a copy from another folder).
"""
import json
import os
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Optional

LOCK_PATH = Path(tempfile.gettempdir()) / "totaltraintool.lock"


def acquire(path: Path = LOCK_PATH):
    """Return an open, locked file (keep a reference to it for as long as the program runs), or None if another
    process holds the lock. If locking itself is impossible the program is allowed to start."""
    try:
        fh = open(path, "a+")
    except OSError:
        return True
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def web_copy_running(port: int = 8080, timeout: float = 1.5) -> bool:
    """True if something on this PC's web port answers like TotalTrainTool."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/status", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return isinstance(data, dict) and "version" in data and "l2" in data
    except Exception:
        return False


def claim(port: int = 8080, path: Path = LOCK_PATH, wait_s: float = 5.0) -> Optional[object]:
    """Claim the single running copy. Waits a few seconds so that a restart (after an update) is not refused while
    the old copy is still closing. Returns the handle to keep, or None if another copy is running."""
    end = time.monotonic() + wait_s
    while True:
        handle = acquire(path)
        if handle is not None:
            if not web_copy_running(port):
                return handle
            if handle is not True:
                handle.close()
        if time.monotonic() >= end:
            return None
        time.sleep(0.5)
