"""Continuous (append-as-you-go) CSV logging of events and alerts, alert export, and log-folder disk cap.

Files written to the log folder:
  dcc_session_<date>_<time>.csv|json   manual Stream exports (app.py)
  dcc_alerts_<date>_<time>.csv         manual alert export (Alerts page)
  dcc_stream_<YYYYMMDD>[_pN].csv       continuous event log, one file per day, rotated by size
  dcc_alertlog_<YYYYMMDD>[_pN].csv     continuous alert log (every alert and every repeat), same rules
"""
import csv
import io
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, List, Optional

EVENT_FIELDS = ["timestamp", "layer", "event_type", "address", "summary", "raw_hex", "is_alert"]
ALERT_FIELDS = ["stamp", "severity", "category", "message", "ref", "count", "new"]
EXPORT_ALERT_FIELDS = ["first_seen", "last_seen", "severity", "category", "message", "ref", "count",
                       "acknowledged", "key"]
LOG_PATTERNS = ("dcc_session_*", "dcc_alerts_*", "dcc_stream_*", "dcc_alertlog_*")


def enforce_disk_cap(out_dir: Path, max_bytes: int, protect: Iterable[Optional[Path]] = ()) -> None:
    """Delete the oldest log files until the folder is within max_bytes. Files in 'protect' are never deleted."""
    protected = {Path(p).resolve() for p in protect if p}
    files: List[Path] = []
    for pat in LOG_PATTERNS:
        files.extend(p for p in out_dir.glob(pat) if p.is_file())
    files.sort(key=lambda p: p.stat().st_mtime)
    total = sum(p.stat().st_size for p in files)
    for p in files:
        if total <= max_bytes:
            break
        if p.resolve() in protected:
            continue
        try:
            size = p.stat().st_size
            p.unlink()
            total -= size
        except OSError:
            continue


def write_alerts_csv(path: Path, alerts) -> int:
    """Write alerts (oldest first) to a CSV file. Returns the number of rows written."""
    rows = list(reversed(list(alerts)))
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=EXPORT_ALERT_FIELDS)
        w.writeheader()
        for a in rows:
            w.writerow({
                "first_seen": a.first_stamp or a.ts, "last_seen": a.last_stamp or a.ts,
                "severity": a.severity, "category": a.category, "message": a.message, "ref": a.ref,
                "count": a.count, "acknowledged": a.ack, "key": a.key,
            })
    return len(rows)


class _DailyCsv:
    """One CSV stream: a file per day, rotated (_p2, _p3 ...) when it reaches the part size."""

    def __init__(self, prefix: str, fields: List[str]) -> None:
        self.prefix, self.fields = prefix, fields
        self.path: Optional[Path] = None
        self._fh = None
        self._day = ""
        self._size = 0

    def _line(self, row: dict) -> str:
        buf = io.StringIO()
        csv.DictWriter(buf, fieldnames=self.fields, extrasaction="ignore").writerow(row)
        return buf.getvalue()

    def _open(self, folder: Path, day: str, part_bytes: int) -> None:
        self.close()
        folder.mkdir(parents=True, exist_ok=True)
        part = 1
        while True:
            name = f"{self.prefix}_{day}.csv" if part == 1 else f"{self.prefix}_{day}_p{part}.csv"
            path = folder / name
            if path.exists() and path.stat().st_size >= part_bytes:
                part += 1
                continue
            break
        existing = path.exists() and path.stat().st_size > 0
        self._fh = path.open("a", encoding="utf-8", newline="")
        self._size = path.stat().st_size if existing else 0
        self._day, self.path = day, path
        if not existing:
            header = self._line(dict(zip(self.fields, self.fields)))
            self._fh.write(header)
            self._size += len(header.encode("utf-8"))

    def write(self, row: dict, folder: Path, part_bytes: int, after_open: Callable[[], None]) -> None:
        day = datetime.now().strftime("%Y%m%d")
        if self._fh is None or day != self._day or self._size >= part_bytes:
            self._open(folder, day, part_bytes)
            after_open()
        line = self._line(row)
        self._fh.write(line)
        self._size += len(line.encode("utf-8"))

    def flush(self) -> None:
        if self._fh is not None:
            self._fh.flush()

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None


class StreamLogger:
    """Appends every logged event and alert to daily CSV files. Errors disable it and are reported once."""

    def __init__(self, folder_fn: Callable[[], Path], cap_fn: Callable[[], int],
                 on_error: Optional[Callable[[str], None]] = None, flush_s: float = 2.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.folder_fn, self.cap_fn, self.on_error = folder_fn, cap_fn, on_error
        self.flush_s, self.clock = flush_s, clock
        self.min_part_bytes = 1024 * 1024
        self.part_bytes: Optional[int] = None        # explicit override (tests); normally cap/4, at least 1 MB
        self.enabled = False
        self.auto_trim_fn: Callable[[], bool] = lambda: True   # False = never delete silently (user is asked)
        self.error = ""
        self._events = _DailyCsv("dcc_stream", EVENT_FIELDS)
        self._alerts = _DailyCsv("dcc_alertlog", ALERT_FIELDS)
        self._dirty = False
        self._last_flush = clock()

    @property
    def current_file(self) -> str:
        return str(self._events.path) if (self.enabled and self._events.path) else ""

    def open_files(self) -> List[Path]:
        return [p for p in (self._events.path, self._alerts.path) if p]

    def set_enabled(self, on: bool) -> None:
        if on == self.enabled:
            return
        self.enabled = on
        if on:
            self.error = ""
        else:
            self.close()

    def _part_bytes(self) -> int:
        if self.part_bytes:
            return self.part_bytes
        return max(self.min_part_bytes, int(self.cap_fn()) // 4)

    def _after_open(self) -> None:
        if not self.auto_trim_fn():
            return
        try:
            enforce_disk_cap(Path(self.folder_fn()), int(self.cap_fn()), protect=self.open_files())
        except OSError:
            pass

    def _fail(self, exc: Exception) -> None:
        self.error = f"{type(exc).__name__}: {exc}"
        self.enabled = False
        self.close()
        if self.on_error:
            self.on_error(self.error)

    def write_event(self, ev) -> None:
        if not self.enabled:
            return
        try:
            row = {k: getattr(ev, k) for k in EVENT_FIELDS}
            self._events.write(row, Path(self.folder_fn()), self._part_bytes(), self._after_open)
            self._dirty = True
        except OSError as exc:
            self._fail(exc)

    def write_alert(self, alert, is_new: bool) -> None:
        if not self.enabled:
            return
        try:
            row = {"stamp": alert.last_stamp or alert.ts, "severity": alert.severity, "category": alert.category,
                   "message": alert.message, "ref": alert.ref, "count": alert.count, "new": 1 if is_new else 0}
            self._alerts.write(row, Path(self.folder_fn()), self._part_bytes(), self._after_open)
            self._dirty = True
        except OSError as exc:
            self._fail(exc)

    def tick(self) -> None:
        if self._dirty and self.clock() - self._last_flush >= self.flush_s:
            self.flush()

    def flush(self) -> None:
        try:
            self._events.flush()
            self._alerts.flush()
        except OSError as exc:
            self._fail(exc)
        self._dirty = False
        self._last_flush = self.clock()

    def close(self) -> None:
        self._events.close()
        self._alerts.close()
