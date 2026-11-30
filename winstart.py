"""Windows integration: start-at-boot (HKCU Run key) and tray-icon promotion. No-ops on other platforms."""
import os
import sys
from pathlib import Path
from typing import List, Optional

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "TotalTrainTool"


def launch_command(extra_args: Optional[List[str]] = None) -> List[str]:
    """Command line that starts this app: the frozen .exe, or pythonw + app.py when running from source."""
    extra = list(extra_args or [])
    if getattr(sys, "frozen", False):
        return [sys.executable, *extra]
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return [str(pyw if pyw.exists() else exe), str(Path(__file__).with_name("app.py")), *extra]


def _quote(parts: List[str]) -> str:
    return " ".join(f'"{p}"' if (" " in p or not p) else p for p in parts)


def boot_command() -> str:
    return _quote(launch_command(["--boot"]))


def is_boot_enabled() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
            return True
    except Exception:
        return False


def set_boot(enabled: bool) -> bool:
    """Add / remove the per-user Run entry. Returns True if the registry now matches `enabled`."""
    try:
        import winreg
    except ImportError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, boot_command())
            else:
                try:
                    winreg.DeleteValue(k, RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def promote_tray_icon() -> bool:
    """Best effort: ask Windows 11 to show our tray icon on the taskbar instead of the hidden overflow.

    Windows keeps a per-app entry under HKCU\\Control Panel\\NotifyIconSettings once an icon has been shown;
    setting IsPromoted=1 pins it. Only done for the packaged .exe (a source run would pin pythonw.exe).
    """
    if not getattr(sys, "frozen", False):
        return False
    try:
        import winreg
        me = os.path.normcase(sys.executable)
        done = False
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\NotifyIconSettings") as root:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
                        path, _ = winreg.QueryValueEx(k, "ExecutablePath")
                        if os.path.normcase(str(path)) == me:
                            winreg.SetValueEx(k, "IsPromoted", 0, winreg.REG_DWORD, 1)
                            done = True
                except OSError:
                    continue
        return done
    except Exception:
        return False


def single_instance(name: str = "Local\\TotalTrainToolTray") -> bool:
    """True if this is the only tray instance (named mutex). Always True off Windows."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        h = ctypes.windll.kernel32.CreateMutexW(None, False, name)
        single_instance._h = h              # keep the handle alive for the process lifetime
        return ctypes.windll.kernel32.GetLastError() != 183      # ERROR_ALREADY_EXISTS
    except Exception:
        return True
