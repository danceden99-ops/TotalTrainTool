"""Word report built from the local (non-AI) analysis: facts, tables and samples of the interesting events.

Everything here runs on this PC from the digest, events and alerts the Analysis page already holds. Nothing is
sent anywhere. Text is passed through the same scrub as the Gemini prompt (IP addresses, paths, Wi-Fi names, keys).
"""
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

import ai_digest as ad
from docx_writer import Doc, SEV_FILL

MAX_ALERT_ROWS = 40          # alerts listed in the alert table
MAX_DETAIL_ALERTS = 10       # alerts that get their own "what happened around it" table
MAX_CONTEXT_ROWS = 30        # event rows shown per alert
MAX_NOTABLE_ROWS = 40        # power / error rows in the notable-events sample
_DATE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_FILE_DATE = re.compile(r"_(20\d{2})(\d{2})(\d{2})_")


def _s(text) -> str:
    return ad.scrub(str(text if text is not None else ""))


def collected_dates(d: ad.SessionDigest, alerts: List[dict]) -> List[str]:
    found = set()
    for a in alerts:
        for m in _DATE.finditer(f"{a.get('stamp', '')} {a.get('last', '')}"):
            found.add("-".join(m.groups()))
    for m in _FILE_DATE.finditer(d.source or ""):
        found.add("-".join(m.groups()))
    return sorted(found)


def _name(roster, addr: str, use: bool) -> str:
    if use and roster is not None and getattr(roster, "count", 0) and str(addr).isdigit():
        return roster.name_for(str(addr), "") or ""
    return ""


def compact(rows: List[dict], roster=None, use_roster: bool = True) -> List[List[str]]:
    """[time, type, address, what happened] rows; a run of identical consecutive events is shown once with a count."""
    out: List[List[str]] = []
    prev, reps = None, 0
    for e in rows:
        key = (e["event_type"], e["address"], e["summary"])
        if key == prev:
            reps += 1
            out[-1][3] = f"{_s(e['summary'])}  (x{reps}, repeated until {e['timestamp']})"
            continue
        nm = _name(roster, e["address"], use_roster)
        out.append([e["timestamp"], e["event_type"], _s(e["address"]) + (f" ({nm})" if nm else ""), _s(e["summary"])])
        prev, reps = key, 1
    return out


def findings(d: ad.SessionDigest, alerts: List[dict]) -> List[str]:
    """Plain-English headline facts, the same material as the on-screen digest."""
    f: List[str] = []
    if d.packet_count:
        f.append(f"**{d.packet_count:,} events** were analyzed, from **{d.first_time}** to **{d.last_time}** "
                 "(time of day).")
    else:
        f.append("**No packet events** were loaded; this report is based on alerts only.")
    if d.alert_total:
        sev = ", ".join(f"{v} {k}" for k, v in d.alert_by_severity.items())
        cats = ", ".join(f"{k} ({v})" for k, v in sorted(d.alert_by_category.items(), key=lambda kv: -kv[1]))
        f.append(f"**{d.alert_total} alert(s)** were raised" + (f": {sev}" if sev else "") + ".")
        if cats:
            f.append(f"Alert categories: {cats}.")
        worst = [a for a in d.top_alerts if a["severity"] in ("critical", "warning")][:5]
        for a in worst:
            f.append(f"**{a['severity'].title()}** at {a['stamp']} ({a['category']}): {_s(a['message'])}")
    else:
        f.append("**No alerts** were raised.")
    if d.power_events:
        on = sum(1 for p in d.power_events if p.endswith("ON"))
        off = sum(1 for p in d.power_events if p.endswith("OFF"))
        es = sum(1 for p in d.power_events if "EMERGENCY" in p)
        f.append(f"Track power events: {on} ON, {off} OFF, {es} emergency stop (first: {d.power_events[0]}).")
    if d.locos:
        top = d.locos[0]
        nm = f" ({top['name']})" if top.get("name") else ""
        f.append(f"**{len(d.locos)} loco(s)** appear in the data; the busiest is **{top['address']}**{nm} with "
                 f"{top['events']} events, {top['speed_changes']} speed changes and {top['functions']} function changes.")
    if d.unrostered:
        f.append("Locos not in the JMRI roster: " + ", ".join(d.unrostered[:15]) + ".")
    if d.turnouts:
        t = d.turnouts[0]
        f.append(f"Busiest turnout: **{t['address']}** with {t['commands']} commands ({t['throws']} throws).")
    if d.sensors:
        s = d.sensors[0]
        f.append(f"Most-occupied sensor: **{s['name']}** (occupied {s['occupied']} time(s), {s['changes']} state changes).")
    if d.transponding:
        t = d.transponding[0]
        f.append(f"Transponding: loco **{t['address']}** entered zones {', '.join(map(str, t['zones']))} "
                 f"({t['entries']} entries).")
    if d.error_count:
        f.append(f"**{d.error_count} LocoNet frame(s) failed decoding** (bad checksum or truncated).")
    f.extend(d.notes)
    return f


def _context_clues(rows: List[dict]) -> str:
    """Summarize concrete clues observed in the events surrounding an alert."""
    if not rows:
        return ""
    clues: List[str] = []
    estops = [r for r in rows if "Speed -> E-STOP" in r.get("summary", "")]
    if estops:
        clues.append(f"E-STOP seen at {estops[0]['timestamp']}")
    commons = [r for r in rows if "[Common," in r.get("summary", "")]
    if commons:
        clues.append(f"slot released to Common at {commons[0]['timestamp']}")
    reconnects = [r for r in rows if r.get("event_type") == "WITHROTTLE" and r.get("summary", "").startswith("VN")]
    if reconnects:
        clues.append(f"WiThrottle (re)connected at {reconnects[0]['timestamp']}")
    steals = [r for r in rows if "STEAL" in r.get("summary", "")]
    if steals:
        clues.append(f"NULL move / steal at {steals[0]['timestamp']}")
    moving = [r for r in rows if r.get("event_type") == "SPEED" and "Speed -> Step " in r.get("summary", "")]
    if moving:
        clues.append(f"loco ran at speed steps ({len(moving)} command(s))")
    return "; ".join(clues[:3])


def alert_guidance(alert: dict, context_rows: List[dict], d: ad.SessionDigest) -> Tuple[str, str, str]:
    """Return (likely_cause, suggested_fix, observed_clue) grounded in the alert and surrounding events."""
    cat = (alert.get("category") or "").lower()
    key = (alert.get("key") or "").lower()
    msg = alert.get("message") or ""
    msg_l = msg.lower()
    clue = _context_clues(context_rows)

    if cat == "roster" and ("cv29" in key or "cv29" in msg_l):
        cause = ("The JMRI roster's saved CV29 speed-step bit disagrees with the speed-step mode on the DCS52 slot. "
                 "This commonly happens when a decoder was programmed without reading CV29 back into DecoderPro.")
        if any(r.get("event_type") == "SPEED" and "Speed -> Step " in r.get("summary", "") for r in context_rows):
            cause += " Surrounding events show the loco running on speed steps, so the roster CV29 value may simply be stale."
        fix = ("In JMRI DecoderPro, read CV29 on the programming track (or enable 28/128-step mode in the Basic pane and save). "
               "If the loco actually runs erratically or its lights flicker with speed steps, match the DCS52 slot's speed-step mode to the decoder.")
        return cause, fix, clue

    if cat == "roster" and ("unknown" in key or "not in the jmri roster" in msg_l):
        if "address 3 " in msg_l or "unknown:3" in key:
            cause = "Address 3 is the factory-default DCC address for a new or reset decoder."
            fix = "Program the locomotive's road address on the programming track and add it to your JMRI roster."
        else:
            cause = "A throttle selected a DCC address that is not in the loaded JMRI roster (a visiting/new loco or a mistyped address)."
            fix = "Add the locomotive to your JMRI DecoderPro roster if it belongs on the layout, or verify the address entered on the throttle."
        return cause, fix, clue

    if cat == "slots":
        if "slotmax" in key or "slotmax" in msg_l or "refused" in msg_l:
            cause = "All 20 DCS52 locomotive slots are occupied, so the command station refused a new locomotive request."
            fix = "Dispatch/release unused locomotives on your throttles or clear idle slots in JMRI's LocoNet Slot Monitor."
        elif "recovered" in key or "back to" in msg_l:
            cause = "Slot usage dropped back below the warning threshold after slots were released."
            fix = "No action needed; keep releasing unused locos when finished."
        else:
            cause = "Active, common, and idle slots on the DCS52 are nearing the 20-slot limit."
            fix = "Release unused locomotives from throttles or JMRI Slot Monitor before acquiring more trains."
        return cause, fix, clue

    if cat == "steal":
        cause = ("A throttle performed a NULL move (re-acquire) on a slot already tracked as In-Use, meaning two throttles "
                 "or a reconnecting WiThrottle client claimed the same locomotive.")
        fix = ("Release the locomotive from one throttle before acquiring it on another; if using an iPad/phone WiThrottle app, "
               "avoid switching into Settings while holding active locomotives.")
        return cause, fix, clue

    if cat == "speedstep":
        cause = "A throttle or command station changed the slot's speed-step mode (14/28/128) while the locomotive was in use."
        fix = "Confirm the decoder's CV29 speed-step setting (usually 28/128) and avoid status-editing the slot mid-run."
        return cause, fix, clue

    if cat == "consist":
        cause = "A slot was linked, unlinked, or re-linked to a different consist master on LocoNet."
        fix = "Break/clear the consist cleanly on the throttle or command station before assigning the locomotive to a new consist."
        return cause, fix, clue

    if cat == "occupancy":
        cause = "A block occupancy sensor changed state without a recent throttle speed command or matching transponding report."
        fix = "Check for unpowered/resistor-equipped rolling stock, dirty wheels/track bounce, or sensor/transponding wiring."
        return cause, fix, clue

    if cat == "transponding":
        cause = "A transponding locomotive left or cleared a detection zone without appearing in another zone within the timeout."
        fix = "Check rail/wheel cleanliness, decoder CV61 transponding enable, and RX4/BXP88 zone wiring."
        return cause, fix, clue

    if cat == "network":
        if "rejected" in key or "cap:" in key:
            cause = "The LNWI Wi-Fi interface is at or near its 4-device client limit (this PC counts as 1 device)."
            fix = "Disconnect an unused phone/tablet from the LNWI Wi-Fi, or monitor via JMRI's WiThrottle server instead."
        else:
            cause = "The Layer 3 WiThrottle connection encountered a socket error or unexpected disconnect."
            fix = "Verify JMRI's WiThrottle server (or LNWI Wi-Fi) is running and reachable on the configured host and port."
        return cause, fix, clue

    if cat == "sync":
        cause = "A track power or turnout state change on one layer (LocoNet or WiThrottle) did not appear on the other within the timeout."
        fix = "Check JMRI/Wi-Fi link stability and confirm JMRI WiThrottle preferences allow broadcasting power/turnout updates."
        return cause, fix, clue

    return (
        "Raised by passive monitoring for this category; see the surrounding events for timing and affected address.",
        "Review the surrounding LocoNet/WiThrottle messages and check JMRI or command-station state if it repeats.",
        clue,
    )


def summary_guidance(d: ad.SessionDigest, alerts: List[dict], events: List[dict]) -> List[str]:
    """Concise per-issue root-cause and fix bullets across all alerts and session patterns."""
    bullets: List[str] = []
    seen_groups = set()
    for a in sorted(alerts, key=lambda x: (-ad.SEV_RANK.get(x.get("severity", "info"), 0), x.get("stamp", ""))):
        cat = (a.get("category") or "").lower()
        key = (a.get("key") or "").lower()
        if cat == "roster" and "cv29" in key:
            grp = "roster:cv29"
        elif cat == "roster" and "unknown" in key:
            grp = "roster:unknown"
        elif cat == "slots" and "recovered" in key:
            continue
        elif cat == "slots":
            grp = "slots"
        else:
            grp = f"{cat}:{key.split(':')[0]}"
        if grp in seen_groups:
            continue
        seen_groups.add(grp)
        ctx = [events[i] for i in ad.alert_context_rows(events, [a])] if events else []
        cause, fix, _ = alert_guidance(a, ctx, d)
        bullets.append(f"**{a.get('category', 'alert').title()} ({a.get('severity', 'info')}):** {cause} **Fix:** {fix}")

    if d.error_count:
        bullets.append(
            f"**Decode errors ({d.error_count}):** Corrupted or truncated LocoNet frames usually point to electrical noise, "
            "a loose LocoNet RJ12 cable/splitter, or USB-serial drops. **Fix:** Check LocoNet cables and USB power-saving settings."
        )
    estops = sum(1 for e in events if "Speed -> E-STOP" in e.get("summary", ""))
    reconnects = sum(1 for e in events if e.get("event_type") == "WITHROTTLE" and e.get("summary", "").startswith("VN"))
    if estops and reconnects:
        bullets.append(
            f"**WiThrottle reconnects & E-STOPs ({estops} E-STOP(s), {reconnects} WiThrottle greeting(s)):** "
            "When a WiThrottle app (such as on an iPad) opens Settings or loses its connection, JMRI's **Use eStop** setting "
            "automatically sends E-STOP to that throttle's locomotives. **Fix:** Uncheck *Use eStop* (or increase *eStop delay*) in "
            "JMRI Preferences -> WiThrottle, and avoid opening WiThrottle Settings while trains are running."
        )
    return bullets


def build_report(d: ad.SessionDigest, events: List[dict], alerts: List[dict], roster=None,
                 include_roster: bool = True, version: str = "", generated: Optional[datetime] = None) -> Doc:
    generated = generated or datetime.now()
    use_roster = bool(include_roster and roster is not None and getattr(roster, "count", 0))
    new_alerts = [a for a in alerts if a.get("new", True)] or alerts
    new_alerts = sorted(new_alerts, key=lambda a: a.get("stamp", ""))
    dates = collected_dates(d, alerts)

    doc = Doc("TotalTrainTool Analysis Report", f"TotalTrainTool {version}".strip() + " analysis report")
    doc.title_block("Analysis Report", "TotalTrainTool passive DCC / LocoNet monitor")

    # ---- 1. about the data
    doc.heading("1. About this data")
    rng = f"{d.first_time} to {d.last_time} (time of day only)" if d.packet_count else "no events loaded"
    doc.kv_table([
        ["Report created", generated.strftime("%A, %B %d, %Y at %I:%M %p").replace(" 0", " ")],
        ["Data collected on", ", ".join(dates) if dates else "date not recorded in the data (events carry time of day only)"],
        ["Time range", rng],
        ["Data source", _s(d.source) or "unnamed"],
        ["Events analyzed", f"{d.packet_count:,}"],
        ["Alerts", f"{d.alert_total}"],
        ["Roster names", "included" if use_roster else "not included"],
        ["Program version", version or "unknown"],
    ])

    # ---- 2. summary
    doc.heading("2. Summary of findings")
    doc.bullets(findings(d, alerts))
    guide = summary_guidance(d, new_alerts, events)
    if guide:
        doc.heading("Likely causes & suggested fixes", 2)
        doc.bullets(guide)

    # ---- 3. alerts
    doc.heading("3. Alerts")
    if new_alerts:
        shown = new_alerts[:MAX_ALERT_ROWS]
        doc.table(["First seen", "Severity", "Category", "Message", "Ref", "Count"],
                  [[_s(a.get("stamp", "")), a["severity"], a["category"], _s(a["message"]), _s(a.get("ref", "")),
                    str(a["count"])] for a in shown],
                  widths=[1500, 800, 1350, 4200, 1150, 750],
                  fills=[SEV_FILL.get(a["severity"]) for a in shown])
        if len(new_alerts) > len(shown):
            doc.para(f"{len(new_alerts) - len(shown)} more alert(s) are in the log files and not listed here.",
                     italic_note=True)
    else:
        doc.para("No alerts in this data.")

    # ---- 4. activity tables
    doc.heading("4. Activity")
    if d.locos:
        doc.heading("Locomotives", 2)
        doc.table(["Address", "Name", "Events", "Speed changes", "Function changes"],
                  [[l["address"], l.get("name") or "-", str(l["events"]), str(l["speed_changes"]), str(l["functions"])]
                   for l in d.locos], widths=[1100, 3200, 1200, 1500, 1700])
    if d.turnouts:
        doc.heading("Turnouts", 2)
        doc.table(["Turnout", "Commands", "Throws"], [[t["address"], str(t["commands"]), str(t["throws"])]
                                                      for t in d.turnouts], widths=[2000, 2000, 2000])
    if d.sensors:
        doc.heading("Occupancy sensors", 2)
        doc.table(["Sensor", "Times occupied", "State changes"],
                  [[s["name"], str(s["occupied"]), str(s["changes"])] for s in d.sensors], widths=[2000, 2000, 2000])
    if d.transponding:
        doc.heading("Transponding", 2)
        doc.table(["Loco", "Name", "Zone entries", "Zones seen"],
                  [[t["address"], t.get("name") or "-", str(t["entries"]), ", ".join(map(str, t["zones"]))]
                   for t in d.transponding], widths=[1200, 3000, 1500, 2500])
    if d.types:
        doc.heading("Event types", 2)
        doc.table(["Type", "Count"], [[k, f"{v:,}"] for k, v in sorted(d.types.items(), key=lambda kv: -kv[1])],
                  widths=[3000, 1500])
    if not (d.locos or d.turnouts or d.sensors or d.transponding or d.types):
        doc.para("No activity data was loaded.")

    # ---- 5. samples
    doc.heading("5. Samples of the relevant data")
    doc.para("These are the interesting parts of the log, not the whole log: the events around each alert, then "
             "power and error events. Runs of identical events are merged into one line with a repeat count.",
             italic_note=True)
    wanted = [a for a in sorted(new_alerts, key=lambda a: (-ad.SEV_RANK.get(a["severity"], 0), a.get("stamp", "")))
              if a["severity"] in ("critical", "warning")] or list(new_alerts)
    wanted = sorted(wanted[:MAX_DETAIL_ALERTS], key=lambda a: a.get("stamp", ""))
    for n, a in enumerate(wanted, 1):
        doc.heading(f"5.{n}  {a['category'].title()} alert at {_s(a.get('stamp', ''))}", 2)
        doc.para(f"**{a['severity'].title()}:** {_s(a['message'])}")
        idx = ad.alert_context_rows(events, [a])
        rows = [events[i] for i in idx]
        cause, fix, clue = alert_guidance(a, rows, d)
        doc.para(f"**Likely cause:** {_s(cause)}")
        doc.para(f"**Suggested fix:** {_s(fix)}")
        if clue:
            doc.para(f"**Observed in surrounding events:** {_s(clue)}", italic_note=True)
        if len(rows) > MAX_CONTEXT_ROWS * 3:
            rows = rows[:MAX_CONTEXT_ROWS] + rows[-MAX_CONTEXT_ROWS:]
        lines = compact(rows, roster, use_roster)[:MAX_CONTEXT_ROWS]
        if lines:
            doc.para(f"Events from {int(ad._CTX_BEFORE_S)} s before to {int(ad._CTX_AFTER_S)} s after the alert"
                     + (f", for {a['ref'].split(':')[-1]}" if a.get("ref") else "") + ":", italic_note=True)
            doc.table(["Time", "Type", "Address", "What happened"], lines, widths=[1300, 1100, 1500, 6000],
                      mono_cols=(0,), size=17)
        else:
            doc.para("No matching events in the loaded data for this alert (the alert may come from a different "
                     "log file than the events).", italic_note=True)
    notable = [e for e in events if e["is_alert"] or e["event_type"] in ("ERROR", "ALERT", "POWER")]
    if notable:
        doc.heading("Power, error and alert events", 2)
        shown = notable[:MAX_NOTABLE_ROWS // 2] + notable[-(MAX_NOTABLE_ROWS // 2):] \
            if len(notable) > MAX_NOTABLE_ROWS else notable
        doc.table(["Time", "Type", "Address", "What happened"], compact(shown, roster, use_roster),
                  widths=[1300, 1100, 1500, 6000], mono_cols=(0,), size=17)
        if len(notable) > len(shown):
            doc.para(f"{len(notable)} such events in all; the first and last {len(shown) // 2} are shown.",
                     italic_note=True)

    # ---- 6. notes
    doc.heading("6. Notes")
    doc.bullets([
        "This report was produced on this PC by TotalTrainTool's local analysis. No AI was used and nothing was sent anywhere.",
        "TotalTrainTool is passive and read-only: it listens to the layout and never sends commands.",
        "Event times are the time of day only; the date comes from the alert history or the log file names.",
        "IP addresses, Wi-Fi names, file paths and keys are removed from the text in this report.",
    ])
    return doc


def write_report(path: Path, d, events, alerts, roster=None, include_roster: bool = True, version: str = "") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    build_report(d, events, alerts, roster, include_roster, version).save(path)
    return path


# ----------------------------------------------------------------------------- on-screen version (same material, shorter)
SCREEN_ALERT_ROWS = 15
SCREEN_DETAIL_ALERTS = 3
SCREEN_CONTEXT_ROWS = 12
SCREEN_NOTABLE_ROWS = 20


def _cell(text) -> str:
    return _s(text).replace("|", "/").replace("\n", " ")


def _md_table(headers: List[str], rows: List[List[str]]) -> List[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(" --- " for _ in headers) + "|"]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    return out + [""]


def screen_markdown(d: ad.SessionDigest, events: List[dict], alerts: List[dict], roster=None,
                    include_roster: bool = True) -> str:
    """The local analysis for viewing on screen: the same facts as the Word report, with fewer rows. Local only, no AI.
    Scrubbed of IP addresses, paths, Wi-Fi names and keys."""
    use_roster = bool(include_roster and roster is not None and getattr(roster, "count", 0))
    new_alerts = sorted([a for a in alerts if a.get("new", True)] or alerts, key=lambda a: a.get("stamp", ""))
    dates = collected_dates(d, alerts)
    out: List[str] = ["### Local analysis (on screen)", "",
                      f"Data source: {_s(d.source) or 'unnamed'}. Collected on: "
                      f"{', '.join(dates) if dates else 'date not recorded (events carry time of day only)'}. "
                      f"Roster names {'included' if use_roster else 'not included'}.", "",
                      "#### Summary of findings", ""]
    out += [f"- {f}" for f in findings(d, alerts)] + [""]
    guide = summary_guidance(d, new_alerts, events)
    if guide:
        out += ["#### Likely causes & suggested fixes", ""] + [f"- {g}" for g in guide] + [""]

    out += ["#### Alerts", ""]
    if new_alerts:
        shown = new_alerts[:SCREEN_ALERT_ROWS]
        out += _md_table(["First seen", "Severity", "Category", "Message", "Count"],
                         [[a.get("stamp", ""), a["severity"], a["category"], a["message"], str(a["count"])] for a in shown])
        if len(new_alerts) > len(shown):
            out += [f"_{len(new_alerts) - len(shown)} more alert(s) are in the Word report and the log files._", ""]
    else:
        out += ["No alerts in this data.", ""]

    out += ["#### Activity", ""]
    if d.locos:
        out += _md_table(["Loco", "Name", "Events", "Speed changes", "Function changes"],
                         [[l["address"], l.get("name") or "-", str(l["events"]), str(l["speed_changes"]),
                           str(l["functions"])] for l in d.locos[:12]])
    if d.turnouts:
        out += _md_table(["Turnout", "Commands", "Throws"],
                         [[t["address"], str(t["commands"]), str(t["throws"])] for t in d.turnouts[:12]])
    if d.sensors:
        out += _md_table(["Sensor", "Times occupied", "State changes"],
                         [[s["name"], str(s["occupied"]), str(s["changes"])] for s in d.sensors[:12]])
    if d.types:
        out += _md_table(["Event type", "Count"], [[k, f"{v:,}"] for k, v in
                                                  sorted(d.types.items(), key=lambda kv: -kv[1])[:10]])
    if not (d.locos or d.turnouts or d.sensors or d.types):
        out += ["No activity data was loaded.", ""]

    wanted = [a for a in sorted(new_alerts, key=lambda a: (-ad.SEV_RANK.get(a["severity"], 0), a.get("stamp", "")))
              if a["severity"] in ("critical", "warning")] or list(new_alerts)
    wanted = sorted(wanted[:SCREEN_DETAIL_ALERTS], key=lambda a: a.get("stamp", ""))
    if wanted:
        out += ["#### Around the most important alerts", ""]
    for a in wanted:
        out += [f"**{a['severity'].title()} {a['category']} alert at {_s(a.get('stamp', ''))}:** {_s(a['message'])}", ""]
        rows = [events[i] for i in ad.alert_context_rows(events, [a])]
        cause, fix, clue = alert_guidance(a, rows, d)
        out += [f"- **Likely cause:** {_s(cause)}", f"- **Suggested fix:** {_s(fix)}"]
        if clue:
            out += [f"- **Observed in surrounding events:** {_s(clue)}"]
        out += [""]
        lines = compact(rows, roster, use_roster)[:SCREEN_CONTEXT_ROWS]
        out += (_md_table(["Time", "Type", "Address", "What happened"], lines) if lines else
                ["_No matching events in the loaded data for this alert._", ""])
    notable = [e for e in events if e["is_alert"] or e["event_type"] in ("ERROR", "ALERT", "POWER")]
    if notable:
        shown = (notable[:SCREEN_NOTABLE_ROWS // 2] + notable[-(SCREEN_NOTABLE_ROWS // 2):]
                 if len(notable) > SCREEN_NOTABLE_ROWS else notable)
        out += ["#### Power, error and alert events", ""]
        out += _md_table(["Time", "Type", "Address", "What happened"], compact(shown, roster, use_roster))
        if len(notable) > len(shown):
            out += [f"_{len(notable)} such events in all; the first and last {len(shown) // 2} are shown._", ""]
    out += ["_This view is a shortened version of the Word report (Build report). It was produced on this PC; no AI was "
            "used and nothing was sent anywhere._"]
    return "\n".join(out)
