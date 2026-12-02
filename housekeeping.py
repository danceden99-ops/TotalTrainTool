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
# The Analysis page keeps copies of prompts and reports in two sub-folders of the log folder. They are listed
# (as "ai_prompts/<file>", "ai_reports/<file>" and "ai_transcripts/<file>") so they can be deleted here, but never
# count toward the CSV limit.
AI_PATTERNS = ("ai_prompts/ttt_ai_prompt_*.md", "ai_reports/ttt_analysis_report_*.docx",
               "ai_transcripts/ttt_ai_chat_*.md")
LISTED_PATTERNS = LIMIT_PATTERNS + ("dcc_session_*.csv", "dcc_session_*.json", "totaltraintool.log*") + AI_PATTERNS


def _kind(name: str) -> str:
    n = name.lower()
    if n.startswith("ai_prompts/"):
        return "Gemini prompt copy"
    if n.startswith("ai_reports/"):
        return "Analysis report"
    if n.startswith("ai_transcripts/"):
        return "Gemini chat transcript"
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
                seen[p.relative_to(folder).as_posix()] = p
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
        rel = p.relative_to(folder).as_posix()
        rows.append({
            "name": rel, "kind": _kind(rel), "size": st.st_size, "mtime": st.st_mtime,
            "counts": any(p.match(pat) for pat in LIMIT_PATTERNS),
            "in_use": p.resolve() in prot or p.name == "totaltraintool.log",
        })
    rows.sort(key=lambda r: (r["mtime"], r["name"]))
    return rows


def location_text(folder) -> str:
    """Full paths of the log folder and the two Analysis sub-folders, for the Housekeeping page, so a user can open
    them in File Explorer to copy or delete files by hand."""
    base = Path(folder).resolve()
    lines = [f"Log files and exports:  {base}"]
    for sub, what in (("ai_prompts", "Gemini prompt copies"), ("ai_reports", "Analysis reports"),
                      ("ai_transcripts", "Gemini chat transcripts")):
        p = base / sub
        lines.append(f"{what}:  {p}" + ("" if p.is_dir() else "   (not created yet)"))
    return "\n".join(lines)


def _launch(path: Path) -> None:
    import os
    import subprocess
    import sys
    if sys.platform.startswith("win"):
        os.startfile(str(path))                      # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def open_folder(path) -> str:
    """Open a folder in the PC's file manager (File Explorer on Windows), creating it first if it does not exist yet.
    Returns "" on success or a short error message. Only ever called with folders the app itself computed."""
    p = Path(path)
    try:
        p.mkdir(parents=True, exist_ok=True)
        _launch(p.resolve())
    except Exception as exc:
        log.warning("HOUSEKEEPING could not open folder %s: %s", p, exc)
        return str(exc)
    log.info("HOUSEKEEPING opened folder in the file manager: %s", p)
    return ""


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
    allowed = {k: p for k, p in ((q.relative_to(folder).as_posix(), q) for q in _match(folder, LISTED_PATTERNS))}
    done, failed = [], []
    for name in names:
        p = allowed.get(name)
        if p is None:                                # only names found by the managed patterns; no ".." paths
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
