"""Release 2.x core logic tests (decoder state, alert engine, L3 parser, roster loader).

Run from the project folder:   python -m unittest discover -s tests -v
No NiceGUI / pyserial needed.
"""
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import l3_parser
from config import AppConfig
from diagnostics import DiagnosticsEngine
from loconet_decoder import LocoNetDecoder, PacketEvent
from roster_loader import Roster, autodetect_roster_paths
from stream_logger import StreamLogger, enforce_disk_cap, write_alerts_csv


# ----------------------------------------------------------------- packet builders
def pkt(*body) -> bytes:
    x = 0
    for b in body:
        x ^= b
    return bytes(body) + bytes([0xFF ^ x])


def slot_read(slot, addr, stat=0x33, spd=0, dirf=0):
    return pkt(0xE7, 0x0E, slot, stat, addr & 0x7F, spd, dirf, 0, 0, addr >> 7, 0, 0, 0)


def sensor(n, occ):
    raw = n - 1
    return pkt(0xB2, (raw >> 1) & 0x7F, 0x40 | ((raw & 1) << 5) | (0x10 if occ else 0) | ((raw >> 8) & 0x0F))


def transpond(zone, loco, present):
    z = zone - 1
    d1 = (0x20 if present else 0) | ((z >> 7) & 0x1F)
    d3, d4 = (0x7D, loco) if loco < 128 else ((loco >> 7) & 0x7F, loco & 0x7F)
    return pkt(0xD0, d1, z & 0x7F, d3, d4)


def switch(addr, closed=True, on=True):
    sw = addr - 1
    return pkt(0xB0, sw & 0x7F, ((sw >> 7) & 0x0F) | (0x20 if closed else 0) | (0x10 if on else 0))


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.cfg = AppConfig()
        self.dec = LocoNetDecoder(clock=self.clock)
        self.eng = DiagnosticsEngine(self.cfg, self.dec, None, clock=self.clock)
        self.clock.advance(60)  # past startup grace

    def feed(self, p):
        ev = self.dec.decode(p)
        self.eng.on_l2(ev)
        return ev

    def keys(self):
        return [a.key for a in self.eng.log.all()]


# ----------------------------------------------------------------- decoder
class DecoderTests(Base):
    def test_slot_read_and_steal(self):
        self.feed(slot_read(5, 4014))
        self.assertEqual(self.dec.slots[5].address, 4014)
        self.assertEqual(self.dec.slots[5].status, "In-Use")
        self.feed(pkt(0xBA, 5, 5))
        self.assertIn("steal:4014", self.keys())

    def test_null_move_on_common_slot_is_not_steal(self):
        self.feed(slot_read(5, 4014, stat=0x13))          # Common
        self.feed(pkt(0xBA, 5, 5))
        self.assertNotIn("steal:4014", self.keys())

    def test_consist_link_unlink(self):
        self.feed(pkt(0xB9, 3, 2))
        self.assertEqual(self.dec.consist_parent, {3: 2})
        self.feed(pkt(0xB8, 3, 2))
        self.assertEqual(self.dec.consist_parent, {})

    def test_sensor_and_zone_state(self):
        self.feed(sensor(37, True))
        self.assertTrue(self.dec.sensors[37].occupied)
        self.feed(sensor(37, False))
        self.assertFalse(self.dec.sensors[37].occupied)
        self.assertEqual(self.dec.sensors[37].changes, 2)
        self.feed(transpond(4, 4014, True))
        self.assertEqual(self.dec.zones[4].loco, 4014)
        self.feed(transpond(5, 4014, True))               # moved without exit report
        self.assertEqual(self.dec.zones[4].loco, 0)
        self.assertEqual(self.dec.loco_zone[4014], 5)

    def test_turnout_state(self):
        self.feed(switch(14, closed=False))
        self.assertEqual(self.dec.turnouts[14].state, "THROWN")
        self.assertEqual(self.dec.turnouts[14].commands, 1)

    def test_speedstep_change_signal(self):
        self.feed(slot_read(2, 69, stat=0x33))            # 128
        self.feed(pkt(0xB5, 2, 0x32))                     # In-Use, 14-step
        self.assertIn("ss:69", self.keys())

    def test_imm_packet_byte_count(self):
        # REPS 0x34 = 3 bytes, repeat 4: long address 3,C0 .. + function byte
        p = pkt(0xED, 0x0B, 0x7F, 0x34, 0x00, 0xC0, 0x03, 0xA1, 0, 0)
        ev = self.dec.decode(p)
        self.assertIn("C0 03 A1", ev.summary)
        self.assertIn("F9", ev.summary)

    def test_bad_checksum(self):
        ev = self.dec.decode(bytes([0xA0, 1, 5, 0x00]))
        self.assertTrue(ev.is_alert)


# ----------------------------------------------------------------- engine: slots, steal, power
class SlotAlertTests(Base):
    def test_thresholds_escalate_and_recover(self):
        for s in range(1, 17):
            self.feed(slot_read(s, 100 + s))
        self.assertIn("slots:level1", self.keys())
        for s in range(17, 19):
            self.feed(slot_read(s, 100 + s))
        self.assertIn("slots:level2", self.keys())
        self.assertTrue(self.eng.log.active_critical())
        for s in (19, 20):
            self.feed(slot_read(s, 100 + s))
        self.assertIn("slots:level3", self.keys())
        for s in range(10, 21):
            self.feed(pkt(0xB5, s, 0x03))                 # Free
        self.assertIn("slots:recovered", self.keys())
        self.assertFalse(self.eng.log.active_critical())

    def test_slotmax(self):
        self.feed(pkt(0xB4, 0x3F, 0x00))
        self.assertIn("slotmax", self.keys())
        self.assertTrue(self.eng.log.active_critical())
        self.clock.advance(61)
        self.eng.tick()
        self.assertFalse(self.eng.log.active_critical())

    def test_steal_contention_and_consist_escalation(self):
        self.feed(slot_read(5, 4014))
        for _ in range(3):
            self.feed(pkt(0xBA, 5, 5))
            self.clock.advance(5)
        self.assertIn("contention:4014", self.keys())
        self.feed(slot_read(6, 77, stat=0x7B))            # In-Use + consist bits
        self.feed(pkt(0xBA, 6, 6))
        crit = [a for a in self.eng.log.all() if a.key == "steal:77"][0]
        self.assertEqual(crit.severity, "critical")

    def test_alert_collapse(self):
        self.feed(slot_read(5, 4014))
        self.feed(pkt(0xBA, 5, 5))
        self.feed(pkt(0xBA, 5, 5))
        a = [x for x in self.eng.log.all() if x.key == "steal:4014"]
        self.assertEqual(len(a), 1)
        self.assertEqual(a[0].count, 2)

    def test_consist_conflict(self):
        self.feed(pkt(0xB9, 3, 2))
        self.feed(pkt(0xB9, 3, 4))
        self.assertIn("conflict:3", self.keys())


# ----------------------------------------------------------------- engine: occupancy / transponding
class OccupancyTests(Base):
    def test_uncommanded_occupancy(self):
        self.feed(sensor(10, True))
        self.clock.advance(4)
        self.eng.tick()
        self.assertIn("uncmd:10", self.keys())

    def test_no_alert_when_motion_recent(self):
        self.feed(slot_read(1, 3, spd=0))
        self.feed(pkt(0xA0, 1, 40))
        self.clock.advance(2)
        self.feed(sensor(10, True))
        self.clock.advance(4)
        self.eng.tick()
        self.assertNotIn("uncmd:10", self.keys())

    def test_no_alert_when_identified_by_transponding(self):
        self.feed(sensor(10, True))
        self.feed(transpond(10, 4014, True))
        self.clock.advance(4)
        self.eng.tick()
        self.assertNotIn("uncmd:10", self.keys())
        self.assertNotIn("unident:10", self.keys())

    def test_startup_grace(self):
        eng2 = DiagnosticsEngine(self.cfg, self.dec, None, clock=self.clock)   # fresh start
        eng2.on_l2(self.dec.decode(sensor(11, True)))
        self.clock.advance(4)
        eng2.tick()
        self.assertNotIn("uncmd:11", [a.key for a in eng2.log.all()])

    def test_exit_then_never_seen_while_moving(self):
        self.feed(slot_read(1, 4014, spd=0))
        self.feed(pkt(0xA0, 1, 50))
        self.feed(transpond(3, 4014, True))
        self.feed(transpond(3, 4014, False))
        self.clock.advance(self.cfg.transponding_loss_s + 1)
        self.eng.tick()
        self.assertIn("tloss:4014", self.keys())

    def test_exit_then_reappears_no_alert(self):
        self.feed(slot_read(1, 4014))
        self.feed(pkt(0xA0, 1, 50))
        self.feed(transpond(3, 4014, True))
        self.feed(transpond(3, 4014, False))
        self.feed(transpond(4, 4014, True))
        self.clock.advance(self.cfg.transponding_loss_s + 1)
        self.eng.tick()
        self.assertNotIn("tloss:4014", self.keys())

    def test_zone_clears_without_exit_report(self):
        self.feed(sensor(6, True))
        self.feed(transpond(6, 4014, True))
        self.feed(sensor(6, False))
        self.clock.advance(self.cfg.transponding_clear_wait_s + 1)
        self.eng.tick()
        self.assertIn("tlost:6", self.keys())


# ----------------------------------------------------------------- engine: L2 <-> L3 correlation
class SyncTests(Base):
    def l3(self, msg):
        self.eng.on_l3(PacketEvent("t", "L3-WiThrottle", "WITHROTTLE", "-", msg, ""))

    def test_power_latency_and_learning_then_missing_alert(self):
        self.l3("PPA0")                                    # initial L3 state, no L2 yet
        self.feed(pkt(0x83))                               # L2 ON
        self.clock.advance(0.12)
        self.l3("PPA1")                                    # matched in 120 ms
        row = [r for r in self.eng.sync.rows() if r["kind"] == "Track power" and r["direction"] == "L2->L3"][0]
        self.assertEqual(row["matched"], 1)
        self.assertEqual(row["last"], "120")
        self.feed(pkt(0x82))                               # L2 OFF, L3 never follows
        self.clock.advance(self.cfg.sync_timeout_s + 1)
        self.eng.tick()
        self.assertIn("sync:power:L2", self.keys())

    def test_no_alert_before_server_is_known_to_broadcast(self):
        self.l3("PPA1")                                    # L3 seen, but never matched anything
        self.feed(pkt(0x82))
        self.clock.advance(self.cfg.sync_timeout_s + 1)
        self.eng.tick()
        self.assertNotIn("sync:power:L2", self.keys())
        self.assertEqual(self.eng.sync.unmatched["power"]["L2"], 1)

    def test_initial_l3_state_is_not_a_mismatch(self):
        self.feed(pkt(0x83))
        self.l3("PPA1")
        self.clock.advance(10)
        self.eng.tick()
        self.assertEqual(self.eng.sync.unmatched["power"]["L3"], 0)

    def test_turnout_correlation(self):
        self.l3("PTA2LT14")                                # L3 first
        self.clock.advance(0.05)
        self.feed(switch(14, closed=True))
        row = [r for r in self.eng.sync.rows() if r["kind"] == "Turnout" and r["direction"] == "L3->L2"][0]
        self.assertEqual(row["matched"], 1)

    def test_duplicate_b0_bd_echo_counts_once(self):
        self.l3("PPA1")
        self.feed(switch(9, closed=True))
        self.feed(pkt(0xBD, 8, 0x30))
        self.clock.advance(5)
        self.eng.tick()
        self.assertEqual(self.eng.sync.unmatched["turnout"]["L2"], 1)

    def test_capacity_and_rejection(self):
        self.cfg.l3_enabled = True
        self.cfg.lnwi_other_devices = 3
        self.eng.check_capacity()
        self.assertIn("cap:full", self.keys())
        self.eng.on_l3_metrics({"status": "Closed by server", "rejected": True})
        self.assertIn("l3:rejected", self.keys())


# ----------------------------------------------------------------- continuous logging & alert export
class LoggingTests(Base):
    def make(self, cap=10 * 1024 * 1024, part=1024 * 1024):
        self.dir = Path(tempfile.mkdtemp())
        errors = []
        lg = StreamLogger(lambda: self.dir, lambda: cap, on_error=errors.append, flush_s=0, clock=self.clock)
        lg.part_bytes = part
        lg.set_enabled(True)
        self.errors = errors
        return lg

    def ev(self, n=1):
        return PacketEvent("03:00:00.000", "L2-LocoNet", "SPEED", "3", f"Slot 1: Speed -> Step {n}", "A0 01 10 4E")

    def rows(self, path):
        import csv as _csv
        with path.open(encoding="utf-8", newline="") as f:
            return list(_csv.DictReader(f))

    def test_events_appended_with_single_header_and_reopen(self):
        lg = self.make()
        for i in range(3):
            lg.write_event(self.ev(i))
        lg.close()
        files = list(self.dir.glob("dcc_stream_*.csv"))
        self.assertEqual(len(files), 1)
        self.assertEqual(len(self.rows(files[0])), 3)
        lg.set_enabled(False)
        lg.set_enabled(True)                                  # "restart": must append, not rewrite
        lg.write_event(self.ev(9))
        lg.close()
        self.assertEqual(len(self.rows(files[0])), 4)
        self.assertEqual(files[0].read_text(encoding="utf-8").count("timestamp,layer"), 1)

    def test_rotation_at_part_size(self):
        lg = self.make(part=600)
        for i in range(30):
            lg.write_event(self.ev(i))
        lg.close()
        files = sorted(self.dir.glob("dcc_stream_*.csv"))
        self.assertGreater(len(files), 1)
        self.assertTrue(any("_p2" in f.name for f in files))
        self.assertEqual(sum(len(self.rows(f)) for f in files), 30)

    def test_disk_cap_never_deletes_active_file(self):
        import os
        d = Path(tempfile.mkdtemp())
        victim = d / "dcc_session_19990101_000000.csv"
        victim.write_text("x" * 5000)
        os.utime(victim, (1, 1))                              # make it the oldest file
        lg = StreamLogger(lambda: d, lambda: 3000, flush_s=0, clock=self.clock)
        lg.set_enabled(True)
        lg.write_event(self.ev())
        lg.close()
        self.assertFalse(victim.exists())                     # old file removed to honour the cap
        self.assertTrue(list(d.glob("dcc_stream_*.csv")))     # the file being written survives
        enforce_disk_cap(d, 1, protect=[])                    # with nothing protected, even it may go
        self.assertFalse(list(d.glob("dcc_stream_*.csv")))

    def test_error_disables_and_reports(self):
        bad = Path(tempfile.mkdtemp()) / "file_not_folder"
        bad.write_text("x")
        errors = []
        lg = StreamLogger(lambda: bad, lambda: 10_000_000, on_error=errors.append, clock=self.clock)
        lg.set_enabled(True)
        lg.write_event(self.ev())
        self.assertFalse(lg.enabled)
        self.assertEqual(len(errors), 1)
        self.assertTrue(lg.error)

    def test_alert_listener_and_logging_and_export(self):
        lg = self.make()
        self.eng.log.listener = lg.write_alert
        self.feed(slot_read(5, 4014))
        self.feed(pkt(0xBA, 5, 5))
        self.feed(pkt(0xBA, 5, 5))                            # repeat -> merged alert, but logged again
        lg.close()
        rows = self.rows(next(self.dir.glob("dcc_alertlog_*.csv")))
        steals = [r for r in rows if r["category"] == "steal"]
        self.assertEqual([r["new"] for r in steals], ["1", "0"])
        self.assertEqual(steals[-1]["count"], "2")
        out = self.dir / "dcc_alerts_test.csv"
        self.assertEqual(write_alerts_csv(out, self.eng.log.all()), len(self.eng.log.all()))
        exported = self.rows(out)
        self.assertTrue(exported[0]["first_seen"][:2] == "20")   # full date included
        self.assertIn("acknowledged", exported[0])

    def test_listener_failure_does_not_break_alerts(self):
        def boom(alert, is_new):
            raise RuntimeError("disk on fire")
        self.eng.log.listener = boom
        self.feed(pkt(0xB4, 0x3F, 0x00))
        self.assertIn("slotmax", self.keys())


class L3ParserTests(unittest.TestCase):
    def test_power(self):
        self.assertEqual(l3_parser.parse("PPA1"), [("L3_POWER", {"state": "ON"})])
        self.assertEqual(l3_parser.parse("PPA0"), [("L3_POWER", {"state": "OFF"})])
        self.assertEqual(l3_parser.parse("PPA2"), [])

    def test_turnout_update_and_list(self):
        self.assertEqual(l3_parser.parse("PTA4LT7"), [("L3_TURNOUT", {"addr": 7, "state": "THROWN"})])
        self.assertEqual(l3_parser.parse("PTAcLT7"), [("L3_TURNOUT", {"addr": 7, "state": "CLOSED"})])
        lst = l3_parser.parse("PTL]\\[LT1}|{Yard Lead}|{2]\\[LT2}|{Main}|{4")
        self.assertEqual(lst, [("L3_TURNOUT_LIST", {"turnouts": {1: "CLOSED", 2: "THROWN"}})])

    def test_ignores_other(self):
        self.assertEqual(l3_parser.parse("VN2.0"), [])


# ----------------------------------------------------------------- roster (SYNTHETIC JMRI-style files)
ROSTER_XML = """<?xml version="1.0"?>
<roster-config><roster>
 <locomotive id="ATSF 3751" fileName="ATSF_3751.xml" roadName="ATSF" roadNumber="3751" mfg="Digitrax" model="HO" dccAddress="4014" imageFilePath="">
   <decoder family="DH163" model="DH163D"/>
 </locomotive>
 <locomotive id="Yard Switcher" fileName="missing.xml" roadName="UP" roadNumber="1" dccAddress="3"/>
</roster></roster-config>"""

LOCO_XML = """<?xml version="1.0"?>
<locomotive-config><locomotive id="ATSF 3751" dccAddress="4014" roadName="ATSF" roadNumber="3751">
 <locoaddress><dcclocoaddress number="4014" longaddress="yes"/></locoaddress>
 <values><CVvalue name="29" value="2"/><CVvalue name="61" value="2"/><CVvalue name="15" value="1"/><CVvalue name="16" value="1"/></values>
 <functionlabels><functionlabel num="0" lockable="true">Headlight</functionlabel><functionlabel num="2">Bell</functionlabel></functionlabels>
</locomotive></locomotive-config>"""


class RosterTests(Base):
    def make_dir(self):
        d = Path(tempfile.mkdtemp())
        (d / "roster").mkdir()
        (d / "roster.xml").write_text(ROSTER_XML, encoding="utf-8")
        (d / "roster" / "ATSF_3751.xml").write_text(LOCO_XML, encoding="utf-8")
        return d

    def test_load_folder(self):
        r = Roster()
        n = r.load(str(self.make_dir()))
        self.assertEqual(n, 2)
        e = r.lookup(4014)
        self.assertEqual(e.display_name, "ATSF 3751")
        self.assertEqual(e.label_for(2), "Bell")
        self.assertEqual(e.speed_step_capability, "28/128")
        self.assertTrue(e.transponding)
        self.assertFalse(e.locked)
        self.assertTrue(e.long_address)
        self.assertTrue(any("missing.xml" in m for m in r.errors))    # tolerant, reports instead of crashing

    def test_missing_path_and_garbage(self):
        r = Roster()
        self.assertEqual(r.load(r"C:\definitely\not\here"), 0)
        self.assertTrue(r.errors)
        bad = Path(tempfile.mkdtemp()) / "roster.xml"
        bad.write_text("<not xml", encoding="utf-8")
        self.assertEqual(r.load(str(bad)), 0)
        self.assertTrue(r.errors)

    def test_csv_and_json(self):
        d = Path(tempfile.mkdtemp())
        c = d / "r.csv"
        c.write_text("ID,Road Name,Road Number,DCC Address\nA,BNSF,100,77\n", encoding="utf-8")
        r = Roster()
        self.assertEqual(r.load(str(c)), 1)
        self.assertEqual(r.name_for(77), "BNSF 100")
        data = [{"type": "rosterEntry", "data": {"name": "X", "address": 12, "road": "CN", "number": "5",
                 "functionKeys": [{"name": "F1", "label": "Bell"}]}}]
        self.assertEqual(r.load_json_list(data, "web"), 1)
        self.assertEqual(r.lookup(12).label_for(1), "Bell")

    def test_engine_roster_alerts(self):
        r = Roster()
        r.load(str(self.make_dir()))
        self.eng.set_roster(r)
        self.feed(slot_read(1, 4014, stat=0x32))          # 14-step but CV29 says 28/128
        self.assertIn("cv29:4014:14", self.keys())
        self.assertIn(4014, self.eng.mismatch)
        self.feed(slot_read(2, 555))                      # not in roster
        self.assertIn("unknown:555", self.keys())
        self.assertIn(555, self.eng.unrostered)
        self.feed(slot_read(3, 3))
        sev = [a.severity for a in self.eng.log.all() if a.key == "cv29:4014:14"]
        self.assertEqual(sev, ["warning"])

    def test_roster_archive_export(self):
        """JMRI 'export roster' = ZIP with roster/<loco>.xml files (no roster.xml)."""
        z = Path(tempfile.mkdtemp()) / "export.roster"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("roster/ATSF_3751.xml", LOCO_XML)
            zf.writestr("roster/Other.xml", LOCO_XML.replace("4014", "99").replace(
                'roadName="ATSF" roadNumber="3751"', 'roadName="BNSF" roadNumber="99"'))
            zf.writestr("roster/pic.jpg", b"\xff\xd8fake")
            zf.writestr("../evil.xml", "<x/>")                       # zip-slip attempt must be skipped
        r = Roster()
        self.assertEqual(r.load(str(z)), 2)
        self.assertEqual(r.mode, "archive")
        self.assertEqual(r.lookup(4014).label_for(0), "Headlight")
        self.assertEqual(r.lookup(99).display_name, "BNSF 99")
        self.assertTrue(any("unsafe" in m for m in r.errors))
        self.assertFalse((z.parent / "evil.xml").exists())

    def test_autodetect_does_not_crash(self):
        self.assertIsInstance(autodetect_roster_paths(), list)


class PreAcquiredSlotTests(Base):
    def test_speed_and_func_on_unseen_slot_marks_in_use_and_preserves_groups(self):
        # Slot 12 has no prior 0xE7; throttle sends speed (0xA0), F0-F4 (0xA1), F5-F8 (0xA2), F9-F12 (0xA3)
        self.feed(pkt(0xA0, 12, 6))
        s = self.dec.slots[12]
        self.assertEqual(s.status, "In-Use")
        self.assertEqual(s.address, 0)
        self.assertEqual(s.speed, 6)
        self.assertEqual(self.dec.active_slot_count, 1)

        self.feed(pkt(0xA1, 12, 0x12))  # F0 + F2, FWD
        self.assertEqual(s.direction, "FWD")
        self.assertEqual(s.functions, "F0 F2")

        self.feed(pkt(0xA2, 12, 0x05))  # F5 + F7
        self.assertEqual(s.functions, "F0 F2 F5 F7")

        self.feed(pkt(0xA3, 12, 0x02))  # F10
        self.assertEqual(s.functions, "F0 F2 F5 F7 F10")

        # Turning F0-F4 off preserves F5-F12
        self.feed(pkt(0xA1, 12, 0x20))  # REV, F0-F4 off
        self.assertEqual(s.direction, "REV")
        self.assertEqual(s.functions, "F5 F7 F10")

        # Subsequent 0xE7 fills in the loco address cleanly
        self.feed(slot_read(12, 4014))
        s = self.dec.slots[12]
        self.assertEqual(s.address, 4014)
        self.assertTrue(s.address_known)
        self.assertEqual(self.dec.active_slot_count, 1)

    def test_imm_dcc_updates_matching_slot_functions(self):
        # Slot 12 holds Loco 620; 0xED F9 packet from real capture updates slot 12 functions
        self.feed(slot_read(12, 620))
        self.feed(pkt(0xA1, 12, 0x10))  # F0
        self.feed(bytes.fromhex("ED 0B 7F 33 05 42 6C 21 00 00 5F"))  # F9 on Loco 620
        self.assertEqual(self.dec.slots[12].functions, "F0 F9")

    def test_analog_loco_zero_distinguished_from_unknown(self):
        self.feed(pkt(0xA0, 18, 5))
        self.assertFalse(self.dec.slots[18].address_known)
        self.feed(slot_read(19, 0))
        self.assertEqual(self.dec.slots[19].address, 0)
        self.assertTrue(self.dec.slots[19].address_known)


class InferredWifiConsistTests(Base):
    def test_five_loco_wifi_consist_detected_and_released(self):
        slots_addrs = [(7, 3194), (8, 1827), (9, 1869), (10, 678), (11, 680)]
        for sl, ad in slots_addrs:
            self.feed(slot_read(sl, ad, stat=0x33))  # In-Use, MU=None
        # 3 synchronized speed steps ~30 ms apart
        for spd in (3, 11, 19):
            for sl, _ in slots_addrs:
                self.feed(pkt(0xA0, sl, spd))
                self.clock.advance(0.03)
        self.assertEqual(self.eng.inferred_consists(), [[7, 8, 9, 10, 11]])
        self.assertEqual(self.eng.inferred_consist_slots(), {7, 8, 9, 10, 11})

        # Releasing slot 7 to Common removes it from the inferred consist
        self.feed(slot_read(7, 3194, stat=0x13))
        self.assertEqual(self.eng.inferred_consists(), [[8, 9, 10, 11]])

    def test_simultaneous_stops_do_not_create_consist(self):
        for sl, ad in [(3, 6812), (4, 6811), (12, 620)]:
            self.feed(slot_read(sl, ad, stat=0x33))
        for _ in range(5):
            for sl in (3, 4, 12):
                self.feed(pkt(0xA0, sl, 0))
                self.clock.advance(0.02)
            for sl in (3, 4, 12):
                self.feed(pkt(0xA0, sl, 1))
                self.clock.advance(0.02)
            self.clock.advance(1.0)
        self.assertEqual(self.eng.inferred_consists(), [])


if __name__ == "__main__":
    unittest.main()
