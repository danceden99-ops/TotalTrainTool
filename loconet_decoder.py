import time
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Callable, Dict, List, Optional


@dataclass
class PacketEvent:
    timestamp: str
    layer: str          # "L2-LocoNet" or "L3-WiThrottle"
    event_type: str     # e.g., "SLOT", "SPEED", "SWITCH", "POWER", "ALERT", "WITHROTTLE"
    address: str        # Loco or Switch address (or "-")
    summary: str
    raw_hex: str
    is_alert: bool = False
    is_idle: bool = False


@dataclass
class SlotState:
    slot: int
    address: int = 0
    status: str = "Free"         # Free, Common, Idle, In-Use
    consist: str = "None"        # None, Sub-member, Top, Mid
    speed_steps: str = "128"     # 14, 28, 128
    speed: int = 0
    direction: str = "FWD"
    functions: str = ""
    last_seen: str = "-"
    address_known: bool = False


@dataclass
class Signal:
    """Structured fact extracted while decoding; consumed by the diagnostics engine."""
    kind: str
    data: dict


@dataclass
class SensorState:
    sensor: int
    occupied: bool = False
    since: str = "-"
    since_mono: float = 0.0
    changes: int = 0


@dataclass
class ZoneState:
    zone: int
    loco: int = 0               # Loco currently reported present (0 = none)
    present: bool = False
    since: str = "-"
    since_mono: float = 0.0
    last_loco: int = 0          # Most recent loco reported (present or exiting)


@dataclass
class TurnoutState:
    addr: int
    state: str = "Unknown"      # CLOSED / THROWN / Unknown  (last COMMANDED state seen on the bus)
    last_ts: str = "-"
    last_mono: float = 0.0
    commands: int = 0


class LocoNetDecoder:
    """Passive LocoNet binary frame parser, DCS52 20-slot state tracker, and board-state tracker."""

    DCS52_MAX_SLOTS = 20

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.slots: Dict[int, SlotState] = {
            i: SlotState(slot=i) for i in range(1, self.DCS52_MAX_SLOTS + 1)
        }
        self.switch_events: List[PacketEvent] = []
        self.track_power: str = "Unknown"

        # Release 2.x board state
        self.sensors: Dict[int, SensorState] = {}
        self.zones: Dict[int, ZoneState] = {}
        self.loco_zone: Dict[int, int] = {}          # loco address -> zone it is currently in
        self.turnouts: Dict[int, TurnoutState] = {}
        self.consist_parent: Dict[int, int] = {}     # slave slot -> master slot (from observed LINK/UNLINK)
        self.transponding_seen: bool = False
        self.signals: List[Signal] = []

    # ------------------------------------------------------------------ helpers
    def _emit(self, kind: str, **data) -> None:
        self.signals.append(Signal(kind, data))
        if len(self.signals) > 1000:          # safety cap if no consumer is attached
            del self.signals[:500]

    def drain_signals(self) -> List[Signal]:
        out, self.signals = self.signals, []
        return out

    @staticmethod
    def expected_length(opcode: int, second_byte: Optional[int] = None) -> Optional[int]:
        code_bits = (opcode >> 5) & 0x03
        if code_bits == 0:
            return 2
        if code_bits == 1:
            return 4
        if code_bits == 2:
            return 6
        return second_byte  # Variable length packet (0xE0 - 0xFF)

    @staticmethod
    def verify_checksum(pkt: bytes) -> bool:
        xor_val = 0
        for b in pkt:
            xor_val ^= b
        return xor_val == 0xFF

    @property
    def active_slot_count(self) -> int:
        return sum(
            1 for s in self.slots.values()
            if s.status in ("In-Use", "Common", "Idle")
        )

    def _touch_slot(self, slot: int, ts: str) -> None:
        s = self.slots.get(slot)
        if s is None:
            return
        if s.status == "Free":
            s.status = "In-Use"
        s.last_seen = ts

    def _update_slot_funcs(self, slot: int, lo: int, hi: int, active_funcs: List[str], ts: str) -> None:
        s = self.slots.get(slot)
        if s is None:
            return
        self._touch_slot(slot, ts)
        kept = []
        for tok in s.functions.split():
            if tok.startswith("F") and tok[1:].isdigit() and lo <= int(tok[1:]) <= hi:
                continue
            kept.append(tok)
        merged = kept + [f for f in active_funcs if f]
        merged.sort(key=lambda t: int(t[1:]) if t.startswith("F") and t[1:].isdigit() else 999)
        s.functions = " ".join(merged)

    def _record_turnout(self, sw_addr: int, state: str, ts: str) -> None:
        t = self.turnouts.setdefault(sw_addr, TurnoutState(addr=sw_addr))
        t.state = state
        t.last_ts = ts
        t.last_mono = self.clock()

    def _note_slot_change(self, slot: int, old: SlotState, new: SlotState) -> None:
        """Compare slot snapshots and emit SPEEDSTEP / SLOT signals."""
        if old.address > 0 and old.status != "Free" and new.status != "Free" \
                and old.address == new.address and old.speed_steps != new.speed_steps:
            self._emit("SPEEDSTEP", slot=slot, address=new.address, old=old.speed_steps, new=new.speed_steps)
        self._emit(
            "SLOT", slot=slot, address=new.address, status=new.status,
            consist=new.consist, steps=new.speed_steps,
        )

    # ------------------------------------------------------------------ decode
    def decode(self, pkt: bytes) -> PacketEvent:
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        raw_hex = " ".join(f"{b:02X}" for b in pkt)

        if not pkt or len(pkt) < 2:
            return PacketEvent(ts, "L2-LocoNet", "ERROR", "-", "Truncated frame", raw_hex, is_alert=True)

        if not self.verify_checksum(pkt):
            return PacketEvent(ts, "L2-LocoNet", "ERROR", "-", "Invalid LocoNet XOR checksum", raw_hex, is_alert=True)

        op = pkt[0]

        # LocoNet Bus Busy (0x81)
        if op == 0x81:
            return PacketEvent(ts, "L2-LocoNet", "BUS", "-", "LocoNet Bus Busy (OPC_BUSY)", raw_hex)

        # Track Power / Global States
        if op == 0x82:
            self.track_power = "OFF"
            self._emit("POWER", state="OFF")
            return PacketEvent(ts, "L2-LocoNet", "POWER", "-", "Track Power OFF (OPC_GPOFF)", raw_hex)
        if op == 0x83:
            self.track_power = "ON"
            self._emit("POWER", state="ON")
            return PacketEvent(ts, "L2-LocoNet", "POWER", "-", "Track Power ON (OPC_GPON)", raw_hex)
        if op == 0x85:
            self.track_power = "IDLE / E-STOP"
            self._emit("POWER", state="IDLE")
            return PacketEvent(ts, "L2-LocoNet", "ALERT", "-", "Global Emergency Stop / Idle (OPC_IDLE)", raw_hex, is_alert=True)

        # Locomotive Speed (0xA0)
        if op == 0xA0 and len(pkt) == 4:
            slot, spd = pkt[1], pkt[2]
            addr = self._slot_addr_str(slot)
            if slot in self.slots:
                self._touch_slot(slot, ts)
                self.slots[slot].speed = spd
                self._emit("SPEED", slot=slot, address=self.slots[slot].address, speed=spd)
            spd_txt = "STOP" if spd == 0 else ("E-STOP" if spd == 1 else f"Step {spd}")
            return PacketEvent(ts, "L2-LocoNet", "SPEED", addr, f"Slot {slot}: Speed -> {spd_txt}", raw_hex)

        # Direction & F0-F4 (0xA1)
        if op == 0xA1 and len(pkt) == 4:
            slot, dirf = pkt[1], pkt[2]
            direction = "REV" if (dirf & 0x20) else "FWD"
            funcs = self._parse_dirf_funcs(dirf)
            addr = self._slot_addr_str(slot)
            if slot in self.slots:
                self.slots[slot].direction = direction
                self._update_slot_funcs(slot, 0, 4, funcs.split(), ts)
            return PacketEvent(ts, "L2-LocoNet", "FUNC", addr, f"Slot {slot}: Dir={direction}, {funcs or 'F0-F4 Off'}", raw_hex)

        # Functions F5-F8 (0xA2)
        if op == 0xA2 and len(pkt) == 4:
            slot, snd = pkt[1], pkt[2]
            f_list = [f"F{5+i}" for i in range(4) if (snd & (1 << i))]
            addr = self._slot_addr_str(slot)
            if slot in self.slots:
                self._update_slot_funcs(slot, 5, 8, f_list, ts)
            return PacketEvent(ts, "L2-LocoNet", "FUNC", addr, f"Slot {slot}: {' '.join(f_list) or 'F5-F8 Off'}", raw_hex)

        # Functions F9-F12 (0xA3)
        if op == 0xA3 and len(pkt) == 4:
            slot, snd2 = pkt[1], pkt[2]
            f_list = [f"F{9+i}" for i in range(4) if (snd2 & (1 << i))]
            addr = self._slot_addr_str(slot)
            if slot in self.slots:
                self._update_slot_funcs(slot, 9, 12, f_list, ts)
            return PacketEvent(ts, "L2-LocoNet", "FUNC", addr, f"Slot {slot}: {' '.join(f_list) or 'F9-F12 Off'}", raw_hex)

        # Switch / Turnout Command (0xB0, 0xBD with ACK) - also carries OpSw commands when device is in OpSw mode
        if op in (0xB0, 0xBD) and len(pkt) == 4:
            sw1, sw2 = pkt[1], pkt[2]
            sw_addr = ((sw2 & 0x0F) << 7 | (sw1 & 0x7F)) + 1
            closed = bool(sw2 & 0x20)
            state = "CLOSED (c)" if closed else "THROWN (t)"
            output = "ON" if (sw2 & 0x10) else "OFF"
            ack_suffix = " [ACK]" if op == 0xBD else ""
            ev = PacketEvent(
                ts, "L2-LocoNet", "SWITCH", f"SW {sw_addr}",
                f"Turnout / OpSw {sw_addr} -> {state} (Output {output}){ack_suffix}", raw_hex
            )
            self.switch_events.insert(0, ev)
            self.switch_events = self.switch_events[:250]
            self._record_turnout(sw_addr, "CLOSED" if closed else "THROWN", ts)
            if output == "ON":
                self.turnouts[sw_addr].commands += 1
            self._emit("SWITCH", addr=sw_addr, state="CLOSED" if closed else "THROWN",
                       output=output, ack=(op == 0xBD))
            return ev

        # Turnout / Switch Sensor Feedback Report (0xB1)
        if op == 0xB1 and len(pkt) == 4:
            sw1, sw2 = pkt[1], pkt[2]
            sw_addr = ((sw2 & 0x0F) << 7 | (sw1 & 0x7F)) + 1
            if sw2 & 0x40:
                inp = "Aux" if (sw2 & 0x20) else "Switch"
                level = "HI" if (sw2 & 0x10) else "LO"
                detail = f"{inp} Input {level}"
            else:
                c_st = "CLOSED" if (sw2 & 0x20) else "not-C"
                t_st = "THROWN" if (sw2 & 0x10) else "not-T"
                detail = f"{c_st}, {t_st}"
            ev = PacketEvent(
                ts, "L2-LocoNet", "SWITCH", f"SW {sw_addr}",
                f"Turnout {sw_addr} Feedback ({detail})", raw_hex
            )
            self.switch_events.insert(0, ev)
            self.switch_events = self.switch_events[:250]
            return ev

        # Block Occupancy / General Sensor Input Report (0xB2)
        if op == 0xB2 and len(pkt) == 4:
            in1, in2 = pkt[1], pkt[2]
            sensor_addr = (((in2 & 0x0F) << 7) | (in1 & 0x7F)) * 2 + (1 if (in2 & 0x20) else 0) + 1
            occupied = bool(in2 & 0x10)
            state = "HI (Occupied/Active)" if occupied else "LO (Clear/Inactive)"
            st = self.sensors.setdefault(sensor_addr, SensorState(sensor=sensor_addr))
            if st.since == "-" or st.occupied != occupied:
                st.occupied = occupied
                st.since = ts
                st.since_mono = self.clock()
                st.changes += 1
            self._emit("SENSOR", sensor=sensor_addr, occupied=occupied)
            return PacketEvent(
                ts, "L2-LocoNet", "SENSOR", f"LS {sensor_addr}",
                f"Sensor {sensor_addr} -> {state}", raw_hex
            )

        # Long Acknowledge (0xB4) - detect SLOTMAX / rejected requests
        if op == 0xB4 and len(pkt) == 4:
            lopc, ack1 = pkt[1], pkt[2]
            orig_op = lopc | 0x80
            if orig_op == 0xBF and ack1 == 0x00:
                msg = "SLOTMAX ALERT: No free locomotive slots available on DCS52!"
                self._emit("SLOTMAX")
                return PacketEvent(ts, "L2-LocoNet", "ALERT", "-", msg, raw_hex, is_alert=True)
            return PacketEvent(ts, "L2-LocoNet", "ACK", "-", f"Long ACK for 0x{orig_op:02X}: ack=0x{ack1:02X}", raw_hex, is_idle=True)

        # Write Slot Status 1 (0xB5)
        if op == 0xB5 and len(pkt) == 4:
            slot, stat = pkt[1], pkt[2]
            status_str, consist_str, ss_str = self._decode_slot_stat(stat)
            if slot in self.slots:
                old = replace(self.slots[slot])
                self.slots[slot].status = status_str
                self.slots[slot].consist = consist_str
                self.slots[slot].speed_steps = ss_str
                self.slots[slot].last_seen = ts
                self._note_slot_change(slot, old, self.slots[slot])
            return PacketEvent(
                ts, "L2-LocoNet", "SLOT", self._slot_addr_str(slot),
                f"Slot {slot} Status -> [{status_str}, {ss_str}-step, MU={consist_str}]", raw_hex
            )

        # Consist Function Control (0xB6)
        if op == 0xB6 and len(pkt) == 4:
            slot, dirf = pkt[1], pkt[2]
            direction = "REV" if (dirf & 0x20) else "FWD"
            funcs = self._parse_dirf_funcs(dirf)
            return PacketEvent(
                ts, "L2-LocoNet", "FUNC", self._slot_addr_str(slot),
                f"Consist Slot {slot}: Dir={direction}, {funcs or 'F0-F4 Off'}", raw_hex
            )

        # Unlink / Link Consist Slots (0xB8 / 0xB9)
        if op in (0xB8, 0xB9) and len(pkt) == 4:
            src, dest = pkt[1], pkt[2]
            verb = "UNLINK" if op == 0xB8 else "LINK"
            prep = "from" if op == 0xB8 else "to"
            if op == 0xB9:
                self._emit("LINK", slave=src, master=dest, prev_master=self.consist_parent.get(src, 0))
                self.consist_parent[src] = dest
            else:
                if self.consist_parent.get(src) == dest:
                    del self.consist_parent[src]
                self._emit("UNLINK", slave=src, master=dest)
            return PacketEvent(
                ts, "L2-LocoNet", "SLOT", self._slot_addr_str(src),
                f"{verb} consist slot {src} {prep} {dest}", raw_hex
            )

        # Move / Dispatch / Steal Slots (0xBA)
        if op == 0xBA and len(pkt) == 4:
            src, dest = pkt[1], pkt[2]
            if src == 0:
                summary = f"DISPATCH GET requested (dest={dest})"
                self._emit("DISPATCH", action="GET", slot=0, dest=dest, address=0)
            elif dest == 0:
                summary = f"DISPATCH PUT slot {src}"
                self._emit("DISPATCH", action="PUT", slot=src, dest=0, address=self._slot_addr_int(src))
            elif src == dest:
                summary = f"Slot {src} NULL move (mark In-Use / Acquire)"
                s = self.slots.get(src)
                # A NULL move on a slot we already track as In-Use means another throttle took it over.
                if s is not None and s.status == "In-Use" and s.address > 0:
                    summary = f"Slot {src} NULL move on In-Use slot (STEAL / re-acquire)"
                    self._emit("STEAL", slot=src, address=s.address, consist=s.consist)
            else:
                summary = f"MOVE slot {src} -> {dest}"
                self._emit("DISPATCH", action="MOVE", slot=src, dest=dest, address=self._slot_addr_int(src))
            return PacketEvent(ts, "L2-LocoNet", "SLOT", self._slot_addr_str(src), summary, raw_hex)

        # Request Slot Data (0xBB)
        if op == 0xBB and len(pkt) == 4:
            slot = pkt[1]
            return PacketEvent(
                ts, "L2-LocoNet", "SLOT", self._slot_addr_str(slot),
                f"Request Slot {slot} Data (OPC_RQ_SL_DATA)", raw_hex, is_idle=True
            )

        # Request Switch State (0xBC)
        if op == 0xBC and len(pkt) == 4:
            sw1, sw2 = pkt[1], pkt[2]
            sw_addr = ((sw2 & 0x0F) << 7 | (sw1 & 0x7F)) + 1
            return PacketEvent(
                ts, "L2-LocoNet", "SWITCH", f"SW {sw_addr}",
                f"Request Switch {sw_addr} State (OPC_SW_STATE)", raw_hex, is_idle=True
            )

        # Request Loco Address (0xBF)
        if op == 0xBF and len(pkt) == 4:
            addr = (pkt[1] << 7) | pkt[2]
            return PacketEvent(ts, "L2-LocoNet", "SLOT", str(addr), f"Request Loco Address {addr} (OPC_LOCO_ADR)", raw_hex)

        # Multi-Sense / Transponding / Power Report (0xD0)
        if op == 0xD0 and len(pkt) == 6:
            d1, d2, d3, d4 = pkt[1], pkt[2], pkt[3], pkt[4]
            msg_type = (d1 >> 5) & 0x03
            if msg_type in (0, 1):
                zone = (((d1 & 0x1F) << 7) | (d2 & 0x7F)) + 1
                loco_addr = (d4 & 0x7F) if d3 == 0x7D else (((d3 & 0x7F) << 7) | (d4 & 0x7F))
                present = bool(d1 & 0x20)
                state = "ENTERED" if present else "EXITED"
                self._track_transponding(zone, loco_addr, present, ts)
                return PacketEvent(
                    ts, "L2-LocoNet", "TRANSPOND", str(loco_addr),
                    f"Transponding: Loco {loco_addr} {state} Zone {zone}", raw_hex
                )
            return PacketEvent(
                ts, "L2-LocoNet", "POWER", "-",
                f"Multi-Sense Device Report (0x{d1:02X} 0x{d2:02X} 0x{d3:02X} 0x{d4:02X})", raw_hex
            )

        # Slot Read / Write Data (0xE7 / 0xEF) - Updates 20-slot DCS52 table on 0xE7
        if op in (0xE7, 0xEF) and len(pkt) >= 14:
            slot = pkt[2]
            is_write = op == 0xEF
            if slot == 0x7B:
                label = "Write" if is_write else "Read"
                return PacketEvent(ts, "L2-LocoNet", "CLOCK", "-", f"Fast Clock {label} (Slot 123)", raw_hex, is_idle=True)
            if slot == 0x7C:
                label = "Write" if is_write else "Result"
                return PacketEvent(ts, "L2-LocoNet", "PROG", "-", f"Programming Track {label} (Slot 124)", raw_hex)
            if slot == 0x7F:
                label = "Write" if is_write else "Read"
                return PacketEvent(ts, "L2-LocoNet", "CONFIG", "-", f"Command Station OpSw {label} (Slot 127)", raw_hex)

            stat = pkt[3]
            adr_lo = pkt[4]
            spd = pkt[5]
            dirf = pkt[6]
            adr_hi = pkt[9]
            loco_addr = (adr_hi << 7) | adr_lo
            status_str, consist_str, ss_str = self._decode_slot_stat(stat)

            if not is_write and slot in self.slots:
                old = self.slots[slot]
                self.slots[slot] = SlotState(
                    slot=slot,
                    address=loco_addr,
                    status=status_str,
                    consist=consist_str,
                    speed_steps=ss_str,
                    speed=spd,
                    direction="REV" if (dirf & 0x20) else "FWD",
                    functions=self._parse_dirf_funcs(dirf),
                    last_seen=ts,
                    address_known=True,
                )
                self._note_slot_change(slot, old, self.slots[slot])

            verb = "Write Slot" if is_write else "Slot"
            summary = f"{verb} {slot} Data: Loco {loco_addr} [{status_str}, {ss_str}-step, MU={consist_str}]"
            return PacketEvent(ts, "L2-LocoNet", "SLOT", str(loco_addr), summary, raw_hex)

        # NMRA DCC Immediate Packet (0xED) - F9-F28, Ops-Mode CV writes, Signal Aspects
        if op == 0xED and len(pkt) >= 11:
            return self._decode_imm_packet(ts, pkt, raw_hex)

        return PacketEvent(ts, "L2-LocoNet", "OTHER", "-", f"Opcode 0x{op:02X} ({len(pkt)} bytes)", raw_hex, is_idle=True)

    # ------------------------------------------------------------------ board tracking
    def _track_transponding(self, zone: int, loco: int, present: bool, ts: str) -> None:
        self.transponding_seen = True
        now = self.clock()
        z = self.zones.setdefault(zone, ZoneState(zone=zone))
        prev_zone = None
        if present:
            prev_zone = self.loco_zone.get(loco)
            if prev_zone is not None and prev_zone != zone:
                pz = self.zones.get(prev_zone)
                if pz is not None and pz.loco == loco:
                    pz.loco, pz.present, pz.since, pz.since_mono = 0, False, ts, now
            z.loco, z.present, z.since, z.since_mono, z.last_loco = loco, True, ts, now, loco
            self.loco_zone[loco] = zone
        else:
            if z.loco == loco:
                z.loco, z.present, z.since, z.since_mono = 0, False, ts, now
            if self.loco_zone.get(loco) == zone:
                del self.loco_zone[loco]
            z.last_loco = loco
        self._emit("TRANSPOND", zone=zone, loco=loco, present=present, prev_zone=prev_zone)

    # ------------------------------------------------------------------ static decoders
    @staticmethod
    def _decode_slot_stat(stat: int) -> tuple:
        status_map = {0: "Free", 1: "Common", 2: "Idle", 3: "In-Use"}
        status_str = status_map[(stat >> 4) & 0x03]

        consist_code = (stat >> 6) & 0x01
        consist_top = (stat >> 3) & 0x01
        if consist_code and consist_top:
            consist_str = "Mid-Consist"
        elif consist_code:
            consist_str = "Sub-Member"
        elif consist_top:
            consist_str = "TOP (MU)"
        else:
            consist_str = "None"

        ss_bits = stat & 0x07
        if ss_bits in (3, 7):
            ss_str = "128"
        elif ss_bits in (2, 6):
            ss_str = "14"
        else:
            ss_str = "28"
        return status_str, consist_str, ss_str

    def _decode_imm_packet(self, ts: str, pkt: bytes, raw_hex: str) -> PacketEvent:
        # REPS byte: bits 4-6 = number of valid IM bytes, bits 0-2 = repeat count (LocoNet PE spec).
        # NOTE: release 1.x used (reps & 0x0F); verify against real 0xED traffic.
        reps, dhi = pkt[3], pkt[4]
        n_bytes = min(max((reps >> 4) & 0x07, 1), 5)
        dcc = [pkt[5 + i] | (0x80 if (dhi & (1 << i)) else 0) for i in range(n_bytes)]
        dcc_hex = " ".join(f"{b:02X}" for b in dcc)

        addr_str = "-"
        idx = 0
        if dcc[0] < 128:
            addr_str = str(dcc[0])
            idx = 1
        elif 192 <= dcc[0] <= 231 and len(dcc) >= 2:
            addr_str = str(((dcc[0] & 0x3F) << 8) | dcc[1])
            idx = 2

        desc = "NMRA Packet"
        fn_range = None
        if idx < len(dcc):
            cmd = dcc[idx]
            if 0xA0 <= cmd <= 0xAF:
                funcs = [f"F{9 + i}" for i in range(4) if (cmd & (1 << i))]
                desc = f"Functions {' '.join(funcs) or 'F9-F12 Off'}"
                fn_range = (9, 12, funcs)
            elif cmd == 0xDE and idx + 1 < len(dcc):
                val = dcc[idx + 1]
                funcs = [f"F{13 + i}" for i in range(8) if (val & (1 << i))]
                desc = f"Functions {' '.join(funcs) or 'F13-F20 Off'}"
                fn_range = (13, 20, funcs)
            elif cmd == 0xDF and idx + 1 < len(dcc):
                val = dcc[idx + 1]
                funcs = [f"F{21 + i}" for i in range(8) if (val & (1 << i))]
                desc = f"Functions {' '.join(funcs) or 'F21-F28 Off'}"
                fn_range = (21, 28, funcs)
            elif 0xEC <= cmd <= 0xEF and idx + 2 < len(dcc):
                cv = ((cmd & 0x03) << 8 | dcc[idx + 1]) + 1
                desc = f"Ops-Mode CV {cv} = {dcc[idx + 2]}"

        if fn_range is not None and addr_str.isdigit():
            target_addr = int(addr_str)
            lo, hi, funcs = fn_range
            for sl, s in self.slots.items():
                if s.address == target_addr and s.status != "Free":
                    self._update_slot_funcs(sl, lo, hi, funcs, ts)

        return PacketEvent(
            ts, "L2-LocoNet", "IMM_DCC", addr_str,
            f"DCC Immediate: {desc} [{dcc_hex}]", raw_hex
        )

    def _slot_addr_int(self, slot: int) -> int:
        s = self.slots.get(slot)
        return s.address if s else 0

    def _slot_addr_str(self, slot: int) -> str:
        if slot in self.slots and self.slots[slot].address > 0:
            return str(self.slots[slot].address)
        return f"S{slot}"

    @staticmethod
    def _parse_dirf_funcs(dirf: int) -> str:
        active = []
        if dirf & 0x10:
            active.append("F0")
        for i in range(4):
            if dirf & (1 << i):
                active.append(f"F{i + 1}")
        return " ".join(active)
