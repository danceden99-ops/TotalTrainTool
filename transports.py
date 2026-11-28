import asyncio
import random
import threading
import time
from datetime import datetime
from typing import Callable, Optional
import serial

from loconet_decoder import PacketEvent


class DirectUSBTransport:
    """Strictly passive read-only LocoNet listener over Windows USB COM port (DCS52/PR4)."""

    def __init__(
        self,
        port: str,
        baud: int,
        rtscts: bool,
        on_packet: Callable[[bytes], None],
        on_status: Callable[[str], None],
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self.port = port
        self.baud = baud
        self.rtscts = rtscts
        self.on_packet = on_packet
        self.on_status = on_status
        self.loop = loop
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

    def _run(self) -> None:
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
                self.loop.call_soon_threadsafe(self.on_status, f"Connected (USB {self.port} @ {self.baud})")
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
        except Exception as exc:
            self.loop.call_soon_threadsafe(self.on_status, f"USB Error: {exc}")
        finally:
            self.loop.call_soon_threadsafe(self.on_status, "Disconnected")


class LocoNetOverTcpTransport:
    """Strictly passive read-only listener for JMRI LocoNetOverTcp (default port 1234)."""

    def __init__(
        self,
        host: str,
        port: int,
        on_packet: Callable[[bytes], None],
        on_status: Callable[[str], None],
    ) -> None:
        self.host = host
        self.port = port
        self.on_packet = on_packet
        self.on_status = on_status
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        writer = None
        try:
            self.on_status(f"Connecting to {self.host}:{self.port}...")
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), timeout=5.0
            )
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
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.on_status(f"TCP Error: {exc}")
        finally:
            if writer:
                writer.close()
            self.on_status("Disconnected")


class SimulatorTransport:
    """Generates realistic DCS52 LocoNet frames for offline UI testing."""

    def __init__(
        self,
        on_packet: Callable[[bytes], None],
        on_status: Callable[[str], None],
    ) -> None:
        self.on_packet = on_packet
        self.on_status = on_status
        self._task: Optional[asyncio.Task] = None

    @staticmethod
    def _with_chk(data: list[int]) -> bytes:
        chk = 0xFF
        for b in data:
            chk ^= b
        return bytes(data + [chk])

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
                (1, 0x33, 3, 0, 0x10, 0),
                (2, 0x3B, 0x45, 42, 0x11, 0x20),
                (3, 0x73, 0x12, 42, 0x00, 0x05),
            ]
            for slot, stat, adr_lo, spd, dirf, adr_hi in seed_slots:
                pkt = self._with_chk([0xE7, 0x0E, slot, stat, adr_lo, spd, dirf, 0x07, 0x00, adr_hi, 0x00, 0x00, 0x00])
                self.on_packet(pkt)

            step = 0
            while True:
                await asyncio.sleep(1.2)
                step += 1
                choice = step % 4
                if choice == 0:
                    spd = random.randint(10, 80)
                    self.on_packet(self._with_chk([0xA0, 1, spd]))
                elif choice == 1:
                    sw_num = random.choice([1, 2, 14, 17])
                    sw1 = (sw_num - 1) & 0x7F
                    sw2 = 0x30 if (step % 2 == 0) else 0x10
                    self.on_packet(self._with_chk([0xB0, sw1, sw2]))
                elif choice == 2:
                    dirf = random.choice([0x10, 0x11, 0x30, 0x14])
                    self.on_packet(self._with_chk([0xA1, 2, dirf]))
                else:
                    self.on_packet(self._with_chk([0xBF, 0x00, 0x03]))
        except asyncio.CancelledError:
            pass
        finally:
            self.on_status("Disconnected")


class WiThrottlePassiveMonitor:
    """Passive Layer 3 TCP listener for LNWI (192.168.7.1:12090) or JMRI WiThrottle."""

    def __init__(
        self,
        host: str,
        port: int,
        on_event: Callable[[PacketEvent], None],
        on_metrics: Callable[[dict], None],
    ) -> None:
        self.host = host
        self.port = port
        self.on_event = on_event
        self.on_metrics = on_metrics
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        writer = None
        metrics = {
            "status": f"Connecting to {self.host}:{self.port}...",
            "server_version": "-",
            "server_type": "-",
            "heartbeat_sec": "-",
            "track_power": "-",
            "latency_ms": "-",
        }
        self.on_metrics(metrics)
        try:
            t0 = time.perf_counter()
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), timeout=5.0
            )
            metrics["latency_ms"] = f"{(time.perf_counter() - t0) * 1000:.1f} ms"
            metrics["status"] = f"Connected ({self.host}:{self.port})"
            self.on_metrics(metrics)

            while True:
                line = await reader.readline()
                if not line:
                    break
                msg = line.decode("utf-8", errors="ignore").strip()
                if not msg:
                    continue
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
            pass
        except Exception as exc:
            metrics["status"] = f"Error / Full (check 4-device LNWI limit): {exc}"
            self.on_metrics(metrics)
        finally:
            if writer:
                writer.close()
            if metrics["status"].startswith("Connected"):
                metrics["status"] = "Disconnected"
                self.on_metrics(metrics)
