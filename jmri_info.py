"""Read-only look at a JMRI installation on this PC, so the setup wizard can advise the user.

Reads only: whether JMRI is installed, the profile JMRI used last, the ports of the LocoNetOverTcp / WiThrottle / web
servers, which of those servers JMRI starts by itself, the kind of LocoNet connection JMRI uses, and how many
locomotives its roster holds. Never writes to JMRI's files and never contacts JMRI (the wizard's port probes do that).
Files are only ever opened for reading, and every parser tolerates files it does not understand.
Nothing here is ever logged except status words and counts: no folder names, user names or addresses.
"""
import os
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from wizard_log import redact_text

DEFAULT_PORTS = {"loconet_tcp": 1234, "withrottle": 12090, "web": 12080}
PROGRAM_MARKERS = ("LaunchJMRI.exe", "DecoderPro.exe", "PanelPro.exe", "DecoderPro.bat", "PanelPro.bat", "jmri.jar")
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
    profile_source: str = ""           # "last-used" (JMRI's own record) | "newest" (best guess) | "" (none found)
    ports: Dict[str, int] = field(default_factory=lambda: dict(DEFAULT_PORTS))
    port_sources: Dict[str, str] = field(default_factory=lambda: {k: "default" for k in DEFAULT_PORTS})  # where each port came from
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
def _natural_key(name: str):
    """'JMRI 5.10' sorts after 'JMRI 5.9': digits compare as numbers."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def _program_candidates(env: Optional[Mapping[str, str]] = None) -> List[Path]:
    """Where a Windows JMRI install may be: the JMRI_HOME variable, then Program Files (both kinds), then the per-user
    programs folder. JMRI's installer may put the program straight in a 'JMRI' folder or in a versioned folder inside
    it ('JMRI\\JMRI 5.x'), so both are listed, the newest version first."""
    e = os.environ if env is None else env
    bases: List[Path] = []
    if e.get("JMRI_HOME"):
        bases.append(Path(e["JMRI_HOME"]))
    for key, default in (("ProgramFiles", r"C:\Program Files"), ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                         ("ProgramW6432", "")):
        base = e.get(key) or default
        if base:
            bases.append(Path(base) / "JMRI")
    if e.get("LOCALAPPDATA"):
        bases.append(Path(e["LOCALAPPDATA"]) / "Programs" / "JMRI")
    out: List[Path] = []
    seen = set()
    for b in bases:
        found = [b]
        try:
            if b.is_dir():
                subs = [c for c in b.iterdir() if c.is_dir() and c.name.lower().startswith("jmri")]
                found += sorted(subs, key=lambda c: _natural_key(c.name), reverse=True)
        except OSError:
            pass
        for c in found:
            k = os.path.normcase(os.path.normpath(str(c)))
            if k not in seen:
                seen.add(k)
                out.append(c)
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


# Per-application files in JMRI's settings folder. Each records which profile the application used last.
APP_CONFIG_GLOBS = ("*ProConfig*.properties", "*.properties")


def _profile_bases(home: Path, env: Optional[Mapping[str, str]] = None) -> List[Path]:
    """Folders JMRI keeps its profiles (and per-user settings) in. JMRI_PREFSDIR and JMRI_USERHOME are the variables
    JMRI itself honours to move them (JMRI_PREFSDIR wins); then the usual per-user places."""
    e = os.environ if env is None else env
    out: List[Path] = []
    if e.get("JMRI_PREFSDIR"):
        out.append(Path(e["JMRI_PREFSDIR"]))
    for root in ([Path(e["JMRI_USERHOME"])] if e.get("JMRI_USERHOME") else []) + [home]:
        out += [root / "JMRI", root / ".jmri", root / "Library" / "Preferences" / "JMRI"]
    uniq: List[Path] = []
    for b in out:
        if b not in uniq:
            uniq.append(b)
    return uniq


_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _is_node_dir(d: Path) -> bool:
    """A per-computer folder inside a profile's 'profile' folder: 'jmri-<node id>' or, in newer JMRI, a UUID."""
    return (d.name.startswith("jmri-") or bool(_UUID.match(d.name))) and _safe_isdir(d)


def _is_profile(d: Path) -> bool:
    return (d / "profile" / "profile.properties").is_file()


def _profiles_xml_items(base: Path) -> List[Tuple[str, str, str]]:
    """(element, attribute, value) for every path-like value in the settings folder's profiles.xml: each 'path'
    attribute, and the text of each <path> element. Its exact layout is not documented."""
    text = _read(base / "profiles.xml")
    if not text:
        return []
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    out: List[Tuple[str, str, str]] = []
    for el in root.iter():
        tag = _local(el.tag)
        if el.get("path"):
            out.append((tag, "path", el.get("path") or ""))
        if tag == "path" and (el.text or "").strip():
            out.append((tag, "text", (el.text or "").strip()))
    return [i for i in out if 0 < len(i[2]) < 520]


def _profiles_xml_dirs(base: Path) -> List[Path]:
    """Folders named in profiles.xml: each is a profile folder or a folder that holds profiles. A relative path is
    taken relative to the settings folder that holds the profiles.xml."""
    out: List[Path] = []
    for _tag, _attr, v in _profiles_xml_items(base):
        p = Path(v)
        out.append(p if p.is_absolute() else base / p)
    return out


def list_profiles(home: Optional[Path] = None, env: Optional[Mapping[str, str]] = None) -> List[Path]:
    """Every JMRI profile folder found in the settings folders and in the folders profiles.xml names."""
    h = home if home is not None else Path(os.path.expanduser("~"))
    out: List[Path] = []
    seen = set()

    def add(d: Path) -> None:
        k = os.path.normcase(os.path.normpath(str(d)))
        if k not in seen:
            seen.add(k)
            out.append(d)

    bases = _profile_bases(h, env)
    extra: List[Path] = []
    for base in bases:
        try:
            extra += _profiles_xml_dirs(base)
        except OSError:
            continue
    for base in bases + extra:
        try:
            if not base.is_dir():
                continue
            if _is_profile(base):
                add(base)
                continue
            for child in base.iterdir():
                if _is_profile(child):
                    add(child)
        except OSError:
            continue
    return out


def _match_kind(value: str, profile: Path) -> str:
    """How a settings value names a profile: folder-name | folder-name-no-ext | full-path | identity | '' (no match).
    The identity is the 'Name.1a2b3c4d' form, taken from any value in the profile's own profile.properties."""
    v = value.strip().lower()
    if not v:
        return ""
    name = profile.name.lower()
    if v == name:
        return "folder-name"
    if name.endswith(".jmri") and v == name[:-5]:
        return "folder-name-no-ext"
    if v == str(profile).lower():
        return "full-path"
    for pv in parse_properties(_read(profile / "profile" / "profile.properties")).values():
        pv = pv.strip()
        if re.fullmatch(r".+\.[0-9a-fA-F]{8}", pv) and pv.lower() == v:
            return "identity"
    return ""


def _app_config_files(home: Path, env: Optional[Mapping[str, str]]) -> List[Path]:
    """JMRI's per-application settings files, most recently written first."""
    files: List[Path] = []
    for base in _profile_bases(home, env):
        try:
            if base.is_dir():
                for g in APP_CONFIG_GLOBS:
                    files += [f for f in base.glob(g) if f.is_file() and f not in files]
        except OSError:
            continue
    try:
        files.sort(key=lambda f: ("proconfig" not in f.name.lower(), -f.stat().st_mtime))
    except OSError:
        return []
    return files


def last_used_details(profiles: Sequence[Path], home: Optional[Path] = None,
                      env: Optional[Mapping[str, str]] = None) -> Optional[Tuple[Path, Path, str, str]]:
    """(profile, settings file, key, how the value matched) for the profile JMRI's applications record as last used,
    or None. The most recently written settings file that names a profile decides; the key names are not documented,
    so any value that names a profile counts."""
    h = home if home is not None else Path(os.path.expanduser("~"))
    for f in _app_config_files(h, env):
        for key, value in parse_properties(_read(f, 64 * 1024)).items():
            for prof in profiles:
                kind = _match_kind(value, prof)
                if kind:
                    return prof, f, key, kind
    return None


def last_used_profile(profiles: Sequence[Path], home: Optional[Path] = None,
                      env: Optional[Mapping[str, str]] = None) -> Optional[Path]:
    """The profile JMRI's applications record as last used, or None."""
    d = last_used_details(profiles, home, env)
    return d[0] if d else None


def locate_profile(home: Optional[Path] = None, env: Optional[Mapping[str, str]] = None) -> Tuple[str, str]:
    """(profile folder, how it was chosen): the profile JMRI used last if its own files say so, otherwise the profile
    written most recently, otherwise ('', '')."""
    h = home if home is not None else Path(os.path.expanduser("~"))
    profiles = list_profiles(h, env)
    if not profiles:
        return "", ""
    used = last_used_profile(profiles, h, env)
    if used is not None:
        return str(used), "last-used"
    def written(p: Path) -> float:
        try:
            return (p / "profile" / "profile.properties").stat().st_mtime
        except OSError:
            return -1.0
    return str(max(profiles, key=written)), "newest"


def find_profile(home: Optional[Path] = None, env: Optional[Mapping[str, str]] = None) -> str:
    """The folder of the profile JMRI used most recently, or ''."""
    return locate_profile(home, env)[0]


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
    if "jmri-jmrix-loconet-loconetovertcp.port" in props:
        info.port_sources["loconet_tcp"] = "profile.properties:jmri-jmrix-loconet-loconetovertcp.port"
    if "jmri-web-server.port" in props:
        info.port_sources["web"] = "profile.properties:jmri-web-server.port"
    wt = _read(prof / "throttle" / "WiThrottlePreferences.xml")
    if wt:
        m = re.search(r'getPort="(\d+)"', wt)
        if m:
            info.ports["withrottle"] = _int(m.group(1), DEFAULT_PORTS["withrottle"])
            info.port_sources["withrottle"] = "throttle/WiThrottlePreferences.xml:getPort"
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


def scan(home: Optional[Path] = None, program_dirs: Optional[Sequence[Path]] = None,
         env: Optional[Mapping[str, str]] = None) -> JmriInfo:
    """Find JMRI and read its settings. Never raises."""
    try:
        program = find_install(program_dirs if program_dirs is not None else _program_candidates(env))
        profile, source = locate_profile(home, env)
        info = read_profile(profile)
        info.installed = bool(program)
        info.program_dir = program
        info.profile_source = source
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
    return ("JMRI SCAN: installed=%s profile=%s%s servers_started_by_jmri=%s ports=%d/%d/%d jmri_connection=%s%s roster_locos=%s"
            % ("yes" if info.installed else "no", "found" if info.profile_found else "not-found",
               "(%s)" % info.profile_source if info.profile_source else "",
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
    l2_busy = port_busy("l2", probe.get("jmri_tcp") or {}) and not l2_up        # type: ignore[arg-type]
    l3_busy = port_busy("l3", probe.get("jmri_wt") or {}) and not l3_up         # type: ignore[arg-type]
    web_busy = port_busy("roster", probe.get("web_roster") or {}) and not web_up  # type: ignore[arg-type]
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
    elif l2_busy:
        out.append(Advice("l2", "warn", _busy_detail("l2", int((probe.get("jmri_tcp") or {}).get("port") or ports["loconet_tcp"])),  # type: ignore[union-attr]
                          code="l2_port_busy"))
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
    elif l3_busy:
        out.append(Advice("l3", "warn", _busy_detail("l3", int((probe.get("jmri_wt") or {}).get("port") or ports["withrottle"])),  # type: ignore[union-attr]
                          code="l3_port_busy"))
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
    if web_busy:
        out.append(Advice("roster", "warn", _busy_detail("roster", int((probe.get("web_roster") or {}).get("port") or ports["web"])),  # type: ignore[union-attr]
                          code="web_port_busy"))
    elif info.configured.get("web") and not web_up:
        out.append(Advice("roster", "warn", f"JMRI is set to start its web server (port {ports['web']}) but it is not "
                                            "answering, so the roster cannot be synced from it yet.", code="web_configured_not_answering"))
    return out


# ----------------------------------------------------------------------------- preferred setup check
# The preferred setup: JMRI holds the Digitrax USB port and serves Layer 2 (LocoNetOverTcp), Layer 3 (WiThrottle) and
# the roster (web server) on its default ports; TotalTrainTool only reads from those services.
@dataclass
class ServiceStatus:
    key: str       # l2 | l3 | roster
    label: str     # shown to the user
    port: int
    state: str     # ok | empty (roster answers but holds no locomotives) | port_busy (another program holds the port) | not_answering | not_enabled | no_jmri
    detail: str    # what is working or not, and what to do about it
    code: str = ""  # fixed word for the program log

    @property
    def working(self) -> bool:
        return self.state == "ok"


@dataclass
class PreferredSetup:
    services: List[ServiceStatus]
    jmri_present: bool = False
    jmri_running: bool = False     # at least one of JMRI's servers answered

    @property
    def all_ok(self) -> bool:
        return bool(self.services) and all(s.working for s in self.services)

    @property
    def working(self) -> List[ServiceStatus]:
        return [s for s in self.services if s.working]

    @property
    def failing(self) -> List[ServiceStatus]:
        return [s for s in self.services if not s.working]

    def get(self, key: str) -> Optional[ServiceStatus]:
        return next((s for s in self.services if s.key == key), None)


# Menu paths and start-up actions are the ones in doc/JMRI DecoderPro Setup Guide for TotalTrainTool.pdf.
HOW_TO_ENABLE = {
    "l2": "In JMRI choose LocoNet > Start LocoNetOverTCP Server to try it now. To make it start every time, open Edit > "
          "Preferences > Start Up, click Add > Perform action..., choose Start LocoNetOverTCP Server, Save and restart JMRI.",
    "l3": "In JMRI choose Tools > Throttles > Start WiThrottle to try it now. To make it start every time, open Edit > "
          "Preferences > Start Up, click Add > Perform action..., choose Start WiThrottle Server, Save and restart JMRI.",
    "roster": "In JMRI choose Tools > Start JMRI Web Server to try it now. To make it start every time, open Edit > "
              "Preferences > Start Up, click Add > Perform action..., choose Start Web Server, Save and restart JMRI.",
}
_SERVICES = (("l2", "loconet_tcp", "jmri_tcp", "Layer 2: JMRI LocoNetOverTcp server"),
             ("l3", "withrottle", "jmri_wt", "Layer 3: JMRI WiThrottle server"),
             ("roster", "web", "web_roster", "Roster: JMRI web server"))


def port_busy(key: str, p: Mapping[str, object]) -> bool:
    """True if something accepted a connection on a service's port but is not that JMRI service: the port is taken by
    another program (LM Studio's local server uses 1234, for example), so JMRI cannot start its own server there."""
    msg = str(p.get("msg") or "")
    if key == "l2":
        return msg.startswith("Port open")
    if key == "l3":
        return bool(p.get("listening")) and not p.get("ok")
    return "HTTP Error" in msg                       # an HTTP server answered but it is not JMRI's roster service


def _busy_detail(key: str, port: int) -> str:
    name = {"l2": "JMRI's LocoNetOverTcp server (it sent no LocoNet greeting)",
            "l3": "JMRI's WiThrottle server (it sent no WiThrottle greeting)",
            "roster": "JMRI's web server (it does not serve JMRI's roster)"}[key]
    fix = {"l2": "Edit > Preferences > LocoNetOverTCP Server",
           "l3": "Edit > Preferences > WiThrottle",
           "roster": "Edit > Preferences > Web Server"}[key]
    extra = " LM Studio's local server uses port 1234 by default." if key == "l2" and port == 1234 else ""
    return ("Something else is already using port %d and it is not %s.%s While it holds the port JMRI cannot start its own "
            "server there (JMRI's Help > System Console shows 'Address already in use'). Fix: close or re-port the other program, "
            "or change the port in JMRI (%s), restart JMRI and press Re-scan. TotalTrainTool reads JMRI's port from its files."
            % (port, name, extra, fix))


def preferred_setup_status(info: JmriInfo, probe: Mapping[str, object]) -> PreferredSetup:
    """What works and what does not, for the preferred setup. `probe` is setup_probe.probe_all()'s result: a service
    counts as working only if it answered the wizard's own passive check, whatever the JMRI files say."""
    services: List[ServiceStatus] = []
    for key, pkey, probe_key, label in _SERVICES:
        p = probe.get(probe_key) or {}
        port = int(p.get("port") or info.ports.get(pkey) or DEFAULT_PORTS[pkey])      # type: ignore[union-attr]
        up = bool(p.get("ok"))                                                          # type: ignore[union-attr]
        if up and key == "roster" and not p.get("count"):                              # type: ignore[union-attr]
            state, code = "empty", "roster_empty"
            detail = (f"Answering on port {port}, but JMRI's roster has no locomotives yet. Add your locomotives in "
                      "JMRI (DecoderPro), or use a roster file instead.")
        elif up:
            state, code = "ok", f"{key}_ok"
            detail = f"Working (port {port})."
            if key == "roster":
                n = int(p.get("count") or 0)                                            # type: ignore[union-attr]
                detail = f"Working (port {port}, {n} locomotive{'' if n == 1 else 's'})."
        elif port_busy(key, p):
            state, code = "port_busy", f"{key}_port_busy"
            detail = _busy_detail(key, port)
        elif not info.present:
            state, code = "no_jmri", f"{key}_no_jmri"
            detail = ("Not answering, and JMRI was not found on this PC. If JMRI is installed somewhere unusual, "
                      "start it and press Re-scan. " + HOW_TO_ENABLE[key])
        elif info.configured.get(pkey):
            state, code = "not_answering", f"{key}_not_answering"
            detail = (f"JMRI is set to start this on port {port} but it is not answering. Start JMRI, wait for it to "
                      "finish starting, then press Re-scan.")
        else:
            state, code = "not_enabled", f"{key}_not_enabled"
            detail = f"Not answering on port {port}, and JMRI is not set to start it. " + HOW_TO_ENABLE[key]
        services.append(ServiceStatus(key, label, port, state, detail, code))
    return PreferredSetup(services, jmri_present=info.present, jmri_running=any(s.working or s.state == "empty" for s in services))


@dataclass
class DirectAttachPlan:
    """What 'continue without JMRI's services' would set. None means leave that choice as the scan chose it."""
    l2_mode: Optional[str] = None       # "direct_usb"
    l3_choice: Optional[str] = None     # "lnwi"
    notes: List[str] = field(default_factory=list)


def core_ok(status: PreferredSetup) -> bool:
    """Layer 2 and Layer 3 are both served by JMRI. An empty roster alone does not stop the preferred setup: it fills in
    once locomotives are added in DecoderPro."""
    by = {s.key: s for s in status.services}
    return bool(by.get("l2") and by.get("l3") and by["l2"].working and by["l3"].working)


def direct_attach_plan(status: PreferredSetup, probe: Mapping[str, object]) -> DirectAttachPlan:
    """The alternate setup, for only the layers JMRI is not serving: Layer 2 straight from the DCS52's USB port, Layer 3
    from the Digitrax LNWI over Wi-Fi. The roster has no direct alternative (a roster file is used if one was found)."""
    plan = DirectAttachPlan()
    l2, l3, ro = status.get("l2"), status.get("l3"), status.get("roster")
    if l2 is not None and not l2.working:
        ports = [p for p in (probe.get("com_ports") or []) if p.get("is_digitrax")]       # type: ignore[union-attr]
        free = [p for p in ports if p.get("accessible")]
        if free:
            plan.l2_mode = "direct_usb"
            plan.notes.append("Layer 2: read the DCS52 directly through its USB port (%s). Close JMRI first: "
                              "only one program can use the port." % free[0].get("device", "COM port"))
        elif ports:
            plan.notes.append("Layer 2: the Digitrax USB port is already in use, probably by JMRI, so TotalTrainTool "
                              "cannot open it. Close JMRI, or turn on JMRI's LocoNetOverTCP server and use that instead.")
        else:
            plan.notes.append("Layer 2: no Digitrax USB port was found. Plug the DCS52 in with its USB cable "
                              "and press Re-scan.")
    if l3 is not None and not l3.working:
        plan.l3_choice = "lnwi"
        if (probe.get("lnwi") or {}).get("ok"):                                           # type: ignore[union-attr]
            plan.notes.append("Layer 3: the Digitrax LNWI answered at 192.168.7.1:12090 and will be used.")
        else:
            plan.notes.append("Layer 3: the Digitrax LNWI (192.168.7.1:12090) did not answer. Join this PC to the LNWI's "
                              "Wi-Fi in the Layer 3 step. If this PC has a single Wi-Fi adapter and no Ethernet, that "
                              "disconnects it from your home network and the Internet until you switch back.")
    if ro is not None and not ro.working:
        plan.notes.append("Roster: there is no direct alternative. A JMRI roster file on this PC is used if one was "
                          "found, otherwise locomotives show by address only. You can add the roster later in Setup.")
    return plan


def preferred_log_line(status: PreferredSetup, choice: str = "") -> str:
    """One privacy-safe line: fixed state words only."""
    states = " ".join("%s=%s" % (s.key, s.state) for s in status.services)
    return "PREFERRED SETUP: %s all_ok=%s%s" % (states, "yes" if status.all_ok else "no",
                                                 (" choice=" + choice) if choice else "")


# ----------------------------------------------------------------------------- structure report for the program log
# A shareable picture of what JMRI's folders and files look like on this PC, so the detection above can be checked
# against a real install. Names and structure only: file and folder names JMRI makes, XML element and attribute names,
# property keys. Values are shown only when they are a number or yes/no (ports, switches) or a JMRI class name. Profile
# and node folders are masked, unknown files in the preferences folder are shown by extension only, and this PC's
# folders and the Windows user and PC names are replaced. Read-only; never raises.
DIAG_MAX_LINES = 170
DIAG_MAX_LINE = 700
_VALUE_OK = re.compile(r"^(?:true|false|yes|no|\d{1,6}|(?:preference|profile|program|home|scripts):)$", re.I)
_PLAIN_ATTR = re.compile(r"^[A-Za-z0-9 ._-]{1,40}$")
# Names JMRI itself creates in its settings folder (anything else there may be a user's own file).
_KNOWN_SETTINGS_NAMES = re.compile(
    r"^(?:profiles\.xml|nodeIdentity\.xml|roster\.xml|decoderIndex\.xml|[A-Za-z]*ProConfig\d*\.properties|"
    r"preferences\.xml|messages\.log(?:\.\d+)?|session\.log(?:\.\d+)?|roster|log|preferences|profile|throttle|"
    r"programmers|resources|decoders|jython|web|cache|backup|temp|logix|jmri-[0-9a-fA-F:\-]+)$", re.I)
_CLASS_ATTRS = {"connection": ("class", "disabled", "manufacturer", "systemPrefix"),
                "perform": ("class", "name", "type", "enabled")}


def _show(v: str) -> str:
    v = (v or "").strip()
    return v if _VALUE_OK.match(v) else "<text:%d>" % len(v)


def _xml_report(path: Path) -> List[str]:
    """Structure of an XML file: root, element counts, attribute names, port-like items, connection/start-up items."""
    text = _read(path)
    if not text:
        return ["unreadable-or-empty" if path.is_file() else "missing"]
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return ["xml-parse-error: %s" % str(exc)[:80]]
    counts: Counter = Counter()
    attrs: Dict[str, set] = {}
    hints: List[str] = []
    items: List[str] = []
    for el in root.iter():
        tag = _local(el.tag)
        counts[tag] += 1
        attrs.setdefault(tag, set()).update(_local(k) for k in el.attrib)
        for k, v in el.attrib.items():
            if "port" in k.lower() and "export" not in k.lower():
                hints.append("%s@%s=%s" % (tag, _local(k), _show(v)))
        if "port" in tag.lower() and el.text and el.text.strip():
            hints.append("%s=%s" % (tag, _show(el.text)))
        if tag in _CLASS_ATTRS:
            def one(a: str) -> str:
                v = el.get(a) or ""
                if a == "class" and tag == "connection":
                    return v[:120]
                if a in ("class", "name"):
                    return v.rsplit(".", 1)[-1]
                return v if a in ("manufacturer", "systemPrefix", "type") and _PLAIN_ATTR.match(v) else _show(v)
            vals = " ".join("%s=%s" % (a, one(a)) for a in _CLASS_ATTRS[tag] if el.get(a) is not None)
            items.append("%s[%s]" % (tag, vals))
    out = ["root=%s elements=%s" % (_local(root.tag), " ".join("%s*%d" % (t, n) for t, n in counts.most_common(40)))]
    out.append("attributes=" + "; ".join("%s(%s)" % (t, ",".join(sorted(a))) for t, a in sorted(attrs.items()) if a)[:500])
    if hints:
        out.append("port-like=" + " ".join(hints[:20]))
    for it in items[:25]:
        out.append("item " + it)
    return out


def _props_report(path: Path, masked_values: bool = True) -> List[str]:
    text = _read(path, 256 * 1024)
    if not text:
        return ["unreadable-or-empty" if path.is_file() else "missing"]
    props = parse_properties(text)
    out = ["%d keys" % len(props)]
    out += ["%s=%s" % (k, _show(v)) for k, v in sorted(props.items())[:80]]
    return out


def _names(d: Path, mask) -> List[str]:
    """Entry names of a folder, each passed through mask(path) -> shown name."""
    try:
        return sorted(mask(c) for c in d.iterdir())
    except OSError:
        return []


def _profiles_xml_id_shapes(base: Path) -> List[str]:
    """How each profile's 'id' attribute in profiles.xml is shaped, without the name: 'Name.1a2b3c4d' or other."""
    text = _read(base / "profiles.xml")
    try:
        root = ET.fromstring(text) if text else None
    except ET.ParseError:
        return []
    out: List[str] = []
    for el in (root.iter() if root is not None else []):
        v = el.get("id")
        if v is not None:
            out.append("<name>.<8 hex>" if re.fullmatch(r".+\.[0-9a-fA-F]{8}", v) else "<text:%d>" % len(v))
    return out[:6]


def _diag_collect(home: Path, env: Mapping[str, str], program_dirs: Optional[Sequence[Path]]) -> List[str]:
    out: List[str] = []
    add = out.append
    rp = lambda p: redact_text(str(p), home, env)           # noqa: E731

    add("environment: " + " ".join("%s=%s" % (k, ("set:" + rp(env[k])) if env.get(k) else "unset")
                                   for k in ("JMRI_HOME", "JMRI_PREFSDIR", "JMRI_USERHOME")))

    # --- the program
    cands = program_dirs if program_dirs is not None else _program_candidates(env)
    existing = [c for c in cands if _safe_isdir(c)]
    add("program: %d places checked, %d exist" % (len(cands), len(existing)))
    for c in existing[:10]:
        marks = [m for m in PROGRAM_MARKERS if _safe_isfile(c / m)]
        add("program-place %s markers=%s" % (rp(c), ",".join(marks) or "none"))
    chosen = find_install(cands)
    if chosen:
        add("program-folder-contents: " + " ".join(_names(Path(chosen), lambda c: c.name + ("/" if _safe_isdir(c) else ""))[:50]))

    # --- settings / profile folders
    profiles = list_profiles(home, env)
    pidx = {os.path.normcase(os.path.normpath(str(p))): i + 1 for i, p in enumerate(profiles)}

    def mask(c: Path) -> str:
        if os.path.normcase(os.path.normpath(str(c))) in pidx:
            return "<profile#%d>%s" % (pidx[os.path.normcase(os.path.normpath(str(c)))], ".jmri" if c.name.lower().endswith(".jmri") else "")
        if _safe_isdir(c) and _is_profile(c):
            return "<profile>"
        if _KNOWN_SETTINGS_NAMES.match(c.name) or (c.suffix.lower() == ".properties" and not _safe_isdir(c)):
            return c.name + ("/" if _safe_isdir(c) else "")
        return ("<dir>" if _safe_isdir(c) else "<file%s>" % (c.suffix.lower() or "")) 

    bases = _profile_bases(home, env)
    add("settings-places: %d checked, %d exist, %d profiles found" % (len(bases), sum(_safe_isdir(b) for b in bases), len(profiles)))
    for b in bases:
        if not _safe_isdir(b):
            continue
        add("settings-place %s: %s" % (rp(b), " ".join(_names(b, mask)[:60]) or "(empty)"))
        px = b / "profiles.xml"
        if px.is_file():
            for line in _xml_report(px):
                add("profiles.xml: " + line)
            for tag, attr, val in _profiles_xml_items(b):
                p = Path(val)
                target = p if p.is_absolute() else b / p
                is_prof, holds = _safe_isdir(target) and _is_profile(target), any(_is_profile(c) for c in _safe_children(target))
                if tag == "profile" or is_prof:
                    # The last part of a profile's path is the profile's own name: never written, found or not.
                    head, _sep, last = val.rstrip("\\/").rpartition("\\" if "\\" in val else "/")
                    shown = (redact_text(head, home, env) + (_sep or "")) + "<profile>" + (".jmri" if last.lower().endswith(".jmri") else "")
                else:
                    shown = redact_text(val, home, env)
                add("profiles.xml %s@%s: %s absolute=%s exists=%s is-profile=%s holds-profiles=%s separators=%s"
                    % (tag, attr, shown, "yes" if p.is_absolute() else "no", "yes" if _safe_isdir(target) else "no",
                       "yes" if is_prof else "no", "yes" if holds else "no", "backslash" if "\\" in val else "slash" if "/" in val else "none"))
            for el in _profiles_xml_id_shapes(b):
                add("profiles.xml profile id looks like: " + el)
    for f in _app_config_files(home, env)[:6]:
        add("app-settings-file %s" % f.name)
        for line in _props_report(f):
            add("  " + line)

    # --- which profile
    used = last_used_details(profiles, home, env) if profiles else None
    if used:
        add("last-used: profile#%d via %s key=%s matched-as=%s" % (pidx.get(os.path.normcase(os.path.normpath(str(used[0]))), 0), used[1].name, used[2], used[3]))
    else:
        add("last-used: no settings value names a profile" if profiles else "last-used: no profiles found")

    chosen_profile, source = locate_profile(home, env)
    if not chosen_profile:
        return out
    prof = Path(chosen_profile)
    add("chosen-profile: #%d source=%s" % (pidx.get(os.path.normcase(os.path.normpath(str(prof))), 0), source))

    def inside(c: Path) -> str:
        name = c.name
        if _is_node_dir(c):
            return "<node>/"
        return name + ("/" if _safe_isdir(c) else "")

    add("profile-folder: " + " ".join(_names(prof, inside)[:60]))
    pdir = prof / "profile"
    add("profile/: " + " ".join(_names(pdir, inside)[:60]))
    nodes = [c for c in _safe_children(pdir) if _is_node_dir(c)]
    for n in nodes[:3]:
        add("profile/<node>/: " + " ".join(sorted(c.name for c in _safe_children(n))[:40]))
    for sub in sorted((c for c in _safe_children(prof) if _safe_isdir(c) and c.name != "profile" and not _is_node_dir(c)),
                      key=lambda c: c.name)[:12]:
        add("%s/: %s" % (sub.name, " ".join(sorted(c.name for c in _safe_children(sub))[:30])))

    add("profile.properties: ")
    for line in _props_report(pdir / "profile.properties"):
        add("  " + line)
    xmls = [pdir / "profile.xml"] + [n / "profile.xml" for n in nodes[:3]] + [prof / "throttle" / "WiThrottlePreferences.xml"]
    for x in xmls:
        if x.is_file():
            label = "profile/%s%s" % ("<node>/" if _is_node_dir(x.parent) else "", x.name) if x.name == "profile.xml" else "throttle/" + x.name
            for line in _xml_report(x):
                add("%s: %s" % (label, line))
    # Every other XML or properties file in the profile (one level), because the server settings may live in any of them.
    seen = set(str(x) for x in xmls) | {str(pdir / "profile.properties")}
    others: List[Path] = []
    for d in [prof] + [c for c in _safe_children(prof) if _safe_isdir(c) and not _is_node_dir(c) and c.name != "profile"]:
        others += [c for c in _safe_children(d) if c.is_file() and c.suffix.lower() in (".xml", ".properties") and str(c) not in seen
                   and c.name.lower() != "roster.xml"]
    for o in sorted(others)[:20]:
        rel = o.relative_to(prof).as_posix()
        if o.suffix.lower() == ".properties":
            add("extra %s: %s" % (rel, " ".join(_props_report(o)[:30])))
        else:
            rep_lines = _xml_report(o)
            hints = [l for l in rep_lines if l.startswith("port-like=")]
            add("extra %s: %s" % (rel, (rep_lines[0].split(" elements=")[0] + " elements=%d" % len(rep_lines[0].split()) if rep_lines else "")
                                  + ((" | " + hints[0]) if hints else "")))

    # --- what the parser concluded
    info = read_profile(chosen_profile)
    add("parsed: ports l2/l3/web=%d/%d/%d sources=%s | started-by-jmri=%s | connection=%s%s"
        % (info.ports["loconet_tcp"], info.ports["withrottle"], info.ports["web"],
           ";".join("%s<-%s" % (k, v) for k, v in info.port_sources.items()),
           ",".join(info.servers_configured) or "none", info.connection_kind, "(disabled)" if info.connection_disabled else ""))
    where = (parse_properties(_read(pdir / "profile.properties")).get("jmri-jmrit-roster.directory") or "").strip()
    add("roster: directory-setting=%s roster.xml=%s locos=%s" % (
        where if where in ("", "preference:", "profile:", "program:", "home:", "scripts:") else "<custom>",
        "found" if (prof / "roster.xml").is_file() else "not-in-profile", "unknown" if info.roster_count is None else info.roster_count))
    return out


def _safe_isdir(p: Path) -> bool:
    try:
        return p.is_dir()
    except OSError:
        return False


def _safe_isfile(p: Path) -> bool:
    try:
        return p.is_file()
    except OSError:
        return False


def _safe_children(d: Path) -> List[Path]:
    try:
        return list(d.iterdir()) if d.is_dir() else []
    except OSError:
        return []


def diagnostic_lines(home: Optional[Path] = None, env: Optional[Mapping[str, str]] = None,
                     program_dirs: Optional[Sequence[Path]] = None) -> List[str]:
    """Lines for the program log describing JMRI's files on this PC (see the notes above). Never raises."""
    h = home if home is not None else Path(os.path.expanduser("~"))
    e = os.environ if env is None else env
    try:
        raw = _diag_collect(h, e, program_dirs)
    except Exception as exc:                                  # a report must never break the wizard
        raw = ["report stopped early: %s" % type(exc).__name__]
    lines: List[str] = []
    for line in raw:
        line = redact_text(line, h, e)
        if len(line) > DIAG_MAX_LINE:
            line = line[:DIAG_MAX_LINE] + "...(cut)"
        lines.append("JMRI FILES: " + line)
        if len(lines) >= DIAG_MAX_LINES:
            lines.append("JMRI FILES: ...(report cut at %d lines)" % DIAG_MAX_LINES)
            break
    return lines
