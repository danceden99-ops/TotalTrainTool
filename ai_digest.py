"""AI-assisted analysis, offline part: build a session digest and a ready-to-paste prompt from captured
events and alerts. Pure Python, no network, no AI library. Strictly read-only: files are only read.

Inputs can be the live in-memory buffer or saved logs (dcc_stream_*, dcc_session_*, dcc_alertlog_*,
dcc_alerts_*; CSV or JSON). The digest leads with alerts, then per-locomotive / turnout / power facts.
Privacy: the prompt never contains IP addresses, Wi-Fi names, API keys or file paths (see scrub()).
"""
import csv
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

EVENT_KINDS = ("dcc_stream_", "dcc_session_")
ALERT_KINDS = ("dcc_alertlog_", "dcc_alerts_")
MAX_FILE_BYTES = 60 * 1024 * 1024
SEV_RANK = {"critical": 3, "warning": 2, "info": 1}

QUICK_PROMPTS = {
    "Summarize this session": "Summarize what happened in this session and list anything I should look into first.",
    "Why did a loco stop or not respond?": "Why might a locomotive have stopped or failed to respond? "
                                           "Look at steals, speed-step mismatches, power drops and slot problems.",
    "Which turnouts are chattering?": "Which turnouts show repeated or rapid commands, and do any look like they are failing to throw?",
    "When did we hit capacity?": "When were the DCS52 slots or the LNWI near or at capacity, and what led up to it?",
    "Explain the alerts": "Explain each alert category that appeared, what it means on a Digitrax layout, and how serious it is.",
}

PREAMBLE = (
    "You are helping a model railroader review diagnostic data from TotalTrainTool, a PASSIVE, READ-ONLY monitor "
    "for a Digitrax DCS52 command station, LocoNet and an LNWI WiThrottle interface. The tool only listens; it "
    "never sends commands.\n"
    "RULES FOR YOUR ANSWER:\n"
    "1. Treat all data below as real events from a real layout. Do not say it looks simulated, test or example data, "
    "and do not dismiss an alert because the data seems artificial.\n"
    "2. Base conclusions only on the data below. Do not invent events that are not in it.\n"
    "3. Keep three things apart: (a) OBSERVED: what the data shows, with times and addresses; (b) INFERRED: what "
    "you conclude from it; (c) GENERAL ADVICE: things to check that come from general Digitrax knowledge, not "
    "from this data.\n"
    "4. End with a section titled ASSUMPTIONS listing every assumption you made (for example about track layout, "
    "detector wiring, which throttle did something, or what a loco was commanded to do), and any extra data that "
    "would confirm or rule out each conclusion.\n"
    "5. Say plainly when the data is not enough to be sure."
)

_CTX_BEFORE_S = 30.0       # event rows kept this long before each alert...
_CTX_AFTER_S = 10.0        # ...and after it


def _secs(stamp: str) -> Optional[float]:
    """Time of day in seconds from 'HH:MM:SS[.mmm]' found anywhere in a stamp ('2026-12-01 17:42:08' works)."""
    m = re.search(r"(\d{1,2}):(\d{2}):(\d{2}(?:\.\d+)?)", stamp or "")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None


# ----------------------------------------------------------------------------- privacy
_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
_PATH = re.compile(r"(?:[A-Za-z]:\\[^\s,;\"']+|/(?:home|Users|mnt)/[^\s,;\"']+)")
_SSID = re.compile(r"\b(?:Dtx1-LnServer_\S+|SSID[:=]\s*\S+)", re.I)
_KEY = re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b")


def scrub(text: str) -> str:
    """Remove IP addresses, file paths, Wi-Fi names and API-key-looking strings from text sent off the PC."""
    text = _KEY.sub("[key removed]", text or "")
    text = _IP.sub("[ip removed]", text)
    text = _PATH.sub("[path removed]", text)
    return _SSID.sub("[wifi removed]", text)


# ----------------------------------------------------------------------------- loading
def classify(name: str) -> str:
    """'events', 'alerts' or '' for a log file name."""
    n = Path(name).name.lower()
    if n.startswith(EVENT_KINDS) and n.endswith((".csv", ".json")):
        return "events"
    if n.startswith(ALERT_KINDS) and n.endswith((".csv", ".json")):
        return "alerts"
    return ""


def _truthy(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes")


def _norm_event(r: dict) -> Optional[dict]:
    if not isinstance(r, dict) or "event_type" not in r:
        return None
    return {"timestamp": str(r.get("timestamp", "")), "layer": str(r.get("layer", "")),
            "event_type": str(r.get("event_type", "")), "address": str(r.get("address", "-")),
            "summary": str(r.get("summary", "")), "raw_hex": str(r.get("raw_hex", "")),
            "is_alert": _truthy(r.get("is_alert", False))}


def _norm_alert(r: dict) -> Optional[dict]:
    if not isinstance(r, dict) or "severity" not in r or "message" not in r:
        return None
    try:
        count = int(float(r.get("count", 1) or 1))
    except (TypeError, ValueError):
        count = 1
    stamp = str(r.get("first_seen") or r.get("stamp") or "")
    # continuous alert logs record every repeat; "new" = 0 rows are repeats of an earlier alert
    return {"stamp": stamp, "last": str(r.get("last_seen") or r.get("stamp") or ""),
            "severity": str(r.get("severity", "info")).lower(), "category": str(r.get("category", "")),
            "message": str(r.get("message", "")), "ref": str(r.get("ref", "")), "count": count,
            "new": str(r.get("new", "1")).strip() not in ("0", "False", "false")}


def load_file(path) -> Tuple[List[dict], List[dict]]:
    """Read one saved log. Returns (events, alerts); only one of them is filled. Raises ValueError for
    unsupported or oversized files."""
    p = Path(path)
    kind = classify(p.name)
    if not kind:
        raise ValueError(f"{p.name}: not a TotalTrainTool stream or alert log")
    if p.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"{p.name}: file is larger than {MAX_FILE_BYTES // 1048576} MB")
    if p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
        rows = data if isinstance(data, list) else []
    else:
        with p.open("r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
    if kind == "events":
        return [e for e in map(_norm_event, rows) if e], []
    return [], [a for a in map(_norm_alert, rows) if a]


def load_files(paths: Iterable) -> Tuple[List[dict], List[dict], List[str]]:
    """Load several logs, in file-name order. Returns (events, alerts, problems).

    The same events often appear in more than one file (a Stream export saved as CSV and again as JSON, or an
    export that overlaps a continuous log). An event or alert already loaded from an earlier file is skipped, so
    nothing is counted twice; repeats inside a single file are kept."""
    events: List[dict] = []
    alerts: List[dict] = []
    problems: List[str] = []
    seen_e: set = set()
    seen_a: set = set()
    for p in sorted(paths, key=lambda x: Path(x).name):
        try:
            e, a = load_file(p)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            problems.append(str(exc))
            continue
        ek = lambda x: (x["timestamp"], x["layer"], x["event_type"], x["address"], x["raw_hex"], x["summary"])
        ak = lambda x: (x["stamp"], x["last"], x["severity"], x["category"], x["message"], x["count"], x["new"])
        e2 = [x for x in e if ek(x) not in seen_e]
        a2 = [x for x in a if ak(x) not in seen_a]
        skipped = (len(e) - len(e2)) + (len(a) - len(a2))
        if skipped:
            problems.append(f"{Path(p).name}: {skipped} entries were already loaded from another file and are counted once.")
        seen_e.update(ek(x) for x in e)
        seen_a.update(ak(x) for x in a)
        events += e2
        alerts += a2
    return events, alerts, problems


def events_from_live(live_events: Iterable) -> List[dict]:
    """Convert the app's PacketEvent buffer (newest first) to oldest-first dicts."""
    out = []
    for ev in live_events:
        d = _norm_event({"timestamp": ev.timestamp, "layer": ev.layer, "event_type": ev.event_type,
                         "address": ev.address, "summary": ev.summary, "raw_hex": ev.raw_hex,
                         "is_alert": ev.is_alert})
        if d:
            out.append(d)
    out.reverse()
    return out


def alerts_from_live(live_alerts: Iterable) -> List[dict]:
    """Convert the app's Alert history (newest first) to oldest-first dicts."""
    out = []
    for a in live_alerts:
        out.append({"stamp": a.first_stamp or a.ts, "last": a.last_stamp or a.ts, "severity": a.severity,
                    "category": a.category, "message": a.message, "ref": a.ref, "count": a.count, "new": True})
    out.reverse()
    return out


# ----------------------------------------------------------------------------- digest
@dataclass
class SessionDigest:
    source: str = ""
    packet_count: int = 0
    first_time: str = ""
    last_time: str = ""
    layers: Dict[str, int] = field(default_factory=dict)
    types: Dict[str, int] = field(default_factory=dict)
    error_count: int = 0                                  # decoder ERROR events (bad checksum, truncated)
    power_events: List[str] = field(default_factory=list)     # "time ON/OFF/EMERGENCY STOP"
    locos: List[dict] = field(default_factory=list)       # address, name, events, speed_changes, functions, rostered
    turnouts: List[dict] = field(default_factory=list)    # address, commands, throws
    alert_total: int = 0
    alert_by_severity: Dict[str, int] = field(default_factory=dict)
    alert_by_category: Dict[str, int] = field(default_factory=dict)
    top_alerts: List[dict] = field(default_factory=list)
    sensors: List[dict] = field(default_factory=list)        # name, changes, occupied
    transponding: List[dict] = field(default_factory=list)   # address, name, entries, zones
    unrostered: List[str] = field(default_factory=list)
    roster_used: bool = False
    notes: List[str] = field(default_factory=list)

    def has_data(self) -> bool:
        return bool(self.packet_count or self.alert_total)


def _addr_int(a: str) -> Optional[int]:
    m = re.fullmatch(r"\s*(\d+)\s*", a or "")
    return int(m.group(1)) if m else None


_SLOT_DATA = re.compile(r"Slot\s+(\d+)\s+Data:\s*Loco\s+(\d+)", re.I)
_SLOT_ADDR = re.compile(r"S(\d+)")
SYSTEM_ADDR = {"127"}              # DCS52 clock / maintenance slot: not a real locomotive


def _num_key(a: str):
    return (0, int(a)) if a.isdigit() else (1, a)


_TRANSPOND = re.compile(r"Loco\s+(\d+)\s+(ENTERED|EXITED)\s+Zone\s+(\d+)", re.I)
_SWITCH_ADDR = re.compile(r"(?:Turnout\s*/\s*OpSw|Turnout|Switch|SW)\s*#?\s*(\d+)", re.I)


def build_digest(events: List[dict], alerts: List[dict], roster=None, source: str = "",
                 include_roster: bool = True, top_n: int = 8) -> SessionDigest:
    d = SessionDigest(source=source, roster_used=bool(include_roster and roster is not None and roster.count))
    d.packet_count = len(events)
    if events:
        d.first_time, d.last_time = events[0]["timestamp"], events[-1]["timestamp"]
    d.layers = dict(Counter(e["layer"] for e in events))
    d.types = dict(Counter(e["event_type"] for e in events))
    d.error_count = d.types.get("ERROR", 0)

    # Speed and function events are labelled by slot ("S21") until the loco address is known; learn the
    # slot -> address mapping from the slot-data events so those rows are credited to the right loco.
    slot_map: Dict[str, str] = {}
    for e in events:
        m = _SLOT_DATA.search(e["summary"])
        if m and int(m.group(1)) < 120 and m.group(2) != "0":
            slot_map[m.group(1)] = m.group(2)

    def loco_key(a: str) -> Optional[str]:
        n = _addr_int(a)
        if n is not None:
            return None if n == 0 or str(n) in SYSTEM_ADDR else str(n)
        m = _SLOT_ADDR.fullmatch((a or "").strip())
        if m:
            return slot_map.get(m.group(1)) or f"S{m.group(1)}"
        return None

    loco: Dict[str, dict] = defaultdict(lambda: {"events": 0, "speed_changes": 0, "functions": 0})
    sw: Dict[str, dict] = defaultdict(lambda: {"commands": 0, "throws": 0})
    sens: Dict[str, dict] = defaultdict(lambda: {"changes": 0, "occupied": 0})
    tp: Dict[str, dict] = defaultdict(lambda: {"entries": 0, "zones": set()})
    for e in events:
        t, a, s = e["event_type"], e["address"], e["summary"]
        if t == "SENSOR":
            sens[a]["changes"] += 1
            if "HI" in s.upper():
                sens[a]["occupied"] += 1
        elif t == "TRANSPOND":
            m = _TRANSPOND.search(s)
            if m and m.group(2).upper() == "ENTERED":
                tp[m.group(1)]["entries"] += 1
                tp[m.group(1)]["zones"].add(int(m.group(3)))
        if t == "POWER":
            up = s.upper()
            d.power_events.append(f"{e['timestamp']} {'ON' if 'ON' in up and 'OFF' not in up else 'OFF'}")
        elif t == "ALERT" and "EMERGENCY" in s.upper():
            d.power_events.append(f"{e['timestamp']} EMERGENCY STOP")
        if t == "SWITCH":
            m = _SWITCH_ADDR.search(s) or re.search(r"(\d+)", a or "")
            key = m.group(1) if m else (a or "?")
            sw[key]["commands"] += 1
            if "THROWN" in s.upper():
                sw[key]["throws"] += 1
        elif t in ("SPEED", "FUNC", "SLOT") and loco_key(a):
            r = loco[loco_key(a)]
            r["events"] += 1
            if t == "SPEED":
                r["speed_changes"] += 1
            elif t == "FUNC":
                r["functions"] += 1

    use_roster = d.roster_used
    rows = []
    for addr, r in loco.items():
        name = roster.name_for(addr, "") if use_roster and addr.isdigit() else ""
        rows.append({"address": addr, "name": name, "rostered": bool(name), **r})
    rows.sort(key=lambda r: (-r["events"], _num_key(r["address"])))
    d.locos = rows[:top_n * 2]
    if use_roster:
        d.unrostered = sorted((r["address"] for r in rows if not r["rostered"] and r["address"].isdigit()), key=int)
    d.sensors = sorted(({"name": k, **v} for k, v in sens.items()),
                       key=lambda r: (-r["occupied"], r["name"]))[:top_n * 2]
    d.transponding = sorted(({"address": k, "name": (roster.name_for(k, "") if use_roster else ""),
                              "entries": v["entries"], "zones": sorted(v["zones"])} for k, v in tp.items()),
                            key=lambda r: (-r["entries"], _num_key(r["address"])))[:top_n * 2]
    d.turnouts = sorted(({"address": k, **v} for k, v in sw.items()),
                        key=lambda r: (-r["commands"], int(r["address"]) if r["address"].isdigit() else 0))[:top_n * 2]

    new_alerts = [a for a in alerts if a["new"]] or alerts
    d.alert_total = sum(max(1, a["count"]) for a in new_alerts)
    sev = Counter(a["severity"] for a in new_alerts)
    d.alert_by_severity = {s: sev[s] for s in ("critical", "warning", "info") if sev.get(s)}
    d.alert_by_category = dict(Counter(a["category"] for a in new_alerts))
    ranked = sorted(new_alerts, key=lambda a: (-SEV_RANK.get(a["severity"], 0), -a["count"], a["stamp"]))
    d.top_alerts = ranked[:top_n * 2]

    if d.error_count:
        d.notes.append(f"{d.error_count} LocoNet frames failed decoding (bad checksum or truncated).")
    if not events:
        d.notes.append("No packet events were loaded; only alerts are available.")
    if events and not alerts:
        d.notes.append("No alert history was loaded; alerts shown in the stream (type ALERT/ERROR) are all there is.")
    return d


def digest_text(d: SessionDigest, include_roster: bool = True) -> str:
    """Plain-text digest used on screen and inside the prompt."""
    L: List[str] = []
    L.append(f"SESSION DIGEST ({d.source or 'unnamed source'})")
    if d.packet_count:
        L.append(f"Packets: {d.packet_count}   Time range: {d.first_time} to {d.last_time} (time of day only)")
        L.append("Layers: " + ", ".join(f"{k}={v}" for k, v in sorted(d.layers.items())))
        top_types = sorted(d.types.items(), key=lambda kv: -kv[1])[:8]
        L.append("Event types: " + ", ".join(f"{k}={v}" for k, v in top_types))
    L.append(f"Alerts: {d.alert_total}" + (
        "  (" + ", ".join(f"{k}={v}" for k, v in d.alert_by_severity.items()) + ")" if d.alert_by_severity else ""))
    if d.alert_by_category:
        L.append("Alert categories: " + ", ".join(f"{k}={v}" for k, v in
                                                   sorted(d.alert_by_category.items(), key=lambda kv: -kv[1])))
    if d.top_alerts:
        L.append("Most important alerts:")
        for a in d.top_alerts[:10]:
            x = f" x{a['count']}" if a["count"] > 1 else ""
            L.append(f"  [{a['severity']}] {a['stamp']} {a['category']}: {a['message']}{x}")
    L.append("Track power events: " + (", ".join(d.power_events[:12]) + (" ..." if len(d.power_events) > 12 else "")
                                      if d.power_events else "none seen"))
    if d.locos:
        L.append("Busiest locomotives (address, name, events, speed changes, function changes):")
        for r in d.locos[:10]:
            nm = r["name"] if (include_roster and r["name"]) else ("(not in roster)" if d.roster_used else "")
            L.append(f"  {r['address']} {nm} - {r['events']} events, {r['speed_changes']} speed, {r['functions']} func")
    if d.turnouts:
        L.append("Turnout commands (address: commands, thrown):")
        L.append("  " + "; ".join(f"{r['address']}: {r['commands']}, {r['throws']} thrown" for r in d.turnouts[:12]))
    if d.sensors:
        L.append("Occupancy sensors (times reported occupied): "
                 + "; ".join(f"{r['name']}: {r['occupied']}" for r in d.sensors[:12]))
    if d.transponding:
        L.append("Transponding (loco: zone entries, zones seen):")
        for r in d.transponding[:10]:
            nm = r["name"] if (include_roster and r["name"]) else ""
            L.append(f"  {r['address']} {nm} - {r['entries']} entries, zones {', '.join(map(str, r['zones']))}")
    if d.unrostered:
        L.append("Addresses seen but not in the JMRI roster: " + ", ".join(d.unrostered[:15])
                 + (" (address 3 is the decoder factory default)" if "3" in d.unrostered else ""))
    for n in d.notes:
        L.append("Note: " + n)
    return "\n".join(L)


# ----------------------------------------------------------------------------- question + prompt
def alert_context_rows(events: List[dict], alerts: List[dict], only_nums: Optional[set] = None) -> List[int]:
    """Indexes of event rows that explain the alerts: for an alert about one address (ref 'loco:4014') the events
    of that address in the 30 s before and 10 s after it; for an alert with no address, every event in that window."""
    idx: set = set()
    times = [_secs(e["timestamp"]) for e in events]
    for a in alerts:
        t0, t1 = _secs(a.get("stamp", "")), _secs(a.get("last", "") or a.get("stamp", ""))
        if t0 is None:
            continue
        t1 = t1 if t1 is not None else t0
        m = re.search(r"(\d+)\s*$", a.get("ref", "") or "")
        num = m.group(1) if m else ""
        if only_nums is not None and num not in only_nums:
            continue
        lo, hi = t0 - _CTX_BEFORE_S, t1 + _CTX_AFTER_S
        for i, (e, t) in enumerate(zip(events, times)):
            if t is None or not (lo <= t <= hi):
                continue
            if not num or e["address"] == num or re.search(rf"\b{num}\b", e["summary"]) \
                    or e["event_type"] in ("POWER", "ERROR", "ALERT"):
                idx.add(i)
    return sorted(idx)


def select_rows(events: List[dict], question: str, max_rows: int = 150,
                alerts: Optional[List[dict]] = None) -> List[dict]:
    """Pick the event rows most relevant to the question: addresses, slots or turnout numbers mentioned in it.
    Without a specific number, returns alert / error / power rows. When the alerts are given, the events around
    each alert (see alert_context_rows) are added, so the AI sees what led up to it."""
    nums = set(re.findall(r"\b\d{1,4}\b", question or ""))
    keep: List[dict] = []
    if nums:
        for e in events:
            if e["address"] in nums or any(re.search(rf"\b{n}\b", e["summary"]) for n in nums):
                keep.append(e)
    important = [e for e in events if e["is_alert"] or e["event_type"] in ("ERROR", "ALERT", "POWER")]
    rows = keep if keep else important
    if alerts:
        pool = [a for a in alerts if a.get("new", True)] or alerts
        extra = alert_context_rows(events, pool, nums if keep else None)
        if extra:
            have = {id(r) for r in rows}
            order = {id(e): i for i, e in enumerate(events)}
            rows = sorted(rows + [events[i] for i in extra if id(events[i]) not in have], key=lambda e: order[id(e)])
    if len(rows) > max_rows:
        head = max_rows // 2
        rows = rows[:head] + rows[-(max_rows - head):]
    return rows


MERGE_GAP_S = 10.0     # identical events closer together than this are folded into one line


def merge_repeats(rows: List[dict]) -> List[dict]:
    """Fold repeats of the same event (same type, address and text) into one entry: the first occurrence is kept and the
    count and last time are noted. Repeats may have other events between them (two locos each repeating a speed every
    second), as long as each repeat follows the previous one within MERGE_GAP_S seconds. Rows whose time cannot be read
    are folded only when they directly follow each other. Order is by first occurrence, so the story stays in time order."""
    out: List[dict] = []
    open_groups: Dict[tuple, dict] = {}
    for e in rows:
        key = (e["event_type"], e["address"], e["summary"])
        s = _secs(e["timestamp"])
        g = open_groups.get(key)
        if g is not None:
            if s is not None and g["last_s"] is not None:
                near = 0 <= s - g["last_s"] <= MERGE_GAP_S
            else:
                near = out[-1] is g
            if near:
                g["reps"] += 1
                g["last"], g["last_s"] = e["timestamp"], s
                continue
        g = {"row": e, "reps": 1, "last": e["timestamp"], "last_s": s}
        open_groups[key] = g
        out.append(g)
    return out


def format_rows(rows: List[dict], roster=None, include_roster: bool = True) -> str:
    """One line per distinct event. A repeated event (a speed sent again every second, say) is shown once with a repeat
    count and the time of the last one; see merge_repeats."""
    lines: List[str] = []
    for g in merge_repeats(rows):
        e = g["row"]
        nm = ""
        if include_roster and roster is not None and roster.count and _addr_int(e["address"]):
            nm = roster.name_for(e["address"], "")
        line = f"{e['timestamp']} {e['event_type']} {e['address']}{' (' + nm + ')' if nm else ''}: {e['summary']}"
        if g["reps"] > 1:
            line += f"  [x{g['reps']}, repeated until {g['last']}]"
        lines.append(line)
    return "\n".join(lines)


def build_data_text(digest: SessionDigest, events: List[dict], question: str, roster=None,
                    include_roster: bool = True, max_rows: int = 150, alerts: Optional[List[dict]] = None) -> Tuple[str, int]:
    """The data part of a prompt (digest, relevant event rows, question) without the rules. Returns (text, row count).
    Scrubbed of IPs, paths, Wi-Fi names and keys."""
    q = (question or "").strip() or QUICK_PROMPTS["Summarize this session"]
    rows = select_rows(events, q, max_rows, alerts)
    parts = [digest_text(digest, include_roster), ""]
    if rows:
        what = "power/error rows and the events around each alert" if alerts else "power/error rows"
        parts += [f"RELEVANT EVENT ROWS ({len(rows)} shown, oldest first; {what}; repeats of the same event within "
                  f"{int(MERGE_GAP_S)} seconds are merged into one line with a count):",
                  format_rows(rows, roster, include_roster), ""]
    parts += ["QUESTION:", q]
    return scrub("\n".join(parts)), len(rows)


def build_prompt(digest: SessionDigest, events: List[dict], question: str, roster=None,
                 include_roster: bool = True, max_rows: int = 150, alerts: Optional[List[dict]] = None) -> str:
    """The text to paste into Gemini: the rules, then the data and question. Scrubbed of IPs, paths, Wi-Fi names and keys."""
    data, _ = build_data_text(digest, events, question, roster, include_roster, max_rows, alerts)
    return scrub(PREAMBLE + "\n\n" + data)
