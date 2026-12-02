"""Smoke tests for the Analysis and AI Assist pages with a stand-in for NiceGUI (no browser needed).

They build each page, run its refresh, and exercise the data panel that both pages share: Analyze, publishing the result,
and AI Assist starting from the Analysis page's data and being overridden by its own Analyze. This catches wiring mistakes
(a name used before it exists, a wrong attribute) that a pure-logic test cannot. The real NiceGUI is put back afterwards."""
import asyncio
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_ai_report import ALERTS, EVENTS

_SAVED = {}
NOTES = []


class Fake:
    """Accepts any attribute, call or `with`, like a NiceGUI element. Remembers value/options/text for the tests."""

    def __init__(self, *args, **kw):
        self.value = kw.get("value")
        self.options = {}
        self.text = ""
        self.rows = []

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

    def set_options(self, opts, **kw):
        self.options = dict(opts)

    def set_value(self, v):
        self.value = v

    def set_text(self, t):
        self.text = t

    def set_content(self, t):
        self.text = t

    def classes(self, *a, **k):
        return self

    def props(self, *a, **k):
        return self

    def on(self, *a, **k):
        return self


class FakeUI:
    def __getattr__(self, name):
        if name == "notify":
            return lambda msg, **k: NOTES.append(str(msg))
        return lambda *a, **k: Fake(**k)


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


def fake_app(tmp):
    import config
    cfg = config.AppConfig()
    cfg.gemini_api_key, cfg.groq_api_key = "AIza" + "A" * 35, "gsk_" + "B" * 40
    cfg.ai_primary_provider, cfg.ai_primary_model = "gemini", "gemini-x"
    cfg.ai_backup_provider, cfg.ai_backup_model = "groq", "groq-y"
    roster = SimpleNamespace(count=0, name_for=lambda a, d="": d)
    return SimpleNamespace(
        cfg=cfg, roster=roster, events=[], name_for=lambda a: "", _log_dir=lambda: tmp,
        stream_logger=SimpleNamespace(open_files=lambda: []),
        engine=SimpleNamespace(log=SimpleNamespace(all=lambda: [])))


class PageSmokeTests(unittest.TestCase):
    def setUp(self):
        import config
        self._save = config.save_config
        config.save_config = lambda cfg: None
        self.tmp = tempfile.mkdtemp()
        self.app = fake_app(self.tmp)
        self.shell = SimpleNamespace(ai_question="", analysis_shared=None)

    def tearDown(self):
        import config
        config.save_config = self._save

    def test_both_pages_build_and_refresh(self):
        import ai_settings
        ai_settings.is_local_client = lambda: True
        from ui_pages import ai_analysis, ai_assist
        for mod in (ai_analysis, ai_assist):
            refresh = mod.build(self.app, self.shell)
            refresh()
            refresh()

    def test_assist_works_with_no_keys_and_not_local(self):
        import ai_settings
        ai_settings.is_local_client = lambda: False
        self.app.cfg.gemini_api_key = self.app.cfg.groq_api_key = ""
        from ui_pages import ai_assist
        ai_assist.build(self.app, self.shell)()

    def test_stream_shortcut_question_is_picked_up_by_assist(self):
        import ai_settings
        ai_settings.is_local_client = lambda: True
        from ui_pages import ai_assist
        refresh = ai_assist.build(self.app, self.shell)
        self.shell.ai_question = "Focus on 3"
        refresh()
        self.assertEqual(self.shell.ai_question, "")


class PanelTests(unittest.TestCase):
    def setUp(self):
        import ai_digest
        self.ad = ai_digest
        self._load = ai_digest.load_files
        ai_digest.load_files = lambda paths: (list(EVENTS), list(ALERTS), [])
        self.tmp = tempfile.mkdtemp()
        self.app = fake_app(self.tmp)
        self.shell = SimpleNamespace(ai_question="", analysis_shared=None)
        from ui_pages.ai_source import SourcePanel
        self.built = {"analysis": 0, "assist": 0}
        self.analysis = SourcePanel(self.app, self.shell, "analysis", lambda: self.built.__setitem__(
            "analysis", self.built["analysis"] + 1), publish=True)
        self.assist = SourcePanel(self.app, self.shell, "assist", lambda: self.built.__setitem__(
            "assist", self.built["assist"] + 1))
        self.analysis.build_card()
        self.assist.build_card()
        self.analysis.file_select.value = ["dcc_session_20261201_174214.csv"]

    def tearDown(self):
        self.ad.load_files = self._load

    def test_analyze_publishes_and_assist_adopts(self):
        self.assertFalse(self.assist.maybe_adopt() or self.assist.has_data())      # nothing shared yet
        asyncio.run(self.analysis.analyze())
        self.assertTrue(self.analysis.has_data())
        self.assertEqual(self.built["analysis"], 1)
        sh = self.shell.analysis_shared
        self.assertEqual(sh["files"], ["dcc_session_20261201_174214.csv"])
        self.assertEqual(len(sh["events"]), len(EVENTS))
        self.assist.maybe_adopt()
        self.assertTrue(self.assist.has_data())
        self.assertIn("Analysis page", self.assist.st["origin"])
        self.assertEqual(self.built["assist"], 1)
        self.assist.maybe_adopt()                                                   # same data: not adopted twice
        self.assertEqual(self.built["assist"], 1)

    def test_own_analyze_overrides_and_is_not_replaced(self):
        asyncio.run(self.analysis.analyze())
        self.assist.maybe_adopt()
        self.ad.load_files = lambda paths: ([EVENTS[0]], [], [])
        asyncio.run(self.assist.analyze())
        self.assertTrue(self.assist.st["own"])
        self.assertEqual(self.assist.st["origin"], "")
        self.assertEqual(len(self.assist.st["events"]), 1)
        self.ad.load_files = lambda paths: (list(EVENTS), list(ALERTS), [])
        asyncio.run(self.analysis.analyze())                                        # a newer Analysis result appears
        self.assist.maybe_adopt()
        self.assertEqual(len(self.assist.st["events"]), 1)                          # the override stays
        self.assertTrue(self.assist.adopt())                                        # until the user asks for it
        self.assertEqual(len(self.assist.st["events"]), len(EVENTS))

    def test_adopt_with_nothing_shared_says_so(self):
        NOTES.clear()
        self.assertFalse(self.assist.adopt(announce=True))
        self.assertTrue(any("Nothing has been analyzed" in n for n in NOTES))

    def test_assist_analyze_does_not_change_the_analysis_page(self):
        asyncio.run(self.assist.analyze())
        self.assertIsNone(self.shell.analysis_shared)
        self.assertFalse(self.analysis.has_data())


if __name__ == "__main__":
    unittest.main()


class AiDisabledTests(unittest.TestCase):
    def setUp(self):
        import config
        import ai_providers
        self._save, self._tk = config.save_config, ai_providers.test_key
        config.save_config = lambda cfg: None
        self.calls = []
        ai_providers.test_key = lambda p, k: self.calls.append(p)
        self.tmp = tempfile.mkdtemp()
        self.app = fake_app(self.tmp)
        self.shell = SimpleNamespace(ai_question="", analysis_shared=None)

    def tearDown(self):
        import config
        import ai_providers
        config.save_config, ai_providers.test_key = self._save, self._tk

    def test_disabled_ai_assist_builds_nothing_and_contacts_nobody(self):
        import ai_settings
        ai_settings.is_local_client = lambda: True
        self.app.cfg.ai_enabled = False
        from ui_pages import ai_assist
        refresh = ai_assist.build(self.app, self.shell)
        refresh()
        self.assertEqual(self.calls, [])

    def test_setup_block_keeps_keys_but_saves_disabled(self):
        import ai_settings
        self.app.cfg.ai_enabled = False
        s = ai_settings.build(self.app.cfg, True)
        self.assertEqual(s.validate(), "")
        self.assertEqual(s.apply(), {})
        self.assertFalse(self.app.cfg.ai_enabled)
        self.assertTrue(self.app.cfg.gemini_api_key)              # nothing is erased
        self.assertFalse(s.enabled_changed())

    def test_setup_block_default_is_enabled(self):
        import ai_settings
        s = ai_settings.build(self.app.cfg, True)
        s.apply()
        self.assertTrue(self.app.cfg.ai_enabled)
        self.assertFalse(s.enabled_changed())

    def test_non_local_cannot_change_it(self):
        import ai_settings
        self.app.cfg.ai_enabled = False
        s = ai_settings.build(self.app.cfg, False)
        self.assertEqual(s.apply(), {})
        self.assertFalse(self.app.cfg.ai_enabled)

    def test_new_config_field_defaults_on(self):
        import config
        self.assertTrue(config.AppConfig().ai_enabled)
