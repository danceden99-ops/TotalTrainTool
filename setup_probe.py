"""Passive hardware and service probing helpers for the First-Run Setup Wizard."""
import re
import socket
import string
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Tuple

from roster_loader import autodetect_roster_paths, fetch_json_roster

ROSTER_FILE_EXTS = {".xml", ".roster", ".zip", ".csv", ".json"}


DIGITRAX_VID = 0x04D8
DIGITRAX_KEYWORDS = ("digitrax", "dcs52", "dcs210", "dcs240", "pr3", "pr4", "locobuffer")
USB_SERIAL_VIDS = {0x0403, 0x10C4, 0x1A86, 0x067B}


def probe_tcp(host: str, port: int, timeout: float = 0.8) -> Tuple[bool, str]:
    """Passively test whether a TCP port accepts connections without sending any data."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True, "Reachable"
    except Exception as exc:
        return False, str(exc)


def probe_loconet_over_tcp(host: str = "127.0.0.1", port: int = 1234, timeout: float = 0.8) -> Tuple[bool, str]:
    """Passively connect to host:port and verify JMRI LocoNetOverTcp's VERSION banner.

    HTTP/AI servers like LM Studio or Ollama on localhost:1234 send nothing on bare TCP connect
    and will be rejected instead of misidentified as LocoNetOverTcp.
    """
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as sock:
            sock.settimeout(0.6)
            try:
                data = sock.recv(256)
            except socket.timeout:
                return False, "Port open, but no LocoNetOverTcp VERSION banner (another service, e.g. LM Studio/Ollama)"
            text = data.decode("ascii", errors="ignore").strip()
            first_line = text.splitlines()[0] if text else ""
            if first_line.startswith("VERSION ") or first_line.startswith("RECEIVE "):
                return True, f"Verified JMRI LocoNetOverTcp ({first_line[:48]})"
            if not first_line:
                return False, "Port open, but no LocoNetOverTcp VERSION banner received"
            return False, "Port open, but response is not LocoNetOverTcp"
    except Exception:
        return False, "Not listening"


def probe_com_ports(check_open: bool = True) -> List[Dict[str, Any]]:
    """Return detected serial/COM ports, identifying Digitrax/LocoNet USB hardware."""
    results: List[Dict[str, Any]] = []
    try:
        import serial
        import serial.tools.list_ports
        ports = list(serial.tools.list_ports.comports())
    except Exception:
        return results

    for p in ports:
        device = getattr(p, "device", "") or str(p)
        desc = getattr(p, "description", "") or ""
        mfg = getattr(p, "manufacturer", "") or ""
        prod = getattr(p, "product", "") or ""
        hwid = getattr(p, "hwid", "") or ""
        vid = getattr(p, "vid", None)

        blob = f"{desc} {mfg} {prod} {hwid}".lower()
        is_digitrax = (vid == DIGITRAX_VID) or any(kw in blob for kw in DIGITRAX_KEYWORDS)
        is_usb_serial = is_digitrax or (vid in USB_SERIAL_VIDS) or ("usb" in blob)

        accessible = True
        in_use = False
        if check_open:
            try:
                ser = serial.Serial(port=device, baudrate=57600, timeout=0.05)
                ser.close()
            except Exception as exc:
                accessible = False
                msg = str(exc)
                if "PermissionError" in msg or "Access is denied" in msg or "in use" in msg.lower():
                    in_use = True

        if is_digitrax:
            status = "Digitrax / LocoNet USB (Available)" if accessible else (
                "Digitrax / LocoNet USB (In use, e.g. JMRI)" if in_use else "Digitrax / LocoNet USB (Unavailable)"
            )
        elif is_usb_serial:
            status = "USB Serial (not verified as Digitrax)" if accessible else (
                "USB Serial (In use)" if in_use else "USB Serial (Unavailable)"
            )
        else:
            status = "Standard / Virtual COM (not Digitrax USB)"

        results.append({
            "device": device,
            "description": desc,
            "hwid": hwid,
            "vid": vid,
            "is_digitrax": is_digitrax,
            "is_usb_serial": is_usb_serial,
            "accessible": accessible,
            "status": status,
        })

    results.sort(key=lambda r: (0 if r["is_digitrax"] else 1 if r["is_usb_serial"] else 2, r["device"]))
    return results


def probe_jmri_web_roster(url: str = "http://127.0.0.1:12080/json/roster", timeout: float = 1.0) -> Tuple[bool, int, str]:
    """Read-only HTTP GET probe for JMRI Web Server JSON roster."""
    try:
        data = fetch_json_roster(url, timeout=timeout)
        count = len(data) if isinstance(data, list) else 0
        return True, count, f"Reachable ({count} locos)"
    except Exception as exc:
        return False, 0, str(exc)


def probe_wifi_networks(timeout: float = 4.0) -> Dict[str, Any]:
    """Scan visible Windows Wi-Fi SSIDs and check if the PC has multiple uplinks (Ethernet / 2nd Wi-Fi)."""
    ssids: List[str] = []
    current_ssid = ""
    wifi_ifaces = 0
    ethernet_connected = False

    try:
        out = subprocess.check_output(
            ["netsh", "wlan", "show", "networks"],
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in out.splitlines():
            m = re.match(r"^\s*SSID\s+\d+\s*:\s*(.+?)\s*$", line)
            if m:
                ssid = m.group(1).strip()
                if ssid and ssid not in ssids:
                    ssids.append(ssid)
    except Exception:
        pass

    try:
        out_if = subprocess.check_output(
            ["netsh", "wlan", "show", "interfaces"],
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in out_if.splitlines():
            if re.match(r"^\s*Name\s*:", line):
                wifi_ifaces += 1
            m_ssid = re.match(r"^\s*SSID\s*:\s*(.+?)\s*$", line)
            if m_ssid and not current_ssid:
                current_ssid = m_ssid.group(1).strip()
    except Exception:
        pass

    try:
        out_all = subprocess.check_output(
            ["netsh", "interface", "show", "interface"],
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in out_all.splitlines():
            low = line.lower()
            if "connected" in low and "disconnected" not in low and "ethernet" in low:
                ethernet_connected = True
                break
    except Exception:
        pass

    # Put Digitrax LNWI SSIDs first
    ssids.sort(key=lambda s: (0 if ("dtx" in s.lower() or "lnwi" in s.lower() or "lnserver" in s.lower()) else 1, s.lower()))
    return {
        "ssids": ssids,
        "current_ssid": current_ssid,
        "wifi_interfaces": wifi_ifaces,
        "ethernet_connected": ethernet_connected,
        "has_multiple_uplinks": (wifi_ifaces >= 2) or ethernet_connected,
    }


def connect_wifi_ssid(ssid: str, timeout: float = 6.0) -> Tuple[bool, str]:
    """Attempt to connect Windows Wi-Fi to an existing profile for the given SSID."""
    ssid = (ssid or "").strip()
    if not ssid:
        return False, "No SSID selected."
    try:
        proc = subprocess.run(
            ["netsh", "wlan", "connect", f"name={ssid}", f"ssid={ssid}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        msg = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode == 0:
            return True, msg or f"Connection request sent for {ssid}."
        return False, msg or f"Could not connect to {ssid} (connect once via Windows Wi-Fi menu if no profile exists)."
    except Exception as exc:
        return False, str(exc)


FIREWALL_RULE_NAME = "TotalTrainTool NiceGUI (Port 8080)"


def check_firewall_rule_exists(rule_name: str = FIREWALL_RULE_NAME, timeout: float = 3.0) -> bool:
    """Return True if the Windows Firewall inbound rule already exists (no admin needed)."""
    try:
        proc = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule", f"name={rule_name}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode == 0
    except Exception:
        return False


def add_firewall_rule(port: int = 8080, rule_name: str = FIREWALL_RULE_NAME, timeout: float = 30.0) -> Tuple[bool, str]:
    """Prompt via Windows UAC to add an inbound Private-network TCP firewall rule."""
    if check_firewall_rule_exists(rule_name):
        return True, f"Firewall rule '{rule_name}' already exists."
    inner_cmd = (
        f"netsh advfirewall firewall add rule name=\"{rule_name}\" "
        f"dir=in action=allow protocol=TCP localport={int(port)} profile=private"
    )
    ps_cmd = (
        f"Start-Process -FilePath 'cmd.exe' -ArgumentList '/c {inner_cmd}' "
        f"-Verb RunAs -Wait -WindowStyle Hidden"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if check_firewall_rule_exists(rule_name):
            return True, f"Added Windows Firewall inbound TCP port {int(port)} rule (Private network)."
        err = (proc.stderr or proc.stdout or "").strip()
        return False, err or "Firewall rule was not added (UAC prompt may have been cancelled)."
    except Exception as exc:
        return False, str(exc)


def probe_all() -> Dict[str, Any]:
    """Run all passive Layer 2, Layer 3, and Roster probes."""
    com_ports = probe_com_ports(check_open=True)
    jmri_tcp_ok, jmri_tcp_msg = probe_loconet_over_tcp("127.0.0.1", 1234)
    lnwi_ok, lnwi_msg = probe_tcp("192.168.7.1", 12090)
    jmri_wt_ok, jmri_wt_msg = probe_tcp("127.0.0.1", 12090)
    roster_paths = autodetect_roster_paths()
    web_roster_ok, web_roster_count, web_roster_msg = probe_jmri_web_roster()
    wifi_info = probe_wifi_networks()
    fw_exists = check_firewall_rule_exists()

    return {
        "com_ports": com_ports,
        "jmri_tcp": {"host": "127.0.0.1", "port": 1234, "ok": jmri_tcp_ok, "msg": jmri_tcp_msg},
        "lnwi": {"host": "192.168.7.1", "port": 12090, "ok": lnwi_ok, "msg": lnwi_msg},
        "jmri_wt": {"host": "127.0.0.1", "port": 12090, "ok": jmri_wt_ok, "msg": jmri_wt_msg},
        "wifi": wifi_info,
        "firewall_8080": fw_exists,
        "roster_paths": roster_paths,
        "web_roster": {
            "url": "http://127.0.0.1:12080/json/roster",
            "ok": web_roster_ok,
            "count": web_roster_count,
            "msg": web_roster_msg,
        },
    }


def list_directory_entries(path_str: str) -> Tuple[Path, List[Dict[str, Any]]]:
    """List subdirectories and roster-related files for the in-app path browser."""
    if not path_str or path_str == "__DRIVES__":
        drives = [f"{d}:\\" for d in string.ascii_uppercase if Path(f"{d}:\\").exists()]
        if drives:
            return Path(""), [{"name": d, "path": d, "is_dir": True} for d in drives]
        target = Path.home()
    else:
        target = Path(path_str)
        if target.is_file():
            target = target.parent
        if not target.exists():
            target = Path.home()

    entries: List[Dict[str, Any]] = []
    if target.parent != target:
        entries.append({"name": ".. (Parent Folder)", "path": str(target.parent), "is_dir": True})
    elif Path("C:\\").exists():
        entries.append({"name": ".. (Drives)", "path": "__DRIVES__", "is_dir": True})

    try:
        children = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        for child in children:
            if child.name.startswith(".") and child.name.lower() != ".jmri":
                continue
            if child.is_dir():
                entries.append({"name": child.name, "path": str(child), "is_dir": True})
            elif child.suffix.lower() in ROSTER_FILE_EXTS:
                entries.append({"name": child.name, "path": str(child), "is_dir": False})
    except OSError:
        pass
    return target, entries
