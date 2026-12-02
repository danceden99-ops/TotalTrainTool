import asyncio
import logging
import threading
import time
from datetime import datetime
from typing import Callable, List, Optional, Tuple
import serial

from loconet_decoder import PacketEvent
from retry_policy import RETRY_INTERVAL_S, RETRY_WINDOW_S, RetryWindow, abandoned_message, waiting_status

log = logging.getLogger("totaltraintool")


class DirectUSBTransport:
    """Strictly passive read-only LocoNet listener over Windows USB COM port (DCS52/PR4).

    If the port cannot be opened (JMRI or another program holds it, or it is unplugged) it keeps trying every few
    seconds for a limited time, then gives up and tells the user. Only one program can hold a COM port at a time.
    """

    def __init__(
        self,
        port: str,
        baud: int,
        rtscts: bool,
        on_packet: Callable[[bytes], None],
        on_status: Callable[[str], None],
        loop: asyncio.AbstractEventLoop,
        on_abandon: Optional[Callable[[str, str], None]] = None,
        retry_interval: float = RETRY_INTERVAL_S,
        retry_window: float = RETRY_WINDOW_S,
    ) -> None:
        self.port = port
        self.baud = baud
        self.rtscts = rtscts
        self.on_packet = on_packet
        self.on_status = on_status
        self.on_abandon = on_abandon
        self.loop = loop
        self.retry_interval = retry_interval
        self.retry_window = retry_window
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _post(self, status: str) -> None:
        self.loop.call_soon_threadsafe(self.on_status, status)

    def _run(self) -> None:
        retry = RetryWindow(self.retry_interval, self.retry_window)
        what = f"the USB port {self.port}"
        while not self._stop_event.is_set():
            connected, err = self._session()
            if self._stop_event.is_set():
                break
            if connected:
                retry.reset()
            d = retry.failure()
            if d.log_it:
                log.info("L2 USB %s (%s), attempt %d, %d s into the retry window",
                         "connection lost" if connected else "not available", err or "closed", d.attempt, int(d.elapsed))
            if d.give_up:
                msg = abandoned_message(what, self.retry_window)
                log.warning("L2 USB retry abandoned after %d attempts: %s", d.attempt, msg)
                self._post("Gave up waiting for the USB port")
                if self.on_abandon:
                    self.loop.call_soon_threadsafe(self.on_abandon, "L2 USB", msg)
                return
            self._post(waiting_status(what, self.retry_window))
            self._stop_event.wait(d.wait)
        self._post("Disconnected")

    def _session(self) -> Tuple[bool, str]:
        """One open-and-read session. Returns (was connected, error class name)."""
        connected = False
        try:
            with serial.Serial(
                port=self.port,
                baudrate=self.baud,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                rtscts=self.rtscts,
                timeout=0.2,
            ) as ser:
                connected = True
                self._post(f"Connected (USB {self.port} @ {self.baud})")
                buf = bytearray()
                expected_len: Optional[int] = None

                while not self._stop_event.is_set():
                    chunk = ser.read(64)
                    if not chunk:
                        continue
                    for byte in chunk:
                        if byte >= 0x80:
                            buf = bytearray([byte])
                            code = (byte >> 5) & 0x03
                            expected_len = {0: 2, 1: 4, 2: 6, 3: None}[code]
                        elif buf:
                            buf.append(byte)
                            if expected_len is None and len(buf) == 2:
                                expected_len = byte
                            if expected_len and len(buf) == expected_len:
                                pkt = bytes(buf)
                                self.loop.call_soon_threadsafe(self.on_packet, pkt)
                                buf.clear()
                                expected_len = None
            return connected, ""
        except Exception as exc:
            return connected, type(exc).__name__


class LocoNetOverTcpTransport:
    """Strictly passive read-only listener for JMRI LocoNetOverTcp (default port 1234).

    If JMRI is not running yet it keeps trying every few seconds for a limited time (so TotalTrainTool can start
    first at Windows sign-in), then gives up and tells the user. A lost connection starts a new retry window.
    """

    def __init__(
        self,
        host: str,
        port: int,
        on_packet: Callable[[bytes], None],
        on_status: Callable[[str], None],
        on_abandon: Optional[Callable[[str, str], None]] = None,
        retry_interval: float = RETRY_INTERVAL_S,
        retry_window: float = RETRY_WINDOW_S,
    ) -> None:
        self.host = host
        self.port = port
        self.on_packet = on_packet
        self.on_status = on_status
        self.on_abandon = on_abandon
        self.retry_interval = retry_interval
        self.retry_window = retry_window
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        retry = RetryWindow(self.retry_interval, self.retry_window)
        what = f"JMRI LocoNetOverTcp at {self.host}:{self.port}"
        abandoned = False
        try:
            self.on_status(f"Connecting to {self.host}:{self.port}...")
            while True:
                connected, err = await self._session()
                if connected:
                    retry.reset()
                d = retry.failure()
                if d.log_it:
                    log.info("L2 TCP %s (%s), attempt %d, %d s into the retry window",
                             "connection lost" if connected else "not available", err or "closed by server",
                             d.attempt, int(d.elapsed))
                if d.give_up:
                    abandoned = True
                    msg = abandoned_message(what, self.retry_window)
                    log.warning("L2 TCP retry abandoned after %d attempts: %s", d.attempt, msg)
                    self.on_status("Gave up waiting for JMRI LocoNetOverTcp")
                    if self.on_abandon:
                        self.on_abandon("L2 TCP", msg)
                    return
                self.on_status(waiting_status("JMRI LocoNetOverTcp", self.retry_window))
                await asyncio.sleep(d.wait)
        except asyncio.CancelledError:
            pass
        finally:
            if not abandoned:
                self.on_status("Disconnected")

    async def _session(self) -> Tuple[bool, str]:
        """One connect-and-read session. Returns (was connected, error class name)."""
        writer = None
        connected = False
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), timeout=5.0
            )
            connected = True
            self.on_status(f"Connected (JMRI TCP {self.host}:{self.port})")
            while True:
                line = await reader.readline()
                if not line:
                    break
                text = line.decode("ascii", errors="ignore").strip()
                if text.startswith("RECEIVE "):
                    hex_parts = text[8:].split()
                    try:
                        pkt = bytes(int(h, 16) for h in hex_parts)
                        self.on_packet(pkt)
                    except ValueError:
                        continue
            return connected, ""
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return connected, type(exc).__name__
        finally:
            if writer:
                writer.close()


class SimulatorTransport:
    """Scripted DCS52 scenario for offline testing of the 2.x operating-board features.

    One ~2.5 minute cycle repeats: a transponded run through zones 1-3 (ending with loss of transponding),
    a steal / contention burst, consist link conflicts, a speed-step edit, a power cycle, an uncommanded
    occupancy event, and a slot-exhaustion ramp ending in SLOTMAX.
    """

    def __init__(
        self,
        on_packet: Callable[[bytes], None],
        on_status: Callable[[str], None],
    ) -> None:
        self.on_packet = on_packet
        self.on_status = on_status
        self._task: Optional[asyncio.Task] = None

    # ---------------------------------------------------------------- packet builders
    @staticmethod
    def _with_chk(data: List[int]) -> bytes:
        chk = 0xFF
        for b in data:
            chk ^= b
        return bytes(data + [chk])

    @staticmethod
    def _slot(slot: int, addr: int, stat: int = 0x33, spd: int = 0, dirf: int = 0x10) -> bytes:
        return SimulatorTransport._with_chk(
            [0xE7, 0x0E, slot, stat, addr & 0x7F, spd, dirf, 0x07, 0x00, addr >> 7, 0x00, 0x00, 0x00]
        )

    @staticmethod
    def _sensor(n: int, occupied: bool) -> bytes:
        raw = n - 1
        in2 = 0x40 | ((raw & 1) << 5) | (0x10 if occupied else 0) | ((raw >> 8) & 0x0F)
        return SimulatorTransport._with_chk([0xB2, (raw >> 1) & 0x7F, in2])

    @staticmethod
    def _transpond(zone: int, loco: int, present: bool) -> bytes:
        z = zone - 1
        d1 = (0x20 if present else 0) | ((z >> 7) & 0x1F)
        d3, d4 = (0x7D, loco) if loco < 128 else ((loco >> 7) & 0x7F, loco & 0x7F)
        return SimulatorTransport._with_chk([0xD0, d1, z & 0x7F, d3, d4])

    @staticmethod
    def _switch(addr: int, closed: bool, on: bool) -> bytes:
        sw = addr - 1
        sw2 = ((sw >> 7) & 0x0F) | (0x20 if closed else 0) | (0x10 if on else 0)
        return SimulatorTransport._with_chk([0xB0, sw & 0x7F, sw2])

    def _cycle(self) -> List[Tuple[float, List[bytes]]]:
        c, S = self._with_chk, SimulatorTransport
        steps: List[Tuple[float, List[bytes]]] = []

        def add(delay: float, *pkts: bytes) -> None:
            steps.append((delay, list(pkts)))

        # A. Transponded run, ends outside detection while still moving (-> transponding-loss alert)
        add(1.0, c([0xA0, 4, 40]))
        add(1.0, S._transpond(1, 4014, True), S._sensor(1, True))
        add(1.5, S._switch(14, False, True), S._switch(14, False, False))
        add(1.5, S._sensor(1, False), S._transpond(1, 4014, False), S._transpond(2, 4014, True), S._sensor(2, True))
        add(1.5, S._switch(14, True, True), S._switch(14, True, False))
        add(1.5, S._sensor(2, False), S._transpond(2, 4014, False), S._transpond(3, 4014, True), S._sensor(3, True))
        add(1.5, S._sensor(3, False), S._transpond(3, 4014, False))
        for _ in range(23):
            add(1.0, c([0xA0, 4, 40]))
        add(1.0, c([0xA0, 4, 0]))
        # B. Steal burst on slot 4 (-> steal + contention alerts)
        for _ in range(3):
            add(2.0, c([0xBA, 4, 4]))
        # C. Consist link, conflicting re-link, unlink
        add(1.5, c([0xB9, 3, 2]))
        add(2.0, c([0xB9, 3, 4]))
        add(1.5, c([0xB8, 3, 4]))
        # F. Speed-step status edit on slot 1 and back
        add(1.5, c([0xB5, 1, 0x32]))
        add(1.5, c([0xB5, 1, 0x33]))
        # G. Power cycle
        add(1.5, c([0x82]))
        add(3.0, c([0x83]))
        # D. Quiet period, then occupancy with nothing commanded (-> uncommanded occupancy alert)
        for _ in range(12):
            add(1.0)
        add(5.0, S._sensor(7, True))
        add(3.0, S._sensor(7, False))
        # E. Slot exhaustion ramp, SLOTMAX, then recovery
        for s in range(5, 21):
            add(0.4, S._slot(s, 200 + s))
        add(2.0, c([0xB4, 0x3F, 0x00]))
        for s in range(20, 4, -1):
            add(0.3, c([0xB5, s, 0x03]))
        add(6.0)
        return steps

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        self.on_status("Connected (Simulator Mode)")
        try:
            self.on_packet(self._with_chk([0x83]))
            seed_slots = [
                (1, 3, 0x33, 0, 0x10),          # factory-default address 3
                (2, 4165, 0x3B, 42, 0x11),      # TOP of a consist
                (3, 658, 0x73, 42, 0x00),       # consist sub-member
                (4, 4014, 0x33, 0, 0x10),       # the "transponded" loco
            ]
            for slot, addr, stat, spd, dirf in seed_slots:
                self.on_packet(self._slot(slot, addr, stat, spd, dirf))
            for n in (1, 2, 3, 7):
                self.on_packet(self._sensor(n, False))

            cycle = self._cycle()
            while True:
                for delay, packets in cycle:
                    for p in packets:
                        self.on_packet(p)
                    await asyncio.sleep(delay)
        except asyncio.CancelledError:
            pass
        finally:
            self.on_status("Disconnected")


class WiThrottlePassiveMonitor:
    """Passive Layer 3 TCP listener for LNWI (192.168.7.1:12090) or JMRI WiThrottle.

    Sends nothing: it only reads whatever the server pushes to this connection.
    Note it still occupies one of the LNWI's client connections while connected.
    """

    REJECT_WINDOW_S = 5.0

    def __init__(
        self,
        host: str,
        port: int,
        on_event: Callable[[PacketEvent], None],
        on_metrics: Callable[[dict], None],
        on_abandon: Optional[Callable[[str, str], None]] = None,
        retry_interval: float = RETRY_INTERVAL_S,
        retry_window: float = RETRY_WINDOW_S,
    ) -> None:
        self.host = host
        self.port = port
        self.on_event = on_event
        self.on_metrics = on_metrics
        self.on_abandon = on_abandon
        self.retry_interval = retry_interval
        self.retry_window = retry_window
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        """Connect, and if the server is not there (or the link drops) retry for a limited time."""
        metrics = {
            "status": f"Connecting to {self.host}:{self.port}...",
            "server_version": "-",
            "server_type": "-",
            "heartbeat_sec": "-",
            "track_power": "-",
            "latency_ms": "-",
            "rejected": False,
        }
        self.on_metrics(metrics)
        retry = RetryWindow(self.retry_interval, self.retry_window)
        what = f"the WiThrottle server at {self.host}:{self.port}"
        while True:
            connected, rejected = await self._session(metrics)
            if rejected:
                # An LNWI at its client limit closes the connection at once. Retrying will not help until the
                # user frees a device, so stop here and keep the "possible LNWI client limit" status.
                return
            if connected:
                retry.reset()
            d = retry.failure()
            if d.log_it:
                log.info("L3 WiThrottle %s, attempt %d, %d s into the retry window",
                         "connection lost" if connected else "not available", d.attempt, int(d.elapsed))
            if d.give_up:
                msg = abandoned_message(what, self.retry_window)
                log.warning("L3 WiThrottle retry abandoned after %d attempts: %s", d.attempt, msg)
                metrics["status"] = "Gave up waiting for the WiThrottle server"
                metrics["rejected"] = False
                self.on_metrics(metrics)
                if self.on_abandon:
                    self.on_abandon("L3 WiThrottle", msg)
                return
            metrics["status"] = waiting_status("the WiThrottle server", self.retry_window)
            metrics["rejected"] = False
            self.on_metrics(metrics)
            await asyncio.sleep(d.wait)

    async def _session(self, metrics: dict) -> Tuple[bool, bool]:
        """One connect-and-read session. Returns (was connected, rejected by the server at once)."""
        writer = None
        connected = False
        rejected = False
        lines_rx = 0
        try:
            t0 = time.perf_counter()
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), timeout=5.0
            )
            connected_at = time.perf_counter()
            connected = True
            metrics["latency_ms"] = f"{(connected_at - t0) * 1000:.1f} ms"
            metrics["status"] = f"Connected ({self.host}:{self.port})"
            self.on_metrics(metrics)

            while True:
                line = await reader.readline()
                if not line:
                    # Server closed the socket. Closing straight away with no data is how an LNWI at its
                    # client limit behaves, but this is a heuristic - it cannot be confirmed passively.
                    if lines_rx == 0 and (time.perf_counter() - connected_at) < self.REJECT_WINDOW_S:
                        metrics["status"] = "Closed by server immediately (possible LNWI client limit)"
                        metrics["rejected"] = True
                        rejected = True
                    else:
                        metrics["status"] = "Disconnected (closed by server)"
                    self.on_metrics(metrics)
                    break
                msg = line.decode("utf-8", errors="ignore").strip()
                if not msg:
                    continue
                lines_rx += 1
                ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                if msg.startswith("VN"):
                    metrics["server_version"] = msg[2:]
                elif msg.startswith("HT"):
                    metrics["server_type"] = msg[2:]
                elif msg.startswith("*"):
                    metrics["heartbeat_sec"] = f"{msg[1:]} s"
                elif msg.startswith("PPA"):
                    pwr = {"0": "OFF", "1": "ON", "2": "Unknown"}.get(msg[3:4], msg)
                    metrics["track_power"] = pwr
                self.on_metrics(metrics)
                self.on_event(
                    PacketEvent(ts, "L3-WiThrottle", "WITHROTTLE", "-", msg, msg.encode().hex(" ").upper())
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if connected:
                metrics["status"] = f"Error: {exc}"
                self.on_metrics(metrics)
            # Not connected: the retry loop reports "Waiting..." and, after the window, "Gave up...". The status is
            # not changed on every failed attempt, so the program log is not filled with repeats.
        finally:
            if writer:
                writer.close()
            if metrics["status"].startswith("Connected"):
                metrics["status"] = "Disconnected"
                self.on_metrics(metrics)
        return connected, rejected
