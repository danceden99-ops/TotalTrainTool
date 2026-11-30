"""Log / CSV housekeeping: list files in the log folder, measure the stored-CSV total against a user limit,
pick the oldest files to delete, and delete only the files the user approved. No UI code here."""
import logging
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

log = logging.getLogger("totaltraintool")

# Files that count toward the user's "max stored CSV size": continuous stream/alert logs and alert exports.
LIMIT_PATTERNS = ("dcc_alerts_*.csv", "dcc_alertlog_*.csv", "dcc_stream_*.csv")
# Everything the housekeeping page lists (and may delete). Anything else in the folder is never touched.
LISTED_PATTERNS = LIMIT_PATTERNS + ("dcc_session_*.csv", "dcc_session_*.json", "totaltraintool.log*")


def _kind(name: str) -> str:
    n = name.lower()
    if n.startswith("dcc_stream_"):
        return "Stream log (continuous)"
    if n.startswith("dcc_alertlog_"):
        return "Alert log (continuous)"
    if n.startswith("dcc_alerts_"):
        return "Alert export"
    if n.startswith("dcc_session_"):
        return "Stream export"
    return "Program log"


def _match(folder: Path, patterns: Iterable[str]) -> List[Path]:
    seen: Dict[str, Path] = {}
    for pat in patterns:
        for p in folder.glob(pat):
            if p.is_file():
                seen[p.name] = p
    return list(seen.values())


def list_files(folder: Path, protect: Iterable[Optional[Path]] = ()) -> List[Dict]:
    """Rows for the housekeeping table, oldest first."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    prot = {Path(p).resolve() for p in protect if p}
    rows = []
    for p in _match(folder, LISTED_PATTERNS):
        try:
            st = p.stat()
        except OSError:
            continue
        rows.append({
            "name": p.name, "kind": _kind(p.name), "size": st.st_size, "mtime": st.st_mtime,
            "counts": any(p.match(pat) for pat in LIMIT_PATTERNS),
            "in_use": p.resolve() in prot or p.name == "totaltraintool.log",
        })
    rows.sort(key=lambda r: (r["mtime"], r["name"]))
    return rows


def csv_usage(rows: Sequence[Dict]) -> int:
    return sum(r["size"] for r in rows if r["counts"])


def plan_trim(rows: Sequence[Dict], limit_bytes: int) -> List[Dict]:
    """Oldest counted files (never in-use ones) whose removal brings the CSV total to <= limit_bytes."""
    total = csv_usage(rows)
    chosen: List[Dict] = []
    for r in rows:                                   # rows are already oldest first
        if total <= limit_bytes:
            break
        if r["counts"] and not r["in_use"]:
            chosen.append(r)
            total -= r["size"]
    return chosen


def delete_files(folder: Path, names: Iterable[str], protect: Iterable[Optional[Path]] = ()) -> Dict[str, List]:
    """Delete the named files. Only plain file names that match a listed pattern inside `folder` are allowed."""
    folder = Path(folder).resolve()
    prot = {Path(p).resolve() for p in protect if p}
    allowed = {p.name: p for p in _match(folder, LISTED_PATTERNS)}
    done, failed = [], []
    for name in names:
        p = allowed.get(name)
        if p is None or Path(name).name != name:
            failed.append((name, "not a managed log file"))
        elif p.resolve() in prot or name == "totaltraintool.log":
            failed.append((name, "file is in use"))
        else:
            try:
                size = p.stat().st_size
                p.unlink()
                done.append((name, size))
            except OSError as exc:
                failed.append((name, str(exc)))
    if done:
        log.info("HOUSEKEEPING deleted %d file(s), %.1f MB: %s", len(done),
                 sum(s for _, s in done) / 1048576, ", ".join(n for n, _ in done))
    for n, why in failed:
        log.warning("HOUSEKEEPING could not delete %s: %s", n, why)
    return {"deleted": done, "failed": failed}


def fmt_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def fmt_time(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
