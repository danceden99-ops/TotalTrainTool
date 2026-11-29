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
    l2_mode: str = "simulator"  # "direct_usb", "loconet_over_tcp", or "simulator"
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

    # Logging & Display
    log_dir: str = str(APP_DIR / "logs")
    log_level: str = "verbose"          # "off", "alerts", "normal", or "verbose"
    max_log_messages: int = 2000        # Auto-reset event log after N messages
    auto_export_on_reset: bool = False  # Auto-save CSV before resetting at max_log_messages
    max_log_file_mb: float = 10.0       # Max size (MB) per exported log file / logs folder cap
    hide_idle_traffic: bool = False
    address_filter: str = ""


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
