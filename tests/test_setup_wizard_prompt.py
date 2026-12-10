"""The wizard's 'is JMRI serving Layer 2, Layer 3 and the roster?' prompt, driven through the real wizard code with a
stand-in for NiceGUI (no browser needed): when it opens, what Quit / Continue / Re-scan do, and that a re-scan keeps the
user's choice. The real NiceGUI is put back afterwards."""
import asyncio
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_SAVED = {}
NOTES = []
DIALOGS = []
RADIOS = []
LABELS = []
BUTTONS = []


class Fake:
    """Accepts any attribute, call or `with`, like a NiceGUI element."""

    def __init__(self, *args, **kw):
        self.value = kw.get("value")
        self.options = {}
        self.text = args[0] if args and isinstance(args[0], str) else ""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return Fake()

    def __call__(self, *a, **k):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def set_text(self, t):
        self.text = t

    def set_value(self, v):
        self.value = v

    def classes(self, *a, **k):
        return self

    def props(self, *a, **k):
        return self


class Dialog(Fake):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.value = False

    def open(self):
        self.value = True

    def close(self):
        self.value = False


class Label(Fake):
    pass


class Button(Fake):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.handler = k.get("on_click")

    def on_click(self, callback):                 # like NiceGUI: attach a click handler after creating the button
        self.handler = callback
        return self


def _dialog(*a, **k):
    d = Dialog()
    DIALOGS.append(d)
    return d


class ValueEl(Fake):
    """Like a NiceGUI value element: setting .value runs the on_value_change handlers."""

    def __init__(self, *a, **k):
        self._handlers = []
        self._v = None
        super().__init__(*a, **k)

    @property
    def value(self):
        return self._v

    @value.setter
    def value(self, v):
        self._v = v
        for h in list(getattr(self, "_handlers", [])):
            h(SimpleNamespace(value=v))

    def set_value(self, v):
        self.value = v

    def on_value_change(self, cb):
        self._handlers.append(cb)
        return self


def _radio(*a, **k):
    r = ValueEl(**k)
    RADIOS.append(r)
    return r


def _label(*a, **k):
    lb = Label(*a, **k)
    LABELS.append(lb)
    return lb


def _button(*a, **k):
    b = Button(*a, **k)
    BUTTONS.append(b)
    return b


class FakeUI:
    def __getattr__(self, name):
        table = {"dialog": _dialog, "radio": _radio, "label": _label, "button": _button, "stepper": lambda *a, **k: ValueEl(),
                 "notify": lambda msg, **k: NOTES.append(str(msg))}
        return table.get(name, lambda *a, **k: Fake(*a, **k))


def setUpModule():
    for name in list(sys.modules):
        if name == "nicegui" or name.startswith("nicegui.") or name.startswith("ui_pages") or name in (
                "ai_settings", "fastapi", "fastapi.responses"):
            _SAVED[name] = sys.modules.pop(name)
    stub = types.ModuleType("nicegui")
    stub.ui = FakeUI()
    stub.app = Fake()
    sys.modules["nicegui"] = stub
    fa = types.ModuleType("fastapi")
    fa.HTTPException = Exception
    fr = types.ModuleType("fastapi.responses")
    fr.FileResponse = object
    sys.modules["fastapi"], sys.modules["fastapi.responses"] = fa, fr


def tearDownModule():
    for name in list(sys.modules):
        if name == "nicegui" or name.startswith("ui_pages") or name in ("ai_settings", "fastapi", "fastapi.responses"):
            sys.modules.pop(name, None)
    sys.modules.update(_SAVED)


DIGITRAX = {"device": "COM5", "description": "DCS52", "is_digitrax": True, "is_usb_serial": True,
            "accessible": True, "status": "Digitrax / LocoNet USB (Available)"}


def scan_result(l2=False, l3=False, web=False, com_ports=None):
    import jmri_info
    return {
        "com_ports": [DIGITRAX] if com_ports is None else com_ports,
        "jmri_tcp": {"host": "127.0.0.1", "port": 1234, "ok": l2, "msg": "Verified" if l2 else "Not listening"},
        "lnwi": {"host": "192.168.7.1", "port": 12090, "ok": False, "listening": False, "msg": "Not listening"},
        "jmri_wt": {"host": "127.0.0.1", "port": 12090, "ok": l3, "listening": l3, "msg": ""},
        "wifi": {"ssids": [], "current_ssid": "", "has_multiple_uplinks": True},
        "firewall_8080": True,
        "roster_paths": [],
        "jmri": jmri_info.JmriInfo(installed=True, profile_found=True),
        "web_roster": {"url": "http://127.0.0.1:12080/json/roster", "port": 12080, "ok": web,
                       "count": 4 if web else 0, "msg": "Reachable (4 locos)" if web else "refused"},
    }


class WizardCase(unittest.TestCase):
    def setUp(self):
        for lst in (NOTES, DIALOGS, RADIOS, LABELS, BUTTONS):
            lst.clear()
        import ai_settings
        ai_settings.is_local_client = lambda: True
        import config
        self._save = config.save_config
        config.save_config = lambda cfg: None
        from ui_pages import setup_wizard
        self.sw = setup_wizard
        self.result = scan_result()
        self.patch = patch.object(setup_wizard, "probe_all", lambda: self.result)
        self.patch.start()
        self.started = []
        async def no_sync():
            return None
        app = SimpleNamespace(cfg=config.AppConfig(), set_continuous_logging=lambda v: None, reload_roster=lambda: None,
                              sync_roster_from_web=no_sync, start_capture=lambda: self.started.append(1))
        self.cfg = app.cfg
        self.wizard = setup_wizard.build(app)
        # Dialogs are created in order: roster browser, the wizard itself, then the prompt last.
        self.main_dialog, self.prompt = DIALOGS[-2], DIALOGS[-1]
        self.l2_mode, self.l3_choice = RADIOS[0], RADIOS[1]

    def tearDown(self):
        self.patch.stop()
        import config
        config.save_config = self._save

    def banner(self) -> str:
        return next((lb.text for lb in LABELS if lb.text.startswith("Preferred setup:")), "")

    def open_wizard(self):
        async def go():
            self.wizard.open()
            await asyncio.gather(*[t for t in asyncio.all_tasks() if t is not asyncio.current_task()])
        asyncio.run(go())

    def press(self, label, nth=-1):
        handler = [b for b in BUTTONS if b.text == label][nth].handler
        out = handler()
        if asyncio.iscoroutine(out):
            asyncio.run(out)



class PromptTests(WizardCase):
    def test_everything_served_shows_no_prompt(self):
        self.result = scan_result(l2=True, l3=True, web=True)
        self.open_wizard()
        self.assertFalse(self.prompt.value)
        self.assertIn("3 of 3", self.banner())
        self.assertEqual(self.l2_mode.value, "loconet_over_tcp")

    def test_missing_services_open_the_prompt(self):
        self.open_wizard()
        self.assertTrue(self.prompt.value)
        self.assertTrue(self.main_dialog.value is not False)       # the wizard itself is not closed by the prompt
        self.assertIn("0 of 3", self.banner())

    def test_partial_services_still_prompt(self):
        self.result = scan_result(l2=True)
        self.open_wizard()
        self.assertTrue(self.prompt.value)
        self.assertIn("1 of 3", self.banner())

    def test_continue_selects_direct_usb_and_lnwi_and_keeps_them_through_rescans(self):
        self.open_wizard()
        self.press("Continue with direct DCS52 USB / LNWI")
        self.assertFalse(self.prompt.value)
        self.assertEqual((self.l2_mode.value, self.l3_choice.value), ("direct_usb", "lnwi"))
        self.l2_mode.value = "disabled"                                  # a re-scan resets this, then re-applies the choice
        self.press("Re-scan", nth=0)
        self.assertEqual((self.l2_mode.value, self.l3_choice.value), ("direct_usb", "lnwi"))
        self.assertFalse(self.prompt.value)                              # asked once per opening, not on every re-scan

    def test_continue_leaves_a_jmri_served_layer_alone(self):
        self.result = scan_result(l2=True)
        self.open_wizard()
        self.press("Continue with direct DCS52 USB / LNWI")
        self.assertEqual((self.l2_mode.value, self.l3_choice.value), ("loconet_over_tcp", "lnwi"))

    def test_layers_2_and_3_served_offers_to_continue_with_jmri(self):
        self.result = scan_result(l2=True, l3=True)                      # only the roster is missing
        with self.assertLogs("totaltraintool", "INFO") as cm:
            self.open_wizard()
            self.assertTrue(self.prompt.value)
            self.press("Continue with JMRI's services")
        self.assertIn("prompt_choice: choice=continue_jmri", "\n".join(cm.output))
        self.assertFalse(self.prompt.value)
        self.assertEqual((self.l2_mode.value, self.l3_choice.value), ("loconet_over_tcp", "jmri"))

    def test_quit_closes_the_wizard_without_saving(self):
        self.open_wizard()
        self.press("Quit setup so I can set up JMRI")
        self.assertFalse(self.prompt.value)
        self.assertFalse(self.main_dialog.value)
        self.assertTrue(any("Setup was not saved" in n for n in NOTES))

    def test_rescan_closes_the_prompt_once_jmri_is_serving_everything(self):
        self.open_wizard()
        self.assertTrue(self.prompt.value)
        self.result = scan_result(l2=True, l3=True, web=True)            # the user started JMRI meanwhile
        self.press("Re-scan")                                            # the prompt's own button is the last one
        self.assertFalse(self.prompt.value)
        self.assertTrue(any("3 of 3" in n for n in NOTES))
        self.assertIn("3 of 3", self.banner())

    def test_rescan_keeps_the_prompt_while_services_are_missing(self):
        self.open_wizard()
        self.press("Re-scan")
        self.assertTrue(self.prompt.value)
        self.assertTrue(any("0 of 3" in n for n in NOTES))

    def test_prompt_is_shown_again_the_next_time_the_wizard_opens(self):
        self.open_wizard()
        self.press("Quit setup so I can set up JMRI")
        self.open_wizard()
        self.assertTrue(self.prompt.value)


class EventLogTests(WizardCase):
    """What the wizard writes to the program log for one run (the log is what gets sent back for review)."""

    def setUp(self):
        super().setUp()
        import jmri_info
        self.diag_calls = []
        self._diag = jmri_info.diagnostic_lines
        jmri_info.diagnostic_lines = lambda *a, **k: (self.diag_calls.append(1) or ["JMRI FILES: stand-in line"])
        self.jmri_info = jmri_info

    def tearDown(self):
        self.jmri_info.diagnostic_lines = self._diag
        super().tearDown()

    def run_wizard(self, steps=None):
        with self.assertLogs("totaltraintool", "INFO") as cm:
            self.open_wizard()
            if steps:
                steps()
        return "\n".join(cm.output)

    def test_open_and_scan_are_recorded_with_timings(self):
        self.result = scan_result(l2=True, l3=True, web=True)
        self.result["timings"] = {"com": 12, "l2_tcp": 30}
        text = self.run_wizard()
        self.assertRegex(text, r"WIZARD\[w\d+ \+[\d.]+s\] open: app=\S+ first_run=\w+ os=\S+ python=[\d.]+ frozen=no")
        self.assertIn("scan_start: trigger=open", text)
        self.assertRegex(text, r"scan_done: ms=\d+ t_com=12 t_l2_tcp=30")
        self.assertIn("SETUP SCAN:", text)                     # the existing summary lines are still written
        self.assertIn("PREFERRED SETUP: l2=ok l3=ok roster=ok all_ok=yes", text)

    def test_com_port_summary_is_recorded_without_port_names(self):
        self.result = scan_result(com_ports=[DIGITRAX, {"device": "COM9", "is_digitrax": False, "is_usb_serial": False,
                                                        "accessible": False, "timed_out": True, "open_ms": 2500, "status": "x"}])
        text = self.run_wizard()
        self.assertIn("com_ports: total=2 digitrax=1 usb_serial=0 other=1 available=1 timed_out=1 slowest_ms=2500", text)
        self.assertNotIn("COM9", "\n".join(l for l in text.splitlines() if "WIZARD[" in l))

    def test_jmri_file_report_is_written_once_per_opening(self):
        text = self.run_wizard()
        self.assertIn("JMRI FILES: stand-in line", text)
        self.assertEqual(len(self.diag_calls), 1)
        self.press("Re-scan", nth=0)                           # a re-scan does not repeat the report
        self.assertEqual(len(self.diag_calls), 1)
        self.open_wizard()                                     # opening the wizard again does
        self.assertEqual(len(self.diag_calls), 2)

    def test_choices_say_who_made_them(self):
        def user_changes_roster():
            self.l3_choice.value = "custom"
            RADIOS[2].value = "web"
        text = self.run_wizard(user_changes_roster)
        self.assertIn("choice: field=l2_mode value=direct_usb by=scan", text)
        self.assertIn("choice: field=l3_choice value=custom by=user", text)
        self.assertIn("choice: field=roster_choice value=web by=user", text)

    def test_continue_choice_is_attributed_to_the_plan(self):
        self.open_wizard()
        self.l2_mode.value = "disabled"
        with self.assertLogs("totaltraintool", "INFO") as cm:
            self.press("Continue with direct DCS52 USB / LNWI")
        text = "\n".join(cm.output)
        self.assertIn("prompt_choice: choice=direct_attach", text)
        self.assertIn("choice: field=l2_mode value=direct_usb by=plan", text)
        self.assertIn("choice: field=l3_choice value=lnwi by=plan", text)
        self.assertEqual(self.who_after(), "user")

    def who_after(self):
        self.l2_mode.value = "simulator"
        with self.assertLogs("totaltraintool", "INFO") as cm:
            self.l2_mode.value = "disabled"
        return "user" if "by=user" in "\n".join(cm.output) else "other"

    def test_prompt_and_quit_are_recorded(self):
        text = self.run_wizard(lambda: self.press("Quit setup so I can set up JMRI"))
        self.assertIn("prompt_shown: working=none missing=l2,l3,roster jmri_found=yes jmri_running=no", text)
        self.assertIn("prompt_choice: choice=quit", text)
        self.assertIn("closed: reason=quit_not_saved", text)
        self.assertIn("PREFERRED SETUP: l2=not_enabled l3=not_enabled roster=not_enabled all_ok=no choice=quit", text)

    def test_prompt_rescan_is_recorded_with_its_trigger(self):
        text = self.run_wizard(lambda: self.press("Re-scan"))
        self.assertIn("prompt_choice: choice=rescan", text)
        self.assertIn("scan_start: trigger=prompt_rescan", text)

    def test_scan_failure_is_logged_and_does_not_break_the_wizard(self):
        def boom():
            raise RuntimeError("probe exploded")
        self.patch.stop()
        self.patch = patch.object(self.sw, "probe_all", boom)
        self.patch.start()
        with self.assertLogs("totaltraintool", "INFO") as cm:
            self.open_wizard()
        text = "\n".join(cm.output)
        self.assertIn("scan_failed: RuntimeError", text)
        self.assertIn("probe exploded", text)
        self.assertFalse(self.prompt.value)                    # nothing to judge, so no prompt

    def test_result_rendering_failure_is_logged(self):
        self.result = {"jmri": None, "com_ports": None}        # not what the wizard expects
        with self.assertLogs("totaltraintool", "INFO") as cm:
            self.open_wizard()
        self.assertIn("results_not_shown:", "\n".join(cm.output))

    def test_finish_records_what_was_saved_without_addresses(self):
        self.result = scan_result(l2=True, l3=True, web=True)
        self.open_wizard()
        with self.assertLogs("totaltraintool", "INFO") as cm:
            self.press("Finish & Start Capture")
        text = "\n".join(cm.output)
        self.assertEqual(self.started, [1])
        self.assertIn("WIZARD finished:", text)                # the existing summary is still written
        self.assertRegex(text, r"saved: l2=loconet_over_tcp l2_host=loopback l2_port=1234 com_port_set=yes baud=57600 "
                               r"l3=yes l3_host=loopback l3_port=12090 roster=web roster_path_set=no web_port=12080")
        self.assertIn("closed: reason=finished", text)
        self.assertNotIn("127.0.0.1", "\n".join(l for l in text.splitlines() if "WIZARD[" in l))

    def test_finish_failure_is_logged(self):
        self.open_wizard()
        self.cfg.__class__.l2_mode  # config object is real; make saving fail
        import config
        def broken(cfg):
            raise OSError("disk full at C:\\Users\\Bobby\\x")
        self.sw.save_config = broken
        with self.assertLogs("totaltraintool", "INFO") as cm:
            self.press("Finish & Start Capture")
        text = "\n".join(cm.output)
        self.assertIn("finish_failed: OSError", text)
        self.assertTrue(any("could not be completed" in n for n in NOTES))
        self.sw.save_config = lambda cfg: None

    def test_other_buttons_are_recorded_and_do_not_crash(self):
        self.open_wizard()
        with patch.object(self.sw, "add_firewall_rule", lambda port: (True, "added")):
            with self.assertLogs("totaltraintool", "INFO") as cm:
                self.press("Browse...")
                self.press("Add Firewall Rule (Port 8080)")
                self.press("Skip Step", nth=0)                 # Layer 3
                self.press("Skip Step", nth=-1)                # Windows tray and start-up
        text = "\n".join(cm.output)
        for expect in ("button: name=browse_roster", "button: name=add_firewall_rule", "firewall_rule_result: ok=yes",
                       "skip: step=l3", "skip: step=windows"):
            self.assertIn(expect, text)

    def test_nothing_private_reaches_the_event_lines(self):
        self.result = scan_result()
        self.result["wifi"] = {"ssids": ["Dtx1-LnServer_Private-7", "Smiths Home"], "current_ssid": "Smiths Home",
                               "has_multiple_uplinks": True}
        self.result["roster_paths"] = [r"C:\Users\Bobby\JMRI\roster.xml"]
        text = self.run_wizard()
        events = "\n".join(l for l in text.splitlines() if "WIZARD[" in l)
        for private in ("Smiths", "LnServer_Private", "Bobby", "192.168."):
            self.assertNotIn(private, events)


if __name__ == "__main__":
    unittest.main()
