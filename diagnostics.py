"""Alert log and passive diagnostics engine (Sections 2.1, 2.2, 2.3).

Consumes Signals from LocoNetDecoder and parsed Layer-3 messages. It never transmits anything.
"""
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Deque, Dict, List, Optional, Tuple

import capture_insights
import l3_parser
from loconet_decoder import LocoNetDecoder, PacketEvent

SEV_RANK = {"info": 0, "warning": 1, "critical": 2}


def _wall() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ============================================================================ alert log
@dataclass
class Alert:
    id: int
    ts: str
    mono: float
    severity: str          # info | warning | critical
    category: str          # slots, steal, consist, speedstep, occupancy, transponding, sync, network, roster, power, dispatch
    key: str               # de-duplication key
    message: str
    ref: str = ""          # selection reference: loco:4014 | switch:14 | sensor:5 | zone:3
    count: int = 1
    ack: bool = False
    active: bool = False   # condition still present (drives the header banner)
    expires: float = 0.0   # monotonic time after which 'active' is cleared (0 = never)
    first_stamp: str = ""  # full date/time first raised (for export)
    last_stamp: str = ""   # full date/time of the most recent repeat


class AlertLog:
    def __init__(self, max_alerts: int = 500, collapse_s: float = 60.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.max_alerts = max_alerts
        self.collapse_s = collapse_s
        self.clock = clock
        self._alerts: List[Alert] = []      # newest first
        self._next_id = 1
        self.version = 0
        self.sound_version = 0
        self.sound_severity = "info"
        self.listener: Optional[Callable[["Alert", bool], None]] = None   # called on every add (alert, is_new)

    def _notify(self, alert: "Alert", is_new: bool) -> None:
        if self.listener is not None:
            try:
                self.listener(alert, is_new)
            except Exception:                      # logging problems must never break alerting
                pass

    def add(self, severity: str, category: str, key: str, message: str,
            ref: str = "", active: bool = False, ttl: float = 0.0) -> Alert:
        now = self.clock()
        for a in self._alerts[:100]:
            if a.key == key and (now - a.mono) <= self.collapse_s:
                a.count += 1
                a.mono, a.ts, a.message = now, _wall(), message
                if SEV_RANK[severity] > SEV_RANK[a.severity]:
                    a.severity, a.ack = severity, False
                if active:
                    a.active = True
                if ttl:
                    a.expires = now + ttl
                a.last_stamp = _stamp()
                self._alerts.remove(a)
                self._alerts.insert(0, a)
                self.version += 1
                self._notify(a, False)
                return a
        a = Alert(self._next_id, _wall(), now, severity, category, key, message, ref,
                  active=active, expires=(now + ttl) if ttl else 0.0)
        a.first_stamp = a.last_stamp = _stamp()
        self._next_id += 1
        self._alerts.insert(0, a)
        del self._alerts[self.max_alerts:]
        self.version += 1
        self.sound_version += 1
        self.sound_severity = severity
        self._notify(a, True)
        return a

    def deactivate(self, key_prefix: str) -> None:
        for a in self._alerts:
            if a.active and a.key.startswith(key_prefix):
                a.active = False
                self.version += 1

    def expire(self, now: float) -> None:
        for a in self._alerts:
            if a.active and a.expires and now >= a.expires:
                a.active = False
                self.version += 1

    def recent(self, n: int) -> List[Alert]:
        return self._alerts[:n]

    def all(self) -> List[Alert]:
        return list(self._alerts)

    def get(self, alert_id: int) -> Optional[Alert]:
        return next((a for a in self._alerts if a.id == alert_id), None)

    def ack(self, alert_id: int) -> None:
        a = self.get(alert_id)
        if a and not a.ack:
            a.ack = True
            self.version += 1

    def ack_all(self) -> None:
        for a in self._alerts:
            a.ack = True
        self.version += 1

    def clear(self) -> None:
        self._alerts.clear()
        self.version += 1

    @property
    def unacked_count(self) -> int:
        return sum(1 for a in self._alerts if not a.ack)

    @property
    def unacked_max_severity(self) -> str:
        best = ""
        for a in self._alerts:
            if not a.ack and (not best or SEV_RANK[a.severity] > SEV_RANK[best]):
                best = a.severity
        return best

    def active_critical(self) -> List[Alert]:
        return [a for a in self._alerts if a.active and a.severity == "critical" and not a.ack]


# ============================================================================ L2<->L3 sync statistics
class SyncStats:
    def __init__(self) -> None:
        self.latency: Dict[Tuple[str, str], Deque[float]] = {}
        self.matched: Dict[str, int] = {"power": 0, "turnout": 0}
        self.unmatched: Dict[str, Dict[str, int]] = {
            "power": {"L2": 0, "L3": 0}, "turnout": {"L2": 0, "L3": 0}
        }

    def record(self, kind: str, direction: str, ms: float) -> None:
        self.latency.setdefault((kind, direction), deque(maxlen=50)).append(ms)
        self.matched[kind] += 1

    def rows(self) -> List[dict]:
        rows = []
        for kind in ("power", "turnout"):
            for direction in ("L2->L3", "L3->L2"):
                d = self.latency.get((kind, direction))
                origin = direction.split("->")[0]
                rows.append({
                    "kind": "Track power" if kind == "power" else "Turnout",
                    "direction": direction,
                    "matched": len(d) if d else 0,
                    "unmatched": self.unmatched[kind][origin],
                    "min": f"{min(d):.0f}" if d else "-",
                    "avg": f"{sum(d) / len(d):.0f}" if d else "-",
                    "max": f"{max(d):.0f}" if d else "-",
                    "last": f"{d[-1]:.0f}" if d else "-",
                })
        return rows


@dataclass
class _PendingSync:
    kind: str       # power | turnout
    key: str        # "ON" | "14:CLOSED"
    origin: str     # L2 | L3
    t: float


# ============================================================================ engine
class DiagnosticsEngine:
    def __init__(self, cfg, decoder: LocoNetDecoder, roster=None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self.decoder = decoder
        self.roster = roster
        self.clock = clock
        self.log = AlertLog(cfg.max_alerts, cfg.alert_collapse_s, clock)
        self.sync = SyncStats()
        self.unrostered: Dict[int, str] = {}      # address -> first seen time
        self.mismatch: Dict[int, str] = {}        # address -> description of speed-step mismatch
        self.insights = None
        self.reset_session()

    # ------------------------------------------------------------------ session
    def reset_session(self) -> None:
        if self.insights is not None:
            self.insights.flush()                 # write the summary of anything still being watched
        self.insights = capture_insights.CaptureInsights(self._emit_insight, self._slot_who, self._who)
        self.started = self.clock()
        self.l3_seen = False
        self._slot_level = 0
        self._steals: Dict[int, Deque[float]] = {}
        self._last_motion: Optional[float] = None
        self._pending_occ: Dict[int, float] = {}
        self._pending_exit: Dict[int, Tuple[float, int]] = {}
        self._pending_clear: Dict[int, Tuple[float, int]] = {}
        self._pending_sync: List[_PendingSync] = []
        self._learned: set = set()
        self._last_power: Dict[str, Optional[str]] = {"L2": None, "L3": None}
        self._last_turnout: Dict[str, Dict[int, str]] = {"L2": {}, "L3": {}}
        self._last_l3_status = ""
        self._recent_moves: Deque[Tuple[float, int, int]] = deque()
        self._sync_pairs: Dict[Tuple[int, int], int] = {}
        self._slot_addrs: Dict[int, int] = {}

    def _emit_insight(self, severity: str, category: str, key: str, message: str, ref: str = "") -> None:
        self.log.add(severity, category, key, message, ref=ref)

    def set_roster(self, roster) -> None:
        self.roster = roster
        self.recheck_roster()

    # ------------------------------------------------------------------ naming
    def _who(self, addr: int) -> str:
        name = self.roster.name_for(addr) if self.roster is not None and self.roster.count else ""
        return f"{name} (#{addr})" if name else f"Loco {addr}"

    def _slot_who(self, slot: int) -> str:
        s = self.decoder.slots.get(slot)
        if s and s.address > 0:
            return f"{self._who(s.address)} [slot {slot}]"
        return f"slot {slot}"

    def _slot_for_addr(self, addr: int):
        for s in self.decoder.slots.values():
            if s.address == addr and s.status in ("In-Use", "Common", "Idle"):
                return s
        return None

    def _loco_moving(self, addr: int) -> bool:
        s = self._slot_for_addr(addr)
        return bool(s and s.status == "In-Use" and s.speed > 1)

    def _zone_of_sensor(self, sensor: int):
        return self.decoder.zones.get(sensor) if self.cfg.link_zone_to_sensor else None

    # ------------------------------------------------------------------ L2 entry point
    def on_l2(self, ev: PacketEvent) -> None:
        handlers = {
            "SLOTMAX": self._on_slotmax, "STEAL": self._on_steal, "DISPATCH": self._on_dispatch,
            "SPEEDSTEP": self._on_speedstep, "SLOT": self._on_slot, "SPEED": self._on_speed,
            "LINK": self._on_link, "UNLINK": self._on_unlink, "SENSOR": self._on_sensor,
            "TRANSPOND": self._on_transpond, "POWER": self._on_power, "SWITCH": self._on_switch,
        }
        for sig in self.decoder.drain_signals():
            h = handlers.get(sig.kind)
            if h:
                h(sig.data)
        self.insights.on_packet(ev.raw_hex, self.clock())
        self._check_slot_level()

    # ------------------------------------------------------------------ L3 entry point
    def on_l3(self, ev: PacketEvent) -> None:
        self.l3_seen = True
        now = self.clock()
        for kind, d in l3_parser.parse(ev.summary):
            if kind == "L3_POWER":
                self._power_sync("L3", d["state"], now)
            elif kind == "L3_TURNOUT":
                self._turnout_sync("L3", d["addr"], d["state"], now)
            elif kind == "L3_TURNOUT_LIST":
                self._last_turnout["L3"].update(d["turnouts"])

    def on_l3_metrics(self, m: dict) -> None:
        status = str(m.get("status", ""))
        if status == self._last_l3_status and not m.get("rejected"):
            return
        self._last_l3_status = status
        if m.get("rejected"):
            self.log.add("critical", "network", "l3:rejected",
                         "LNWI / WiThrottle server closed the connection immediately - the LNWI may be at its "
                         f"{self.cfg.lnwi_device_limit}-device limit (this PC counts as one device)", active=True, ttl=120)
        elif status.startswith("Error"):
            self.log.add("warning", "network", "l3:error", f"Layer 3 connection problem: {status}")

    def check_capacity(self) -> None:
        """Passive capacity hint from the user-entered count of other LNWI devices."""
        if not self.cfg.l3_enabled:
            return
        others, limit = self.cfg.lnwi_other_devices, self.cfg.lnwi_device_limit
        used = others + 1
        if used >= limit:
            self.log.add("warning", "network", "cap:full",
                         f"LNWI capacity: {others} other device(s) + this PC = {used} of {limit} - at the limit; "
                         "further devices will be refused")
        elif used == limit - 1:
            self.log.add("info", "network", "cap:near",
                         f"LNWI capacity: {others} other device(s) + this PC = {used} of {limit} - one slot left")

    # ------------------------------------------------------------------ slot handlers (2.2)
    def _check_slot_level(self) -> None:
        cnt = self.decoder.active_slot_count
        mx = self.decoder.DCS52_MAX_SLOTS
        warn, crit = self.cfg.slot_warn_threshold, self.cfg.slot_crit_threshold
        level = 3 if cnt >= mx else 2 if cnt >= crit else 1 if cnt >= warn else 0
        if level > self._slot_level:
            text = {
                1: f"Slot usage {cnt}/{mx}: approaching exhaustion",
                2: f"Slot usage {cnt}/{mx}: SLOTMAX imminent - free up idle locomotives",
                3: f"All {mx} slots in use: the next locomotive request will be refused (SLOTMAX)",
            }[level]
            self.log.add("warning" if level == 1 else "critical", "slots", f"slots:level{level}", text, active=True)
        elif level < self._slot_level:
            for lv in range(level + 1, 4):                 # clear banners for levels no longer reached
                self.log.deactivate(f"slots:level{lv}")
            if level == 0:
                self.log.add("info", "slots", "slots:recovered", f"Slot usage back to {cnt}/{mx}")
        self._slot_level = level

    def _on_slotmax(self, d: dict) -> None:
        self.log.add("critical", "slots", "slotmax",
                     "SLOTMAX: DCS52 refused a locomotive request - no free slots", active=True, ttl=60)

    def _clear_inferred_slot(self, slot: int) -> None:
        for k in [p for p in self._sync_pairs if slot in p]:
            del self._sync_pairs[k]

    def inferred_consist_slots(self) -> set:
        """Return slot numbers currently belonging to an inferred WiFi/app consist."""
        out: set = set()
        for grp in self.inferred_consists():
            out.update(grp)
        return out

    def inferred_consists(self) -> List[List[int]]:
        """Group In-Use non-MU slots that repeatedly receive identical speed commands within ~250 ms."""
        adj: Dict[int, set] = {}
        for (a, b), cnt in self._sync_pairs.items():
            if cnt < 3:
                continue
            sa, sb = self.decoder.slots.get(a), self.decoder.slots.get(b)
            if not (sa and sb and sa.status == "In-Use" and sb.status == "In-Use"):
                continue
            if sa.consist != "None" or sb.consist != "None":
                continue
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
        seen: set = set()
        groups: List[List[int]] = []
        for s in sorted(adj):
            if s in seen:
                continue
            comp: List[int] = []
            stack = [s]
            seen.add(s)
            while stack:
                cur = stack.pop()
                comp.append(cur)
                for nxt in adj.get(cur, ()):
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            if len(comp) >= 2:
                groups.append(sorted(comp))
        return groups

    def _on_slot(self, d: dict) -> None:
        slot = d.get("slot")
        addr = d["address"]
        if slot is not None:
            prev = self._slot_addrs.get(slot)
            if d["status"] in ("Free", "Common") or (prev is not None and addr > 0 and prev != addr):
                self._clear_inferred_slot(slot)
            if addr > 0 and d["status"] != "Free":
                self._slot_addrs[slot] = addr
            elif d["status"] == "Free":
                self._slot_addrs.pop(slot, None)
        if addr > 0 and d["status"] != "Free":
            self._check_roster(addr, d["steps"])

    def _on_speed(self, d: dict) -> None:
        spd = d["speed"]
        if spd <= 1:
            return
        now = self.clock()
        self._last_motion = now
        slot = d.get("slot")
        if slot is None:
            return
        s_obj = self.decoder.slots.get(slot)
        if s_obj is None or s_obj.consist != "None":
            return
        while self._recent_moves and now - self._recent_moves[0][0] > 0.25:
            self._recent_moves.popleft()
        matched: set = set()
        for _, other_slot, other_spd in self._recent_moves:
            if other_slot != slot and other_spd == spd and other_slot not in matched:
                other_obj = self.decoder.slots.get(other_slot)
                if other_obj is not None and other_obj.consist == "None":
                    matched.add(other_slot)
                    pair = (min(slot, other_slot), max(slot, other_slot))
                    self._sync_pairs[pair] = self._sync_pairs.get(pair, 0) + 1
        self._recent_moves.append((now, slot, spd))

    def _on_steal(self, d: dict) -> None:
        addr, now = d["address"], self.clock()
        dq = self._steals.setdefault(addr, deque())
        dq.append(now)
        while dq and now - dq[0] > self.cfg.steal_contention_window_s:
            dq.popleft()
        in_consist = d.get("consist", "None") != "None"
        msg = (f"{self._slot_who(d['slot'])}: NULL move on an In-Use slot - taken over by another throttle "
               "(steal) or re-acquired")
        if in_consist:
            msg += " - loco is part of a consist!"
        self.log.add("critical" if in_consist else "warning", "steal", f"steal:{addr}", msg, ref=f"loco:{addr}")
        if len(dq) >= self.cfg.steal_contention_count:
            self.log.add("critical", "steal", f"contention:{addr}",
                         f"Steal contention: {self._who(addr)} taken {len(dq)} times in "
                         f"{int(self.cfg.steal_contention_window_s)} s - throttles are fighting over this loco",
                         ref=f"loco:{addr}")

    def _on_dispatch(self, d: dict) -> None:
        addr = d.get("address", 0)
        if d["action"] == "PUT":
            self.log.add("info", "dispatch", f"disp:put:{addr}", f"{self._who(addr)} dispatched (PUT)",
                         ref=f"loco:{addr}" if addr else "")
        elif d["action"] == "GET":
            self.log.add("info", "dispatch", "disp:get", "A throttle requested the dispatched locomotive (GET)")

    def _on_speedstep(self, d: dict) -> None:
        addr = d["address"]
        self.log.add("warning", "speedstep", f"ss:{addr}",
                     f"{self._who(addr)}: speed-step mode changed {d['old']} -> {d['new']} (slot status edit); "
                     "non-Digitrax decoders may respond badly", ref=f"loco:{addr}")
        self._check_roster(addr, d["new"])

    def _on_link(self, d: dict) -> None:
        slave, master, prev = d["slave"], d["master"], d.get("prev_master", 0)
        if prev and prev != master:
            self.log.add("warning", "consist", f"conflict:{slave}",
                         f"Consist conflict: {self._slot_who(slave)} was linked to slot {prev}, now re-linked to slot {master}")
        else:
            self.log.add("info", "consist", f"link:{slave}:{master}",
                         f"Consist: {self._slot_who(slave)} linked to {self._slot_who(master)}")

    def _on_unlink(self, d: dict) -> None:
        self.log.add("info", "consist", f"unlink:{d['slave']}:{d['master']}",
                     f"Consist: {self._slot_who(d['slave'])} unlinked from slot {d['master']}")

    # ------------------------------------------------------------------ power / switch (2.1 inputs)
    def _on_power(self, d: dict) -> None:
        state = d["state"]
        if state == "IDLE":
            self.log.add("warning", "power", "pwr:idle", "Global E-STOP / Idle broadcast on LocoNet")
            return
        if state != self._last_power["L2"]:
            self.log.add("info", "power", f"pwr:{state}", f"Track power {state} (LocoNet)")
        self._power_sync("L2", state, self.clock())

    def _on_switch(self, d: dict) -> None:
        if d["output"] == "ON":
            self._turnout_sync("L2", d["addr"], d["state"], self.clock())

    # ------------------------------------------------------------------ occupancy & transponding (2.3)
    def _on_sensor(self, d: dict) -> None:
        n, occ, now = d["sensor"], d["occupied"], self.clock()
        if occ:
            if now - self.started >= self.cfg.occ_startup_grace_s:
                self._pending_occ[n] = now
        else:
            self._pending_occ.pop(n, None)
            z = self._zone_of_sensor(n)
            if z is not None and z.present and z.loco:
                self._pending_clear[n] = (now, z.loco)

    def _on_transpond(self, d: dict) -> None:
        zone, loco, present = d["zone"], d["loco"], d["present"]
        if present:
            self._pending_exit.pop(loco, None)
            self._pending_clear.pop(zone, None)
            self._check_roster(loco)
        else:
            self._pending_clear.pop(zone, None)
            if self._loco_moving(loco):
                self._pending_exit[loco] = (self.clock(), zone)

    # ------------------------------------------------------------------ L2<->L3 correlation (2.1, passive)
    def _power_sync(self, origin: str, state: str, now: float) -> None:
        other = "L3" if origin == "L2" else "L2"
        in_sync = self._last_power[other] == state
        first_l3_report = origin == "L3" and self._last_power["L3"] is None
        self._last_power[origin] = state
        if first_l3_report:                        # server's initial status on connect = baseline, not an event
            for p in self._pending_sync:
                if p.kind == "power" and p.key == state and p.origin == "L2":
                    break
            else:
                return
        self._sync_event("power", state, origin, now, in_sync)

    def _turnout_sync(self, origin: str, addr: int, state: str, now: float) -> None:
        other = "L3" if origin == "L2" else "L2"
        in_sync = self._last_turnout[other].get(addr) == state
        self._last_turnout[origin][addr] = state
        self._sync_event("turnout", f"{addr}:{state}", origin, now, in_sync)

    def _sync_event(self, kind: str, key: str, origin: str, now: float, in_sync: bool) -> None:
        other = "L3" if origin == "L2" else "L2"
        for p in self._pending_sync:
            if p.kind == kind and p.key == key and p.origin == other:
                self._pending_sync.remove(p)
                self.sync.record(kind, f"{other}->{origin}", (now - p.t) * 1000.0)
                self._learned.add(kind)
                return
        if in_sync:                                # counterpart already reported this state (e.g. initial status)
            return
        if origin == "L2" and not self.l3_seen:    # no Layer 3 data to compare with
            return
        if any(p.kind == kind and p.key == key and p.origin == origin and now - p.t < 1.0
               for p in self._pending_sync):       # ignore duplicate echoes (e.g. B0 + BD)
            return
        self._pending_sync.append(_PendingSync(kind, key, origin, now))

    # ------------------------------------------------------------------ roster checks (Section 6)
    def _check_roster(self, addr: int, steps: Optional[str] = None) -> None:
        r = self.roster
        if r is None or r.count == 0 or addr <= 0:
            return
        e = r.lookup(addr)
        if e is None:
            if addr not in self.unrostered:
                self.unrostered[addr] = _wall()
                note = " (3 is the decoder factory default address)" if addr == 3 else ""
                self.log.add("warning" if addr == 3 else "info", "roster", f"unknown:{addr}",
                             f"Address {addr} is not in the JMRI roster{note}", ref=f"loco:{addr}")
            return
        cap = e.speed_step_capability
        if steps and cap:
            if (steps == "14") != (cap == "14"):
                self.mismatch[addr] = f"slot is {steps}-step but roster CV29={e.cv29} means {cap}-step"
                self.log.add("warning", "roster", f"cv29:{addr}:{steps}",
                             f"{self._who(addr)}: DCS52 slot is {steps}-step but roster CV29={e.cv29} "
                             f"indicates the decoder is in {cap}-step mode", ref=f"loco:{addr}")
            else:
                self.mismatch.pop(addr, None)

    def recheck_roster(self) -> None:
        self.unrostered.clear()
        self.mismatch.clear()
        for s in self.decoder.slots.values():
            if s.address > 0 and s.status != "Free":
                self._check_roster(s.address, s.speed_steps)
        for loco in list(self.decoder.loco_zone):
            self._check_roster(loco)

    # ------------------------------------------------------------------ periodic checks
    def tick(self, now: Optional[float] = None) -> None:
        now = self.clock() if now is None else now
        cfg = self.cfg
        self.log.expire(now)
        self.insights.tick(now)
        self._check_slot_level()

        for n, t0 in list(self._pending_occ.items()):
            if now - t0 < cfg.occ_settle_s:
                continue
            del self._pending_occ[n]
            st = self.decoder.sensors.get(n)
            if not st or not st.occupied:
                continue
            z = self._zone_of_sensor(n)
            if z is not None and z.present:
                continue                                   # identified by transponding
            recent = self._last_motion is not None and (now - self._last_motion) <= cfg.uncommanded_window_s
            if cfg.uncommanded_occ_alert and not recent:
                self.log.add("warning", "occupancy", f"uncmd:{n}",
                             f"Uncommanded occupancy: block {n} went occupied but no locomotive has been commanded "
                             f"to move in the last {int(cfg.uncommanded_window_s)} s", ref=f"sensor:{n}")
            elif self.decoder.transponding_seen and cfg.link_zone_to_sensor:
                self.log.add("info", "occupancy", f"unident:{n}",
                             f"Block {n} occupied but no transponding locomotive identified", ref=f"sensor:{n}")

        for loco, (t0, zone) in list(self._pending_exit.items()):
            if now - t0 >= cfg.transponding_loss_s:
                del self._pending_exit[loco]
                if self._loco_moving(loco):
                    self.log.add("warning", "transponding", f"tloss:{loco}",
                                 f"{self._who(loco)} left zone {zone} and has not been seen in any zone for "
                                 f"{int(cfg.transponding_loss_s)} s while still moving (lost transponding?)",
                                 ref=f"loco:{loco}")

        for zone, (t0, loco) in list(self._pending_clear.items()):
            if now - t0 >= cfg.transponding_clear_wait_s:
                del self._pending_clear[zone]
                z = self.decoder.zones.get(zone)
                if z is not None and z.present and z.loco == loco:
                    self.log.add("warning", "transponding", f"tlost:{zone}",
                                 f"Zone {zone} went clear but {self._who(loco)} never reported exiting "
                                 "(sudden loss of transponding)", ref=f"zone:{zone}")

        for p in list(self._pending_sync):
            if now - p.t < cfg.sync_timeout_s:
                continue
            self._pending_sync.remove(p)
            self.sync.unmatched[p.kind][p.origin] += 1
            if p.kind in self._learned:                    # only alert once this server is known to broadcast it
                what = p.key if p.kind == "power" else f"SW {p.key.replace(':', ' ')}"
                if p.origin == "L2":
                    msg = f"LocoNet reported {what} but no matching WiThrottle update arrived within {cfg.sync_timeout_s:g} s"
                else:
                    msg = f"WiThrottle reported {what} but no matching LocoNet frame arrived within {cfg.sync_timeout_s:g} s"
                ref = f"switch:{p.key.split(':')[0]}" if p.kind == "turnout" else ""
                self.log.add("warning", "sync", f"sync:{p.kind}:{p.origin}", msg, ref=ref)
