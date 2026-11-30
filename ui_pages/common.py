"""Shared UI helpers: severity styling, per-browser Shell state, and the shared Selection filter."""
from dataclasses import dataclass
from typing import Callable

SEV_RANK = {"info": 0, "warning": 1, "critical": 2}
SEV_ICON = {"info": "info", "warning": "warning", "critical": "error"}
SEV_TEXT = {"info": "text-blue-400", "warning": "text-amber-400", "critical": "text-red-400"}
SEV_BADGE = {"info": "blue", "warning": "amber", "critical": "red", "": "grey"}


def fmt_age(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} m {s % 60:02d} s"
    return f"{s // 3600} h {(s % 3600) // 60:02d} m"


@dataclass
class Selection:
    """One shared 'focus' (loco / switch / sensor / zone) that narrows other views."""
    kind: str = ""          # loco | switch | sensor | zone | ""
    value: int = 0

    @property
    def active(self) -> bool:
        return bool(self.kind) and self.value > 0

    @classmethod
    def from_ref(cls, ref: str) -> "Selection":
        kind, _, val = (ref or "").partition(":")
        try:
            return cls(kind, int(val))
        except ValueError:
            return cls()

    def label(self, app=None) -> str:
        if not self.active:
            return ""
        if self.kind == "loco":
            name = app.name_for(str(self.value)) if app is not None else ""
            return f"Loco {self.value}" + (f" - {name}" if name else "")
        return {"switch": f"Switch {self.value}", "sensor": f"Sensor {self.value}",
                "zone": f"Zone {self.value}"}.get(self.kind, "")

    def matches(self, ev) -> bool:
        if not self.active:
            return True
        if self.kind == "loco":
            return ev.address == str(self.value)
        if self.kind == "switch":
            return ev.address == f"SW {self.value}"
        if self.kind == "sensor":
            return ev.address == f"LS {self.value}"
        if self.kind == "zone":
            return f"Zone {self.value}" in ev.summary
        return True


class Shell:
    """Per-browser-tab UI state shared by all pages."""

    def __init__(self, app_state) -> None:
        self.app = app_state
        self.selection = Selection()
        self.version = 0                    # bumps whenever selection / focus changes
        self.page = "overview"
        self.focus_alert_id = 0
        self.sound_enabled = bool(app_state.cfg.alert_sound_enabled)
        self._navigate: Callable[[str], None] = lambda page: None

    def set_navigator(self, fn: Callable[[str], None]) -> None:
        self._navigate = fn

    def navigate(self, page: str) -> None:
        self._navigate(page)

    def select(self, sel: Selection) -> None:
        self.selection = sel
        self.version += 1

    def clear_selection(self) -> None:
        self.select(Selection())

    def open_alert(self, alert) -> None:
        self.focus_alert_id = alert.id
        if alert.ref:
            self.select(Selection.from_ref(alert.ref))
        self.version += 1
        self.navigate("alerts")
