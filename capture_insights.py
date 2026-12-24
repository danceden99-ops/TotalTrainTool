"""Plain-language findings drawn from what the capture already sees: stuck commands, refused slot requests,
locomotives being driven together, connection outages and their context.

Everything here only reads. Nothing is ever sent to the command station, JMRI or a throttle. The trackers are pure
logic with an injectable clock so that they can be tested by replaying a saved capture.
"""
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set, Tuple

Emit = Callable[..., None]           # emit(severity, category, key, message, ref="")
Who = Callable[[int], str]           # slot number -> readable name


def packet_bytes(raw_hex: str) -> List[int]:
    try:
        return [int(h, 16) for h in raw_hex.split()]
    except ValueError:
        return []


# ============================================================================ stuck commands
STUCK_GAP_S = 2.5            # repeats closer together than this belong to one run
STUCK_COUNT = 10             # this many identical commands ...
STUCK_SPAN_S = 8.0           # ... over at least this long
STUCK_REMIND_S = 300.0       # while it goes on, say so again this often
STUCK_QUIET_S = 60.0         # once reported, only this much silence ends it (stuck senders pause and resume)
REFUSED_REPEAT_S = 60.0      # the same refusal is reported at most this often, with a count


@dataclass
class _Run:
    first: float
    last: float
    count: int = 1
    reported: float = 0.0    # time of the last report (0 = not reported yet)


class StuckCommandDetector:
    """A throttle normally repeats an unchanged command only every several tens of seconds. The same STOP, E-STOP or
    slot request arriving every second or so means something is stuck on that slot."""

    def __init__(self, emit: Emit, who: Who) -> None:
        self.emit, self.who = emit, who
        self.runs: Dict[Tuple[int, int, int], _Run] = {}

    @staticmethod
    def _key(b: List[int]) -> Optional[Tuple[int, int, int]]:
        if len(b) != 4:
            return None
        if b[0] == 0xA0 and b[2] <= 1:                    # STOP / E-STOP
            return (b[0], b[1], b[2])
        if b[0] == 0xBA and b[1] == b[2] and b[1] != 0:   # NULL move: "give me this slot"
            return (b[0], b[1], b[2])
        return None

    @staticmethod
    def _what(key: Tuple[int, int, int]) -> str:
        if key[0] == 0xBA:
            return "a request to take the slot"
        return "E-STOP" if key[2] == 1 else "STOP"

    def on_packet(self, b: List[int], now: float) -> None:
        key = self._key(b)
        if key is None:
            return
        run = self.runs.get(key)
        if run is None or now - run.last > (STUCK_QUIET_S if run.reported else STUCK_GAP_S):
            if run is not None:
                self._finish(key, run)
            self.runs[key] = _Run(now, now)
            return
        run.last, run.count = now, run.count + 1
        if run.count < STUCK_COUNT or now - run.first < STUCK_SPAN_S:
            return
        if run.reported and now - run.reported < STUCK_REMIND_S:
            return
        run.reported = now
        every = (now - run.first) / (run.count - 1)
        self.emit("warning", "stuck", f"stuck:{key[0]}:{key[1]}",
                  f"Stuck command: {self.who(key[1])} is being sent {self._what(key)} about every {every:.1f} s "
                  f"({run.count} times in {int(now - run.first)} s). A throttle, app or program is stuck on it: release "
                  "this locomotive everywhere.")

    def _finish(self, key: Tuple[int, int, int], run: _Run) -> None:
        if run.reported:
            self.emit("info", "stuck", f"stuck-end:{key[0]}:{key[1]}",
                      f"Stuck command ended: {self.who(key[1])} was sent {self._what(key)} {run.count} times over "
                      f"{int(run.last - run.first)} s")

    def tick(self, now: float) -> None:
        for key, run in list(self.runs.items()):
            if now - run.last > (STUCK_QUIET_S if run.reported else STUCK_GAP_S):
                del self.runs[key]
                self._finish(key, run)

    def flush(self) -> None:
        for key, run in list(self.runs.items()):
            self._finish(key, run)
        self.runs.clear()

    def active(self) -> List[int]:
        return sorted({k[1] for k, r in self.runs.items() if r.reported})


# ============================================================================ refused requests
class RefusedRequestDetector:
    """A Long Acknowledge with code 0 is the command station saying no. Say which locomotive it was about."""
    REQUESTS = {0xBA: "take or move the slot of", 0xB9: "add to a consist"}

    def __init__(self, emit: Emit, who: Who) -> None:
        self.emit, self.who = emit, who
        self._last: Dict[int, int] = {}      # opcode -> slot asked about
        self._said: Dict[Tuple[int, int], Tuple[float, int]] = {}    # (opcode, slot) -> (when, held back since)

    def on_packet(self, b: List[int], now: float) -> None:
        if len(b) != 4:
            return
        if b[0] in self.REQUESTS:
            self._last[b[0]] = b[1]
        elif b[0] == 0xB4 and b[2] == 0:
            op = b[1] | 0x80
            slot = self._last.pop(op, None)
            if slot is None:
                return
            said, held = self._said.get((op, slot), (None, 0))
            if said is not None and now - said < REFUSED_REPEAT_S:
                self._said[(op, slot)] = (said, held + 1)
                return
            self._said[(op, slot)] = (now, 0)
            again = f" ({held + 1} times since the last report)" if held else ""
            self.emit("warning", "refused", f"refused:{op}:{slot}",
                      f"Command station refused a request to {self.REQUESTS[op]} {self.who(slot)}{again}")


# ============================================================================ locomotives driven together
TOGETHER_S = 0.35        # speed commands this close, with the same value, count as one instruction
JOIN_AFTER = 3           # ... this many times before two locomotives are treated as a group
LEAVE_AFTER = 3          # speed changes one gets and the other does not, before they are separated
SETTLE_S = 3.0           # wait for a new or changed group to settle before logging it
CRAWL_STEP = 7           # a group that never goes above this is crawling


@dataclass
class Group:
    members: Set[int]
    top: int = 0
    speed_changes: int = 0
    direction_changes: int = 0
    direction: str = ""
    logged: Set[int] = field(default_factory=set)
    changed_at: float = 0.0
    number: int = 0


class GroupTracker:
    """Finds locomotives that a throttle or app drives together (not a command-station MU) from their commands."""

    def __init__(self, emit: Emit, name: Callable[[int], str]) -> None:
        self.emit, self.name = emit, name
        self.slot_addr: Dict[int, int] = {}
        self.speed: Dict[int, int] = {}
        self.direction: Dict[int, str] = {}
        self.pairs: Dict[Tuple[int, int], int] = {}      # joins so far
        self.misses: Dict[Tuple[int, int], int] = {}
        self.groups: List[Group] = []
        self._recent: List[Tuple[float, int, int]] = []  # (time, address, speed) still waiting to be judged
        self._next = 1

    # ---- input
    def on_packet(self, b: List[int], now: float) -> None:
        if len(b) >= 14 and b[0] == 0xE7 and b[2] < 0x78:
            slot, addr = b[2], b[4] + 128 * b[9]
            old = self.slot_addr.get(slot)
            if old is not None and old != addr:
                self._forget(old, now)
            self.slot_addr[slot] = addr
            self.direction[addr] = "REV" if b[6] & 0x20 else "FWD"
            return
        if len(b) != 4 or b[0] not in (0xA0, 0xA1):
            return
        addr = self.slot_addr.get(b[1], 0)
        if addr <= 0:
            return
        if b[0] == 0xA1:
            new = "REV" if b[2] & 0x20 else "FWD"
            self.direction[addr] = new
            g = self.group_of(addr)
            if g and new != g.direction and all(self.direction.get(a) == new for a in g.members):
                if g.direction:
                    g.direction_changes += 1
                    self.emit("info", "consist", f"group-dir:{g.number}:{g.direction_changes}",
                              f"Group {g.number} ({self._names(g.members)}) direction changed to {new}")
                g.direction = new
            return
        self._judge(now)
        if self.speed.get(addr) != b[2]:
            self.speed[addr] = b[2]
            self._recent.append((now, addr, b[2]))

    def _judge(self, now: float) -> None:
        """Speed changes older than the window are complete: see who moved with whom."""
        while self._recent and now - self._recent[0][0] > TOGETHER_S:
            t0, _, spd = self._recent[0]
            burst = {a for t, a, s in self._recent if s == spd and t - t0 <= TOGETHER_S}
            self._recent = [(t, a, s) for t, a, s in self._recent if not (s == spd and t - t0 <= TOGETHER_S and a in burst)]
            self._apply(burst, spd, t0)

    def _apply(self, burst: Set[int], spd: int, now: float) -> None:
        if spd > 1:
            ordered = sorted(burst)
            for i, a in enumerate(ordered):
                for b in ordered[i + 1:]:
                    self.pairs[(a, b)] = self.pairs.get((a, b), 0) + 1
                    self.misses[(a, b)] = 0
        for pair in list(self.pairs):
            a, b = pair
            if (a in burst) != (b in burst):
                other = b if a in burst else a
                if self.speed.get(other) != spd:
                    self.misses[pair] = self.misses.get(pair, 0) + 1
                    if self.misses[pair] >= LEAVE_AFTER:
                        del self.pairs[pair]
                        self.misses.pop(pair, None)
        self._regroup(now)
        for g in self.groups:
            hit = g.members & burst
            if len(hit) >= 2 and spd > 1:
                g.speed_changes += 1
                g.top = max(g.top, spd)

    # ---- grouping
    def group_of(self, addr: int) -> Optional[Group]:
        return next((g for g in self.groups if addr in g.members), None)

    def _components(self) -> List[Set[int]]:
        adj: Dict[int, Set[int]] = {}
        for (a, b), n in self.pairs.items():
            if n >= JOIN_AFTER:
                adj.setdefault(a, set()).add(b)
                adj.setdefault(b, set()).add(a)
        out, seen = [], set()
        for start in sorted(adj):
            if start in seen:
                continue
            comp, stack = set(), [start]
            while stack:
                cur = stack.pop()
                if cur not in comp:
                    comp.add(cur)
                    stack.extend(adj[cur] - comp)
            seen |= comp
            out.append(comp)
        return out

    def _regroup(self, now: float) -> None:
        kept: List[Group] = []
        old = list(self.groups)
        for comp in self._components():
            match = max(old, key=lambda g: len(g.members & comp), default=None)
            if match is not None and match.members & comp:
                old.remove(match)
                if match.members != comp:
                    match.members, match.changed_at = set(comp), now
            else:
                dirs = {self.direction.get(a, "") for a in comp}
                match = Group(set(comp), direction=dirs.pop() if len(dirs) == 1 else "", changed_at=now,
                              number=self._next, top=max(self.speed.get(a, 0) for a in comp))
                self._next += 1
            kept.append(match)
        for gone in old:
            self._ended(gone)
        self.groups = kept

    def _forget(self, addr: int, now: float) -> None:
        for pair in [p for p in self.pairs if addr in p]:
            del self.pairs[pair]
            self.misses.pop(pair, None)
        self.speed.pop(addr, None)
        self._recent = [r for r in self._recent if r[1] != addr]
        self._regroup(now)

    # ---- output
    def _names(self, members: Set[int]) -> str:
        return ", ".join(self.name(a) for a in sorted(members))

    def describe(self, g: Group) -> str:
        parts = ", ".join(f"{self.name(a)} step {self.speed.get(a, 0)} {self.direction.get(a, '?')}"
                          for a in sorted(g.members))
        return f"group {g.number}: {parts}"

    def _log_group(self, g: Group) -> None:
        if not g.logged:
            msg = f"Driven together (group {g.number}): {self._names(g.members)}"
        else:
            added, left = g.members - g.logged, g.logged - g.members
            bits = ([f"joined: {self._names(added)}"] if added else []) + \
                   ([f"no longer following: {self._names(left)}"] if left else [])
            msg = f"Group {g.number} {'; '.join(bits)}. Now: {self._names(g.members)}"
        dirs = {a: self.direction.get(a) for a in g.members if self.direction.get(a)}
        if len(set(dirs.values())) > 1:
            rev = {a for a, d in dirs.items() if d == "REV"}
            msg += f". Mixed directions, reverse: {self._names(rev)} (right only if those units face the other way)"
        severity = "warning" if (g.logged - g.members) else "info"
        g.logged = set(g.members)
        self.emit(severity, "consist", f"group:{g.number}:{len(g.members)}:{sum(g.members)}", msg)

    def _ended(self, g: Group) -> None:
        if not g.logged:
            return
        crawl = f". It never went above step {CRAWL_STEP}, a crawl at which stalls are common" \
            if 1 < g.top <= CRAWL_STEP else ""
        self.emit("info", "consist", f"group-end:{g.number}",
                  f"Group {g.number} ended ({self._names(g.logged)}): top speed step {g.top}, "
                  f"{g.speed_changes} speed changes, {g.direction_changes} direction changes{crawl}")

    def tick(self, now: float) -> None:
        self._judge(now)
        for g in self.groups:
            if g.members != g.logged and now - g.changed_at >= SETTLE_S:
                self._log_group(g)

    def flush(self) -> None:
        for g in self.groups:
            self._ended(g)
        self.groups, self._recent = [], []
        self.pairs.clear()
        self.misses.clear()


# ============================================================================ connection outages
def duration_text(seconds: float) -> str:
    s = int(round(seconds))
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} min {s} s"
    h, m = divmod(m, 60)
    return f"{h} h {m} min"


class OutageTracker:
    """Times each loss of a live connection. A source that never connected, or that the user stopped, is not one."""

    def __init__(self, emit: Emit, clock: Callable[[], float]) -> None:
        self.emit, self.clock = emit, clock
        self.up: Set[str] = set()
        self.down: Dict[str, float] = {}
        self._n = 0

    def status(self, source: str, status: str) -> bool:
        """Feed every status change. Returns True when an outage has just started."""
        if status.startswith("Connected"):
            self.up.add(source)
            since = self.down.pop(source, None)
            if since is not None:
                self._n += 1
                self.emit("info", "outage", f"back:{source}:{self._n}",
                          f"{source} connection restored after {duration_text(self.clock() - since)}")
            return False
        lost = status.startswith(("Waiting for", "Error")) or "closed by server" in status.lower()
        if lost and source in self.up:
            self.up.discard(source)
            self.down[source] = self.clock()
            self._n += 1
            self.emit("warning", "outage", f"lost:{source}:{self._n}", f"{source} connection lost")
            return True
        return False

    def stop(self) -> None:
        for source, since in list(self.down.items()):
            self._n += 1
            self.emit("info", "outage", f"stopped:{source}:{self._n}",
                      f"Capture stopped while {source} was still down (down for {duration_text(self.clock() - since)})")
        self.down.clear()
        self.up.clear()


SLEEP_GAP_S = 30.0


class SleepDetector:
    """The half-second background tick cannot normally be 30 s late unless the PC slept (or was badly stalled)."""

    def __init__(self) -> None:
        self.last: Optional[float] = None
        self.resumed_at: Optional[float] = None
        self.gap = 0.0

    def tick(self, wall: float) -> float:
        """Returns the length of a gap that has just ended, or 0."""
        gap = 0.0 if self.last is None else wall - self.last
        self.last = wall
        if gap < SLEEP_GAP_S:
            return 0.0
        self.resumed_at, self.gap = wall, gap
        return gap


def port_open(host: str, port: int, timeout: float = 1.0) -> bool:
    """Connect and close at once, sending nothing."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def java_running() -> Optional[bool]:
    """Whether a Java program (which JMRI is) is running on this Windows PC. None when it cannot be told."""
    if not sys.platform.startswith("win"):
        return None
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.lower()
    except Exception:
        return None
    return '"javaw.exe"' in out or '"java.exe"' in out


def drop_context(host: str, web_port: int, slept_s: float = 0.0,
                 probe: Callable[[str, int], bool] = port_open,
                 java: Callable[[], Optional[bool]] = java_running) -> str:
    """One sentence about why a JMRI connection might have closed. Only for a server on this PC."""
    facts = []
    if slept_s:
        facts.append(f"this PC had just resumed after {duration_text(slept_s)} asleep or stalled")
    if host in ("127.0.0.1", "localhost", "::1"):
        running = java()
        if running is not None:
            facts.append("a Java program (JMRI is one) is still running" if running
                         else "no Java program is running, so JMRI has closed")
        facts.append(f"JMRI's web port {web_port} is {'still answering' if probe(host, web_port) else 'not answering'}")
    return "; ".join(facts) if facts else "no further detail available (the server is on another device)"


# ============================================================================ all packet detectors together
class CaptureInsights:
    def __init__(self, emit: Emit, slot_who: Who, loco_name: Callable[[int], str]) -> None:
        def who(slot: int) -> str:
            # Slots above the decoder's table are only known from the slot data seen here.
            addr = self.groups.slot_addr.get(slot, 0)
            return f"{loco_name(addr)} [slot {slot}]" if addr > 0 else slot_who(slot)

        self.stuck = StuckCommandDetector(emit, who)
        self.refused = RefusedRequestDetector(emit, who)
        self.groups = GroupTracker(emit, loco_name)

    def on_packet(self, raw_hex: str, now: float) -> None:
        b = packet_bytes(raw_hex)
        if b:
            self.groups.on_packet(b, now)
            self.stuck.on_packet(b, now)
            self.refused.on_packet(b, now)

    def tick(self, now: float) -> None:
        self.stuck.tick(now)
        self.groups.tick(now)

    def flush(self) -> None:
        self.stuck.flush()
        self.groups.flush()

    def moving(self, limit: int = 8) -> str:
        """The locomotives last commanded to a moving speed, for stamping onto a marked problem."""
        g = self.groups
        items = [f"{g.name(a)} step {s} {g.direction.get(a, '?')}" for a, s in sorted(g.speed.items()) if s > 1]
        return ", ".join(items[:limit]) + (f" and {len(items) - limit} more" if len(items) > limit else "")
