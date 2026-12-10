"""Setup-wizard events for the program log (totaltraintool.log).

Every line starts with 'WIZARD' and the wizard session's id and elapsed time, so one run of the wizard reads as one
story: opened, scanned (with timings), steps visited, choices made and by whom, the JMRI prompt, finished or quit.

Privacy: fields are status words, numbers and yes/no only. Anything else (folder names, user names, addresses, Wi-Fi
names, file paths) is replaced by '<text>' before it is written. Error traces are written with the user's folders and
Windows user and PC names replaced.
"""
import itertools
import logging
import os
import re
import time
import traceback
from pathlib import Path
from typing import Any, Mapping, Optional

log = logging.getLogger("totaltraintool")

_WORD = re.compile(r"[A-Za-z0-9_.:+\-]{0,60}")
_SESSIONS = itertools.count(1)


def safe(value: Any) -> str:
    """One field value, reduced to a status word, number or yes/no."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return ("%.1f" % value).rstrip("0").rstrip(".") if isinstance(value, float) else str(value)
    if isinstance(value, (list, tuple, set)):
        items = [safe(v) for v in value]
        return ",".join(items) if items else "none"
    text = str(value)
    return text if _WORD.fullmatch(text) else "<text>"


def host_kind(host: str) -> str:
    """What sort of address a host is, without the address: loopback | lnwi_default | private_lan | other | empty."""
    h = (host or "").strip().lower()
    if not h:
        return "empty"
    if h in ("127.0.0.1", "localhost", "::1"):
        return "loopback"
    if h == "192.168.7.1":
        return "lnwi_default"
    if re.fullmatch(r"(10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)", h):
        return "private_lan"
    return "other"


def redact_text(text: str, home: Optional[Path] = None, env: Optional[Mapping[str, str]] = None) -> str:
    """Replace this PC's well-known folders, the Windows user name and the PC name, so a log can be shared."""
    e = os.environ if env is None else env
    home_s = str(home) if home is not None else os.path.expanduser("~")
    pairs = [(home_s, "%USERPROFILE%")]
    for var, label in (("LOCALAPPDATA", "%LOCALAPPDATA%"), ("APPDATA", "%APPDATA%"),
                       ("ProgramFiles(x86)", "%ProgramFiles(x86)%"), ("ProgramW6432", "%ProgramFiles%"),
                       ("ProgramFiles", "%ProgramFiles%"), ("JMRI_HOME", "%JMRI_HOME%"),
                       ("JMRI_PREFSDIR", "%JMRI_PREFSDIR%"), ("JMRI_USERHOME", "%JMRI_USERHOME%")):
        if e.get(var):
            pairs.append((e[var], label))
    out = text or ""
    for value, label in sorted(pairs, key=lambda p: len(p[0]), reverse=True):
        if len(value) < 4:
            continue
        for variant in {value, value.replace("\\", "/"), value.replace("/", "\\")}:
            out = re.sub(re.escape(variant), lambda _m, l=label: l, out, flags=re.I)
    for var, label in (("USERNAME", "<user>"), ("USER", "<user>"), ("COMPUTERNAME", "<pc>")):
        v = e.get(var) or ""
        if len(v) >= 3:
            out = re.sub(r"(?<![A-Za-z0-9])" + re.escape(v) + r"(?![A-Za-z0-9])", label, out, flags=re.I)
    return out


class WizardLog:
    """One instance per wizard; start() begins a new session each time the wizard is opened."""

    def __init__(self) -> None:
        self.sid = "w0"
        self.t0 = time.monotonic()

    def start(self) -> str:
        self.sid = "w%d" % next(_SESSIONS)
        self.t0 = time.monotonic()
        return self.sid

    def elapsed(self) -> float:
        return time.monotonic() - self.t0

    def event(self, event_name: str, /, **fields: Any) -> None:
        detail = " ".join("%s=%s" % (k, safe(v)) for k, v in fields.items())
        log.info("WIZARD[%s +%.1fs] %s%s", self.sid, self.elapsed(), event_name, (": " + detail) if detail else "")

    def exception(self, event_name: str, exc: BaseException, /) -> None:
        """An error the wizard recovered from: what failed and a trace (user folders and names replaced)."""
        trace = redact_text("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        log.error("WIZARD[%s +%.1fs] %s: %s\n%s", self.sid, self.elapsed(), event_name, type(exc).__name__, trace.rstrip())
