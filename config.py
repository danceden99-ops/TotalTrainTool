import json
import sys
from dataclasses import dataclass, asdict
from pathlib import Path

# Anchor config and logs next to the .exe when frozen with PyInstaller,
# or next to this script when running normally via Python.
APP_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
CONFIG_FILE = APP_DIR / "sniffer_config.json"


@dataclass
class AppConfig:
    # Layer 2 (LocoNet) settings
    l2_mode: str = "disabled"   # "disabled" (default), "direct_usb", "loconet_over_tcp", or "simulator"
    com_port: str = "COM3"
    baud_rate: int = 57600
    rtscts: bool = True
    jmri_tcp_host: str = "127.0.0.1"
    jmri_tcp_port: int = 1234

    # Layer 3 (WiThrottle / LNWI) settings
    l3_enabled: bool = False
    withrottle_host: str = "192.168.7.1"
    withrottle_port: int = 12090
    lnwi_ssid_note: str = "Dtx1-LnServer_XXXX-7"
    lnwi_device_limit: int = 4          # LNWI concurrent Wi-Fi client limit
    lnwi_other_devices: int = 0         # User-entered count of OTHER devices on the LNWI (not observable passively)

    # Logging & Display
    log_dir: str = str(APP_DIR / "logs")
    log_level: str = "verbose"          # "off", "alerts", "normal", or "verbose"
    max_log_messages: int = 2000        # Auto-reset event log after N messages
    auto_export_on_reset: bool = False  # Auto-save CSV before resetting at max_log_messages
    max_log_file_mb: float = 10.0       # Max size (MB) per exported log file / logs folder cap
    hide_idle_traffic: bool = False
    address_filter: str = ""
    continuous_logging: bool = False    # Append every logged event and alert to daily files as they arrive

    max_csv_storage_mb: float = 100.0   # Stored dcc_stream/dcc_alertlog/dcc_alerts CSVs; asks before deleting (0 = no limit)

    # --- Release 2.x: system integration (Windows) ---
    run_as_tray: bool = False           # Launch as a system-tray app supervising the web server
    run_at_boot: bool = False           # Start with Windows (HKCU Run key); off by default
    boot_delay_sec: int = 0             # Seconds to wait before listening, on a start from Windows sign-in (0-600)

    # --- Release 2.x: user interface ---
    ui_mode: str = "technician"         # "operator" hides DIAGNOSE / FLEET navigation groups
    alert_strip_lines: int = 3          # Overview "Recent Alerts" strip height (1-4 lines)

    # --- Release 2.x: alerts ---
    max_alerts: int = 500               # Alert history cap
    alert_collapse_s: float = 60.0      # Repeats of the same alert within this window are merged (x count)
    slot_warn_threshold: int = 16       # Warning at >= N of 20 slots in use
    slot_crit_threshold: int = 18       # Critical (SLOTMAX imminent) at >= N
    steal_contention_count: int = 3     # N steals of the same loco ...
    steal_contention_window_s: float = 60.0  # ... within this window = contention alert
    alert_sound_enabled: bool = False   # Default for browser beep (each browser also has a mute toggle)
    alert_sound_min_severity: str = "warning"  # "info", "warning", or "critical"

    # --- Release 2.x: occupancy & transponding ---
    link_zone_to_sensor: bool = True    # Treat transponding zone N and occupancy sensor N as the same section
    uncommanded_occ_alert: bool = True  # Alert when a block goes occupied with no recent commanded motion
    uncommanded_window_s: float = 15.0  # "Recent" motion window
    occ_settle_s: float = 3.0           # Wait this long after occupancy before judging it unidentified/uncommanded
    occ_startup_grace_s: float = 10.0   # Ignore occupancy reports this long after capture starts
    transponding_loss_s: float = 20.0   # Moving loco unseen in any zone this long after leaving one
    transponding_clear_wait_s: float = 5.0  # Zone cleared but no loco exit report within this time

    # --- Release 2.x: L2<->L3 state correlation ---
    sync_timeout_s: float = 3.0         # Counterpart message expected on the other layer within this time

    # --- Release 2.x: JMRI roster ---
    jmri_roster_path: str = ""          # Folder, roster.xml, or exported .csv/.xml (see Setup > Roster)
    jmri_json_url: str = "http://127.0.0.1:12080/json/roster"  # Optional read-only roster sync

    # --- Release 3.x: AI-assisted analysis ---
    ai_include_roster: bool = True      # Put JMRI roster names / function labels into the digest and prompt
    ai_max_rows: int = 150              # Most event rows included in a generated prompt (20-400)
    ai_enabled: bool = True             # False = "Disable AI functions" chosen in Setup: AI Assist is greyed out, nothing is sent
    gemini_api_key: str = ""            # Optional free Google AI Studio key (stored only here; redacted in Submit Logs)
    gemini_model: str = ""              # Legacy (3.0/early 3.1): moved into ai_primary_* the first time AI settings are saved
    groq_api_key: str = ""              # Optional free Groq key (console.groq.com/keys); stored only here, redacted in Submit Logs
    ai_primary_provider: str = ""       # "gemini" or "groq": which provider the chat uses by default
    ai_primary_model: str = ""          # chosen from that provider's live model list; never hard-coded
    ai_backup_provider: str = ""        # backup may be on either provider; "" = no backup
    ai_backup_model: str = ""           # tried once, automatically, when the primary is busy, limited or gone


def load_config() -> AppConfig:
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            valid_keys = AppConfig.__dataclass_fields__.keys()
            filtered = {k: v for k, v in data.items() if k in valid_keys}
            return AppConfig(**filtered)
        except Exception:
            pass
    return AppConfig()


def save_config(cfg: AppConfig) -> None:
    CONFIG_FILE.write_text(json.dumps(asdict(cfg), indent=2), encoding="utf-8")
