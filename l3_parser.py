"""Passive WiThrottle (Layer 3) message interpreter used for L2<->L3 state correlation.

STATUS: UNVERIFIED against a real LNWI / JMRI capture. Message formats follow the published WiThrottle
protocol notes (PPA power, PTA/PTL turnouts). Everything here only *reads* text the server already sent;
no data is ever transmitted. Adjust the patterns once a real capture is available.
"""
import re
from typing import Dict, List, Tuple

_STATE_DIGITS = {"2": "CLOSED", "4": "THROWN"}     # WiThrottle turnout list/update state codes (1 = unknown)
_STATE_LETTERS = {"C": "CLOSED", "T": "THROWN"}
_PTA = re.compile(r"^PTA([0-9CTct])(\S+)$")
_TRAILING_NUM = re.compile(r"(\d+)$")


def _addr_from_sysname(sysname: str) -> int:
    m = _TRAILING_NUM.search(sysname)
    return int(m.group(1)) if m else 0


def parse(msg: str) -> List[Tuple[str, dict]]:
    """Return a list of (kind, data) tuples. Kinds: L3_POWER, L3_TURNOUT, L3_TURNOUT_LIST."""
    out: List[Tuple[str, dict]] = []
    msg = msg.strip()
    if msg.startswith("PPA"):
        state = {"0": "OFF", "1": "ON"}.get(msg[3:4])
        if state:
            out.append(("L3_POWER", {"state": state}))
    elif msg.startswith("PTA"):
        m = _PTA.match(msg)
        if m:
            ch, sysname = m.group(1), m.group(2)
            state = _STATE_DIGITS.get(ch) or _STATE_LETTERS.get(ch.upper())
            addr = _addr_from_sysname(sysname)
            if state and addr:
                out.append(("L3_TURNOUT", {"addr": addr, "state": state}))
    elif msg.startswith("PTL"):
        table: Dict[int, str] = {}
        body = msg[3:]
        for entry in body.split("]\\["):
            parts = entry.strip("]\\[").split("}|{")
            if len(parts) >= 3:
                addr = _addr_from_sysname(parts[0])
                state = _STATE_DIGITS.get(parts[-1].strip())
                if addr and state:
                    table[addr] = state
        if table:
            out.append(("L3_TURNOUT_LIST", {"turnouts": table}))
    return out
