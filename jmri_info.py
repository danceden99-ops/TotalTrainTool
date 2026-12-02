"""Read-only look at a JMRI installation on this PC, so the setup wizard can advise the user.

Reads only: whether JMRI is installed, the active profile folder, the ports of the LocoNetOverTcp / WiThrottle / web
servers, which of those servers JMRI starts by itself, the kind of LocoNet connection JMRI uses, and how many
locomotives its roster holds. Never writes to JMRI's files and never contacts JMRI (the wizard's port probes do that).
Nothing here is ever logged except status words and counts: no folder names, user names or addresses.
"""
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

DEFAULT_PORTS = {"loconet_tcp": 1234, "withrottle": 12090, "web": 12080}
PROGRAM_MARKERS = ("DecoderPro.exe", "PanelPro.exe", "DecoderPro.bat", "PanelPro.bat", "jmri.jar")
# Start-up actions JMRI performs by itself, mapped to the server each one starts.
STARTUP_SERVERS = {
    "WiThrottleCreationAction": "withrottle",
    "LnTcpServerAction": "loconet_tcp",
    "WebServerAction": "web",
}
MAX_ROSTER_BYTES = 20 * 1024 * 1024


@dataclass
class JmriInfo:
    installed: bool = False
    profile_found: bool = False
    program_dir: str = ""              # for display in the wizard only; never logged
    profile_dir: str = ""              # likewise
    ports: Dict[str, int] = field(default_factory=lambda: dict(DEFAULT_PORTS))
    configured: Dict[str, bool] = field(default_factory=lambda: {k: False for k in DEFAULT_PORTS})
    connection_kind: str = "unknown"   # simulator | hardware | network | other | none | unknown
    connection_disabled: bool = False
    roster_count: Optional[int] = None  # None = could not be read

    @property
    def present(self) -> bool:
        return self.installed or self.profile_found

    @property
    def servers_configured(self) -> List[str]:
        return [k for k in DEFAULT_PORTS if self.configured.get(k)]


@dataclass
class Advice:
    where: str       # l2 | l3 | roster | general
    level: str       # ok | info | warn
    text: str
    code: str = ""   # short fixed word for the program log (never contains names, paths or addresses)


# ----------------------------------------------------------------------------- finding JMRI
def _program_candidates(env: Optional[dict] = None) -> List[Path]:
    e = os.environ if env is None else env
    out: List[Path] = []
    for key, default in (("ProgramFiles", r"C:\Program Files"), ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                         ("ProgramW6432", "")):
        base = e.get(key) or default
        if base:
            out.append(Path(base) / "JMRI")
    return out


def find_install(candidates: Optional[Sequence[Path]] = None) -> str:
    """The JMRI program folder, or '' if none of the usual places holds a JMRI program."""
    for c in (candidates if candidates is not None else _program_candidates()):
        try:
            if c.is_dir() and any((c / m).is_file() for m in PROGRAM_MARKERS):
                return str(c)
        except OSError:
            continue
    return ""


def _profile_bases(home: Path) -> List[Path]:
    return [home / "JMRI", home / ".jmri", home / "Library" / "Preferences" / "JMRI"]


def find_profile(home: Optional[Path] = None) -> str:
    """The profile folder JMRI used most recently (newest profile.properties), or ''."""
    h = home if home is not None else Path(os.path.expanduser("~"))
    best, best_t = "", -1.0
    for base in _profile_bases(h):
        try:
            if not base.is_dir():
                continue
            for child in base.iterdir():
                props = child / "profile" / "profile.properties"
                if props.is_file():
                    t = props.stat().st_mtime
                    if t > best_t:
                        best, best_t = str(child), t
        except OSError:
            continue
    return best


# ----------------------------------------------------------------------------- reading the profile
def parse_properties(text: str) -> Dict[str, str]:
    """Java .properties text: key=value lines, # comments, backslash-escaped colons and equals signs."""
    out: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#!":
            continue
        m = re.match(r"^((?:\\.|[^=:\s\\])+)\s*[=:]\s*(.*)$", line)
        if not m:
            continue
        unesc = lambda v: re.sub(r"\\(.)", r"\1", v)
        out[unesc(m.group(1))] = unesc(m.group(2).strip())
    return out


def _read(path: Path, limit: int = 2 * 1024 * 1024) -> str:
    try:
        if path.is_file() and path.stat().st_size <= limit:
            return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        pass
    return ""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _int(value: object, default: int) -> int:
    try:
        n = int(str(value).strip())
        return n if 0 < n < 65536 else default
    except (TypeError, ValueError):
        return default


def classify_connection(cls: str) -> str:
    c = (cls or "").lower()
    if "loconet" not in c:
        return "other"
    if "hexfile" in c or "simulator" in c:
        return "simulator"
    if "loconetovertcp" in c or "lntcp" in c:
        return "network"
    return "hardware"


def _read_profile_xml(profile: Path):
    """Return (servers JMRI starts on its own, connection kind, connection disabled)."""
    text = _read(profile / "profile" / "profile.xml")
    if not text:
        for node in sorted((profile / "profile").glob("*/profile.xml")) if (profile / "profile").is_dir() else []:
            text = _read(node)
            if text:
                break
    started: Dict[str, bool] = {}
    kinds: List[str] = []
    disabled = False
    if text:
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            root = None
        if root is not None:
            for el in root.iter():
                tag = _local(el.tag)
                if tag == "perform" and el.get("enabled", "yes").lower() == "yes":
                    name = (el.get("name") or "").rsplit(".", 1)[-1]
                    if name in STARTUP_SERVERS:
                        started[STARTUP_SERVERS[name]] = True
                elif tag == "connection":
                    kinds.append(classify_connection(el.get("class") or ""))
                    disabled = disabled or (el.get("disabled", "no").lower() == "yes")
    kind = "none" if text and not kinds else "unknown" if not text else (
        "simulator" if "simulator" in kinds else "hardware" if "hardware" in kinds else
        "network" if "network" in kinds else "other")
    return started, kind, disabled


def count_roster(roster_xml: Path) -> Optional[int]:
    text = _read(roster_xml, MAX_ROSTER_BYTES)
    if not text:
        return 0 if roster_xml.is_file() else None
    return len(re.findall(r"<locomotive\b", text))


def read_profile(profile_dir: str) -> JmriInfo:
    info = JmriInfo(profile_found=bool(profile_dir), profile_dir=profile_dir)
    if not profile_dir:
        return info
    prof = Path(profile_dir)
    props = parse_properties(_read(prof / "profile" / "profile.properties"))
    info.ports["loconet_tcp"] = _int(props.get("jmri-jmrix-loconet-loconetovertcp.port"), DEFAULT_PORTS["loconet_tcp"])
    info.ports["web"] = _int(props.get("jmri-web-server.port"), DEFAULT_PORTS["web"])
    wt = _read(prof / "throttle" / "WiThrottlePreferences.xml")
    if wt:
        m = re.search(r'getPort="(\d+)"', wt)
        if m:
            info.ports["withrottle"] = _int(m.group(1), DEFAULT_PORTS["withrottle"])
    started, kind, disabled = _read_profile_xml(prof)
    for k, v in started.items():
        info.configured[k] = v
    info.connection_kind, info.connection_disabled = kind, disabled
    where = (props.get("jmri-jmrit-roster.directory") or "").strip()
    if where in ("", "preference:", "profile:"):
        roster_dir: Optional[Path] = prof
    elif re.match(r"^[A-Za-z]+:$", where) or where.endswith(":") or where.startswith(("program:", "home:")):
        roster_dir = None
    else:
        roster_dir = Path(where)
    info.roster_count = count_roster(roster_dir / "roster.xml") if roster_dir else None
    return info


def scan(home: Optional[Path] = None, program_dirs: Optional[Sequence[Path]] = None) -> JmriInfo:
    """Find JMRI and read its settings. Never raises."""
    try:
        program = find_install(program_dirs)
        profile = find_profile(home)
        info = read_profile(profile)
        info.installed = bool(program)
        info.program_dir = program
        return info
    except Exception:
        return JmriInfo()


# ----------------------------------------------------------------------------- log line
def advice_log_line(items: List[Advice]) -> str:
    """One privacy-safe line saying which warnings the wizard showed (fixed code words only)."""
    warns = [a.code for a in items if a.level == "warn" and a.code]
    seen = []
    for c in warns:
        if c not in seen:
            seen.append(c)
    return "JMRI ADVICE shown to user: warnings=%s | notes=%s | ok=%s" % (
        ",".join(seen) or "none",
        ",".join(dict.fromkeys(a.code for a in items if a.level == "info" and a.code)) or "none",
        ",".join(dict.fromkeys(a.code for a in items if a.level == "ok" and a.code)) or "none")


def log_summary(info: JmriInfo) -> str:
    """One privacy-safe line: status words and counts only."""
    return ("JMRI SCAN: installed=%s profile=%s servers_started_by_jmri=%s ports=%d/%d/%d jmri_connection=%s%s roster_locos=%s"
            % ("yes" if info.installed else "no", "found" if info.profile_found else "not-found",
               ",".join(info.servers_configured) or "none",
               info.ports["loconet_tcp"], info.ports["withrottle"], info.ports["web"], info.connection_kind,
               "(disabled)" if info.connection_disabled else "",
               "unknown" if info.roster_count is None else info.roster_count))


# ----------------------------------------------------------------------------- advice for the wizard
START_JMRI_FIRST = ("If you want JMRI to use the Digitrax USB port, start JMRI before you start TotalTrainTool. Only "
                    "one program can open the USB (COM) port at a time, so with JMRI running TotalTrainTool reads "
                    "from JMRI's servers instead of the USB port. TotalTrainTool only listens and never sends "
                    "anything to the layout.")


USB_NO_SERVERS_WARNING = (
    "WARNING: JMRI here is set up to use the DCS52 over USB, but none of its Layer 2 (LocoNetOverTcp) or Layer 3 "
    "(WiThrottle) servers are turned on. JMRI should not be run alongside TotalTrainTool like this: JMRI holds the USB "
    "(COM) port, so TotalTrainTool cannot open it, and with no JMRI servers on, TotalTrainTool has nothing else to "
    "connect to. Preferred setup: let JMRI start first, attached to the DCS52 over USB, with its LocoNetOverTcp (Layer 2) "
    "and WiThrottle (Layer 3) servers turned on, then have TotalTrainTool read from those servers.")


def build_advice(info: JmriInfo, probe: Dict[str, object]) -> List[Advice]:
    """Plain-language options for the user, from what JMRI is set up to do and what answered the port probes."""
    if not info.present:
        return []
    l2_up = bool((probe.get("jmri_tcp") or {}).get("ok"))          # type: ignore[union-attr]
    l3_up = bool((probe.get("jmri_wt") or {}).get("ok"))           # type: ignore[union-attr]
    web_up = bool((probe.get("web_roster") or {}).get("ok"))       # type: ignore[union-attr]
    ports = info.ports
    out: List[Advice] = []
    if info.installed:
        out.append(Advice("general", "info", "JMRI is installed on this PC.", code="jmri_installed"))
    if not (l2_up or l3_up or web_up):
        out.append(Advice("general", "warn", "None of JMRI's servers answered, so JMRI does not look like it is "
                                              "running. To use JMRI's servers, start JMRI first, then press Re-scan.", code="jmri_not_running"))
    no_servers = not (info.configured.get("loconet_tcp") or info.configured.get("withrottle") or l2_up or l3_up)
    if info.connection_kind == "hardware" and not info.connection_disabled and no_servers:
        out.append(Advice("l2", "warn", USB_NO_SERVERS_WARNING, code="usb_and_no_servers"))
        out.append(Advice("l3", "warn", USB_NO_SERVERS_WARNING, code="usb_and_no_servers"))
    out.append(Advice("l2", "info", START_JMRI_FIRST, code="start_jmri_first"))

    # --- Layer 2: LocoNetOverTcp
    if l2_up:
        out.append(Advice("l2", "ok", f"JMRI's LocoNetOverTcp server is running (port {ports['loconet_tcp']}). "
                                      "Choosing it lets JMRI and TotalTrainTool share the layout.", code="l2_server_running"))
    elif info.configured.get("loconet_tcp"):
        out.append(Advice("l2", "warn", f"JMRI is set to start its LocoNetOverTcp server (port {ports['loconet_tcp']}) "
                                        "but it is not answering. Start JMRI, wait for it to finish starting, then "
                                        "press Re-scan.", code="l2_server_configured_not_answering"))
    elif info.installed:
        out.append(Advice("l2", "info", "JMRI is not set to start its LocoNetOverTcp server by itself. Start it in "
                                        "JMRI (LocoNet menu, Start LocoNetOverTcp Server), or add it to JMRI's start-up "
                                        "actions in Preferences, then press Re-scan.", code="l2_server_not_configured"))
    ports_list = probe.get("com_ports") or []
    if any("in use" in str(p.get("status", "")).lower() and p.get("is_digitrax")      # type: ignore[union-attr]
           for p in ports_list):                                                         # type: ignore[union-attr]
        out.append(Advice("l2", "warn", "The Digitrax USB port is already in use (probably by JMRI). Choose JMRI "
                                        "LocoNetOverTcp here, not Direct USB.", code="usb_port_in_use"))
    if info.connection_kind == "simulator":
        out.append(Advice("l2", "warn", "JMRI's own LocoNet connection is its built-in simulator, so what TotalTrainTool "
                                        "reads from JMRI is simulated traffic, not your layout.", code="jmri_connection_simulator"))
    elif info.connection_kind == "other":
        out.append(Advice("l2", "warn", "JMRI's connection is not a LocoNet connection. TotalTrainTool only understands "
                                        "LocoNet.", code="jmri_connection_not_loconet"))
    elif info.connection_kind == "none":
        out.append(Advice("l2", "warn", "JMRI has no connection set up yet (see JMRI Preferences > Connections).", code="jmri_connection_none"))
    if info.connection_disabled:
        out.append(Advice("l2", "warn", "JMRI's connection is switched off in its preferences.", code="jmri_connection_disabled"))

    # --- Layer 3: WiThrottle
    if l3_up:
        out.append(Advice("l3", "ok", f"JMRI's WiThrottle server is running (port {ports['withrottle']}). You can "
                                      "choose it below.", code="l3_server_running"))
    elif info.configured.get("withrottle"):
        out.append(Advice("l3", "warn", f"JMRI is set to start its WiThrottle server (port {ports['withrottle']}) but "
                                        "it is not answering. Start JMRI, wait for it to finish starting, then press "
                                        "Re-scan.", code="l3_server_configured_not_answering"))
    elif info.installed:
        out.append(Advice("l3", "info", "JMRI is not set to start its WiThrottle server by itself. Start it from "
                                        "JMRI's menus, or add it to JMRI's start-up actions, then "
                                        "press Re-scan.", code="l3_server_not_configured"))
    out.append(Advice("l3", "info", "Start-up order matters only for the USB port. If TotalTrainTool starts before JMRI "
                                    "(for example both start when you sign in to Windows), it keeps looking for JMRI's "
                                    "servers for 5 minutes.", code="startup_order_note"))

    # --- Roster
    if info.roster_count == 0:
        out.append(Advice("roster", "warn", "JMRI's roster has no locomotives yet, so there is nothing to load. Add "
                                            "locomotives in JMRI first.", code="roster_empty"))
    elif info.roster_count:
        out.append(Advice("roster", "ok", f"JMRI's roster has {info.roster_count} locomotive"
                                          f"{'' if info.roster_count == 1 else 's'}.", code="roster_has_locos"))
    if info.configured.get("web") and not web_up:
        out.append(Advice("roster", "warn", f"JMRI is set to start its web server (port {ports['web']}) but it is not "
                                            "answering, so the roster cannot be synced from it yet.", code="web_configured_not_answering"))
    return out
