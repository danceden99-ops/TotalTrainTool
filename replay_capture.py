"""Replay a saved session CSV (from release 1.x or 2.x 'Export CSV') through the 2.x decoder and alert engine.

Usage:   python replay_capture.py "path\\to\\dcc_session_XXXX.csv" [--roster "path\\to\\roster-or-export"]

Strictly offline: it reads the file and prints a report. Use it to check how real traffic is decoded and which
alerts release 2.x would have raised, without touching the layout or starting the web app.
"""
import csv
import sys
from collections import Counter
from pathlib import Path

from config import AppConfig
from diagnostics import DiagnosticsEngine
from loconet_decoder import LocoNetDecoder, PacketEvent
from roster_loader import Roster


class Clock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def to_seconds(stamp: str) -> float:
    h, m, rest = stamp.split(":")
    return int(h) * 3600 + int(m) * 60 + float(rest)


def main(argv) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    roster_path = argv[argv.index("--roster") + 1] if "--roster" in argv else ""
    if roster_path in args:
        args.remove(roster_path)
    if not args:
        print(__doc__)
        return 1
    rows = list(csv.DictReader(Path(args[0]).open(encoding="utf-8-sig", newline="")))
    if not rows:
        print("No rows in file.")
        return 1

    clock = Clock(to_seconds(rows[0]["timestamp"]))
    cfg = AppConfig()
    dec = LocoNetDecoder(clock=clock)
    roster = Roster()
    if roster_path:
        n = roster.load(roster_path)
        print(f"Roster: {n} locomotives from {roster.source}" + (f" ({len(roster.errors)} messages)" if roster.errors else ""))
    eng = DiagnosticsEngine(cfg, dec, roster, clock=clock)

    kinds, diffs, bad = Counter(), [], 0
    max_slots, day, last = 0, 0.0, clock.t
    for row in rows:
        t = to_seconds(row["timestamp"]) + day
        if t < last - 60:                       # passed midnight
            day += 86400.0
            t += 86400.0
        while clock.t + 0.5 < t:
            clock.t += 0.5
            eng.tick()
        clock.t = max(clock.t, t)
        last = t
        if row["layer"].startswith("L2"):
            try:
                pkt = bytes(int(h, 16) for h in row["raw_hex"].split())
            except ValueError:
                bad += 1
                continue
            ev = dec.decode(pkt)
            eng.on_l2(ev)
            kinds[ev.event_type] += 1
            if ev.summary != row["summary"] and len(diffs) < 12:
                diffs.append((row["timestamp"], row["raw_hex"], row["summary"], ev.summary))
            max_slots = max(max_slots, dec.active_slot_count)
        elif row["layer"].startswith("L3"):
            eng.on_l3(PacketEvent(row["timestamp"], "L3-WiThrottle", "WITHROTTLE", "-", row["summary"], ""))
            kinds["L3"] += 1
    for _ in range(80):                          # let pending timeouts expire
        clock.t += 0.5
        eng.tick()

    span = clock.t - to_seconds(rows[0]["timestamp"])
    print(f"\nReplayed {len(rows)} rows spanning {span:.0f} s ({bad} unreadable)")
    print("Event types:", ", ".join(f"{k}={v}" for k, v in kinds.most_common()))
    print(f"Peak slots in use: {max_slots}/20   sensors seen: {len(dec.sensors)}   transponding zones: {len(dec.zones)}"
          f"   turnouts: {len(dec.turnouts)}   consist links: {len(dec.consist_parent)}")
    print(f"\nDecoder text differences vs. the capture ({len(diffs)} shown):")
    for ts, raw, old, new in diffs:
        print(f"  {ts}  {raw}\n      was: {old}\n      now: {new}")
    if not diffs:
        print("  none")
    print(f"\nAlerts release 2.x would have raised ({len(eng.log.all())}):")
    for a in reversed(eng.log.all()):
        print(f"  {a.severity.upper():8} x{a.count:<3} [{a.category}] {a.message}")
    print("\nSync correlation:")
    for r in eng.sync.rows():
        print(f"  {r['kind']:12} {r['direction']}  matched={r['matched']} unmatched={r['unmatched']} avg={r['avg']} ms")
    if roster.count:
        print(f"\nUnrostered addresses seen: {sorted(eng.unrostered) or 'none'}")
        print(f"Speed-step mismatches: {eng.mismatch or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
