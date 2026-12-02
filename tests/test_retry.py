"""Retry-and-give-up behaviour of the capture connections (fake clock and local test servers; no real hardware)."""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import retry_policy
import transports
from retry_policy import RetryWindow


class RetryWindowTests(unittest.TestCase):
    def test_gives_up_after_the_window_and_logs_sparingly(self) -> None:
        t = [0.0]
        w = RetryWindow(clock=lambda: t[0])
        decisions = []
        while True:
            d = w.failure()
            decisions.append(d)
            if d.give_up:
                break
            t[0] += d.wait
        self.assertEqual(decisions[-1].elapsed, 300.0)
        self.assertEqual(len(decisions), 61)             # attempts at 0, 5, ... 300 s
        logged = [d.attempt for d in decisions if d.log_it]
        self.assertEqual(logged, [1, 10, 20, 30, 40, 50, 60, 61])

    def test_success_starts_a_fresh_window(self) -> None:
        t = [0.0]
        w = RetryWindow(clock=lambda: t[0])
        w.failure()
        t[0] = 200.0
        w.reset()
        t[0] = 250.0
        d = w.failure()
        self.assertEqual((d.attempt, d.elapsed, d.give_up), (1, 0.0, False))

    def test_texts(self) -> None:
        self.assertEqual(retry_policy.window_text(300), "5 minutes")
        self.assertEqual(retry_policy.window_text(60), "1 minute")
        self.assertIn("Gave up looking for JMRI", retry_policy.abandoned_message("JMRI"))
        self.assertIn("5 minutes", retry_policy.waiting_status("JMRI"))


def _free_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class TcpRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_gives_up_and_tells_the_user(self) -> None:
        statuses, abandoned = [], []
        tr = transports.LocoNetOverTcpTransport("127.0.0.1", _free_port(), lambda p: None, statuses.append,
                                                on_abandon=lambda src, msg: abandoned.append((src, msg)),
                                                retry_interval=0.05, retry_window=0.3)
        tr.start()
        await asyncio.wait_for(tr._task, 5)
        self.assertEqual(len(abandoned), 1)
        self.assertIn("Gave up looking for JMRI LocoNetOverTcp", abandoned[0][1])
        self.assertEqual(statuses[-1], "Gave up waiting for JMRI LocoNetOverTcp")
        waiting = [s for s in statuses if s.startswith("Waiting")]
        self.assertTrue(waiting)
        self.assertEqual(len(set(waiting)), 1)            # constant text, so the program log records it once
        self.assertNotIn("Disconnected", statuses)

    async def test_connects_when_jmri_starts_late(self) -> None:
        port = _free_port()
        statuses, packets = [], []
        tr = transports.LocoNetOverTcpTransport("127.0.0.1", port, packets.append, statuses.append,
                                                retry_interval=0.05, retry_window=5)
        tr.start()
        await asyncio.sleep(0.2)                          # TotalTrainTool is up first; JMRI is not yet
        self.assertTrue(any(s.startswith("Waiting") for s in statuses))

        async def handle(reader, writer):
            writer.write(b"VERSION JMRI\r\nRECEIVE 83 7C\r\n")
            await writer.drain()
            await asyncio.sleep(0.3)
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", port)
        try:
            for _ in range(60):
                if packets:
                    break
                await asyncio.sleep(0.05)
        finally:
            tr.stop()
            server.close()
            await server.wait_closed()
        self.assertEqual(packets, [bytes([0x83, 0x7C])])
        self.assertTrue(any(s.startswith("Connected") for s in statuses))

    async def test_stop_is_clean(self) -> None:
        statuses, abandoned = [], []
        tr = transports.LocoNetOverTcpTransport("127.0.0.1", _free_port(), lambda p: None, statuses.append,
                                                on_abandon=lambda *a: abandoned.append(a), retry_interval=0.05,
                                                retry_window=5)
        tr.start()
        await asyncio.sleep(0.2)
        tr.stop()
        await asyncio.sleep(0.1)
        self.assertEqual(statuses[-1], "Disconnected")
        self.assertEqual(abandoned, [])


class WiThrottleRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_gives_up_when_nothing_is_listening(self) -> None:
        metrics, abandoned = [], []
        m = transports.WiThrottlePassiveMonitor("127.0.0.1", _free_port(), lambda e: None,
                                                lambda d: metrics.append(dict(d)),
                                                on_abandon=lambda s, msg: abandoned.append(msg),
                                                retry_interval=0.05, retry_window=0.3)
        m.start()
        await asyncio.wait_for(m._task, 5)
        self.assertEqual(len(abandoned), 1)
        self.assertEqual(metrics[-1]["status"], "Gave up waiting for the WiThrottle server")
        self.assertFalse(any(x["status"].startswith("Error") for x in metrics))

    async def test_full_lnwi_is_not_retried(self) -> None:
        port = _free_port()
        attempts = []

        async def handle(reader, writer):
            attempts.append(1)
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", port)
        metrics = []
        m = transports.WiThrottlePassiveMonitor("127.0.0.1", port, lambda e: None, lambda d: metrics.append(dict(d)),
                                                retry_interval=0.05, retry_window=5)
        try:
            m.start()
            await asyncio.wait_for(m._task, 5)
        finally:
            server.close()
            await server.wait_closed()
        self.assertEqual(len(attempts), 1)
        self.assertTrue(metrics[-1]["rejected"])
        self.assertIn("possible LNWI client limit", metrics[-1]["status"])

    async def test_reconnects_after_the_link_drops(self) -> None:
        port = _free_port()
        connections = []

        async def handle(reader, writer):
            connections.append(1)
            writer.write(b"VN2.0\r\nHTJMRI\r\n")
            await writer.drain()
            await asyncio.sleep(0.2)
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", port)
        m = transports.WiThrottlePassiveMonitor("127.0.0.1", port, lambda e: None, lambda d: None,
                                                retry_interval=0.05, retry_window=5)
        try:
            m.start()
            for _ in range(80):
                if len(connections) >= 2:
                    break
                await asyncio.sleep(0.05)
        finally:
            m.stop()
            server.close()
            await server.wait_closed()
        self.assertGreaterEqual(len(connections), 2)


class UsbRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_port_in_use_then_gives_up(self) -> None:
        statuses, abandoned = [], []
        loop = asyncio.get_running_loop()
        with patch.object(transports.serial, "Serial", side_effect=PermissionError("Access is denied")):
            tr = transports.DirectUSBTransport("COM9", 57600, True, lambda p: None, statuses.append, loop,
                                               on_abandon=lambda s, m: abandoned.append(m),
                                               retry_interval=0.05, retry_window=0.3)
            tr.start()
            for _ in range(100):
                if abandoned:
                    break
                await asyncio.sleep(0.05)
            tr.stop()
        await asyncio.sleep(0.05)
        self.assertEqual(len(abandoned), 1)
        self.assertIn("USB port COM9", abandoned[0])
        self.assertEqual(statuses[-1], "Gave up waiting for the USB port")
        self.assertTrue(any(s.startswith("Waiting for the USB port COM9") for s in statuses))


if __name__ == "__main__":
    unittest.main()
