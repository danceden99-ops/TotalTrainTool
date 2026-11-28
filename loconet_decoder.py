from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional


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


class LocoNetDecoder:
    """Passive LocoNet binary frame parser and DCS52 20-slot state tracker."""

    DCS52_MAX_SLOTS = 20

    def __init__(self) -> None:
        self.slots: Dict[int, SlotState] = {
            i: SlotState(slot=i) for i in range(1, self.DCS52_MAX_SLOTS + 1)
        }
        self.switch_events: List[PacketEvent] = []
        self.track_power: str = "Unknown"
        self.alerts: List[str] = []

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
            if s.status in ("In-Use", "Common", "Idle") and s.address > 0
        )

    def decode(self, pkt: bytes) -> PacketEvent:
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        raw_hex = " ".join(f"{b:02X}" for b in pkt)

        if not pkt or len(pkt) < 2:
            return PacketEvent(ts, "L2-LocoNet", "ERROR", "-", "Truncated frame", raw_hex, is_alert=True)

        if not self.verify_checksum(pkt):
            return PacketEvent(ts, "L2-LocoNet", "ERROR", "-", "Invalid LocoNet XOR checksum", raw_hex, is_alert=True)

        op = pkt[0]

        # Track Power / Global States
        if op == 0x82:
            self.track_power = "OFF"
            return PacketEvent(ts, "L2-LocoNet", "POWER", "-", "Track Power OFF (OPC_GPOFF)", raw_hex)
        if op == 0x83:
            self.track_power = "ON"
            return PacketEvent(ts, "L2-LocoNet", "POWER", "-", "Track Power ON (OPC_GPON)", raw_hex)
        if op == 0x85:
            self.track_power = "IDLE / E-STOP"
            return PacketEvent(ts, "L2-LocoNet", "ALERT", "-", "Global Emergency Stop / Idle (OPC_IDLE)", raw_hex, is_alert=True)

        # Locomotive Speed (0xA0)
        if op == 0xA0 and len(pkt) == 4:
            slot, spd = pkt[1], pkt[2]
            addr = self._slot_addr_str(slot)
            if slot in self.slots:
                self.slots[slot].speed = spd
                self.slots[slot].last_seen = ts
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
                self.slots[slot].functions = funcs
                self.slots[slot].last_seen = ts
            return PacketEvent(ts, "L2-LocoNet", "FUNC", addr, f"Slot {slot}: Dir={direction}, {funcs or 'F0-F4 Off'}", raw_hex)

        # Functions F5-F8 (0xA2)
        if op == 0xA2 and len(pkt) == 4:
            slot, snd = pkt[1], pkt[2]
            f_list = [f"F{5+i}" for i in range(4) if (snd & (1 << i))]
            addr = self._slot_addr_str(slot)
            return PacketEvent(ts, "L2-LocoNet", "FUNC", addr, f"Slot {slot}: {' '.join(f_list) or 'F5-F8 Off'}", raw_hex)

        # Switch / Turnout Command (0xB0) - also carries OpSw commands when device is in OpSw mode
        if op == 0xB0 and len(pkt) == 4:
            sw1, sw2 = pkt[1], pkt[2]
            sw_addr = ((sw2 & 0x0F) << 7 | (sw1 & 0x7F)) + 1
            state = "CLOSED (c)" if (sw2 & 0x20) else "THROWN (t)"
            output = "ON" if (sw2 & 0x10) else "OFF"
            ev = PacketEvent(
                ts, "L2-LocoNet", "SWITCH", f"SW {sw_addr}",
                f"Turnout / OpSw {sw_addr} -> {state} (Output {output})", raw_hex
            )
            self.switch_events.insert(0, ev)
            self.switch_events = self.switch_events[:250]
            return ev

        # Long Acknowledge (0xB4) - detect SLOTMAX / rejected requests
        if op == 0xB4 and len(pkt) == 4:
            lopc, ack1 = pkt[1], pkt[2]
            orig_op = lopc | 0x80
            if orig_op == 0xBF and ack1 == 0x00:
                msg = "SLOTMAX ALERT: No free locomotive slots available on DCS52!"
                self.alerts.insert(0, f"[{ts}] {msg}")
                return PacketEvent(ts, "L2-LocoNet", "ALERT", "-", msg, raw_hex, is_alert=True)
            return PacketEvent(ts, "L2-LocoNet", "ACK", "-", f"Long ACK for 0x{orig_op:02X}: ack=0x{ack1:02X}", raw_hex, is_idle=True)

        # Move / Dispatch / Steal Slots (0xBA)
        if op == 0xBA and len(pkt) == 4:
            src, dest = pkt[1], pkt[2]
            if src == 0:
                summary = f"DISPATCH GET requested (dest={dest})"
            elif dest == 0:
                summary = f"DISPATCH PUT slot {src}"
            elif src == dest:
                summary = f"Slot {src} NULL move (mark In-Use / Acquire)"
            else:
                summary = f"MOVE slot {src} -> {dest}"
            return PacketEvent(ts, "L2-LocoNet", "SLOT", self._slot_addr_str(src), summary, raw_hex)

        # Request Loco Address (0xBF)
        if op == 0xBF and len(pkt) == 4:
            addr = (pkt[1] << 7) | pkt[2]
            return PacketEvent(ts, "L2-LocoNet", "SLOT", str(addr), f"Request Loco Address {addr} (OPC_LOCO_ADR)", raw_hex)

        # Slot Read Data (0xE7) - Updates 20-slot DCS52 table
        if op == 0xE7 and len(pkt) >= 14:
            slot = pkt[2]
            stat = pkt[3]
            adr_lo = pkt[4]
            spd = pkt[5]
            dirf = pkt[6]
            adr_hi = pkt[9]
            loco_addr = (adr_hi << 7) | adr_lo

            status_code = (stat >> 4) & 0x03
            status_map = {0: "Free", 1: "Common", 2: "Idle", 3: "In-Use"}
            status_str = status_map[status_code]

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

            is_alert = False
            if slot in self.slots:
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
                )

            if self.active_slot_count >= 18:
                is_alert = True
                self.alerts.insert(0, f"[{ts}] High Slot Usage: {self.active_slot_count}/20 DCS52 slots active")

            summary = f"Slot {slot} Data: Loco {loco_addr} [{status_str}, {ss_str}-step, MU={consist_str}]"
            return PacketEvent(ts, "L2-LocoNet", "SLOT", str(loco_addr), summary, raw_hex, is_alert=is_alert)

        return PacketEvent(ts, "L2-LocoNet", "OTHER", "-", f"Opcode 0x{op:02X} ({len(pkt)} bytes)", raw_hex, is_idle=True)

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
