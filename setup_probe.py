"""Passive hardware and service probing helpers for the First-Run Setup Wizard."""
import re
import socket
import string
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any, Dict, List, Tuple

import jmri_info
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


# A WiThrottle server (JMRI or LNWI) speaks first. Its opening lines start with these codes: VN protocol version,
# HT server type, RL roster list, PPA track power, PTT/PTL turnout and route lists, PW web port, * heartbeat.
WITHROTTLE_OPENER = re.compile(r"^(?:VN\d|HT(?!TP)\S|RL\d|PPA[012]|PTT|PTL|PW\d|\*\d)")


def classify_withrottle_banner(lines: List[str]) -> bool:
    """True if the first line the server sent looks like a WiThrottle opening line."""
    for line in lines:
        text = (line or "").strip()
        if text:
            return bool(WITHROTTLE_OPENER.match(text))
    return False


def probe_withrottle(host: str, port: int = 12090, connect_timeout: float = 0.8, banner_wait: float = 1.5) -> Dict[str, Any]:
    """Passively connect and listen for the WiThrottle greeting. Nothing is ever sent.

    Returns {"ok": a WiThrottle greeting was received, "listening": something accepted the connection, "msg": text}.
    A plain port 12090 listener that is not WiThrottle (or a server that sends nothing) is reported as not verified.
    """
    try:
        sock = socket.create_connection((host, int(port)), timeout=connect_timeout)
    except Exception:
        return {"ok": False, "listening": False, "msg": "Not listening"}
    with sock:
        sock.settimeout(banner_wait)
        data = b""
        try:
            data = sock.recv(512)
        except socket.timeout:
            return {"ok": False, "listening": True,
                    "msg": "Port open, but no WiThrottle greeting was received (another program may be using it)"}
        except OSError:
            data = b""
    if not data:
        return {"ok": False, "listening": True,
                "msg": "Port open, but the server closed the connection at once (an LNWI already at its "
                       "4-device limit does this)"}
    lines = data.decode("ascii", errors="ignore").splitlines()
    if classify_withrottle_banner(lines):
        first = next((l.strip() for l in lines if l.strip()), "")
        return {"ok": True, "listening": True, "msg": f"Verified WiThrottle server ({first[:24]})"}
    return {"ok": False, "listening": True, "msg": "Port open, but the reply is not a WiThrottle greeting"}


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


COM_OPEN_TIMEOUT = 2.5      # seconds a port may take to open before it is reported as not responding


def _try_open_port(serial_mod: Any, device: str) -> Dict[str, Any]:
    """Open and close one port. Returns {accessible, in_use, ms}. Some virtual ports (Bluetooth, for example) take
    seconds to answer, so this runs in a worker thread with a time limit."""
    t0 = time.monotonic()
    try:
        ser = serial_mod.Serial(port=device, baudrate=57600, timeout=0.05)
        ser.close()
        return {"accessible": True, "in_use": False, "ms": int((time.monotonic() - t0) * 1000)}
    except Exception as exc:
        msg = str(exc)
        in_use = "PermissionError" in msg or "Access is denied" in msg or "in use" in msg.lower()
        return {"accessible": False, "in_use": in_use, "ms": int((time.monotonic() - t0) * 1000)}


def probe_com_ports(check_open: bool = True) -> List[Dict[str, Any]]:
    """Return detected serial/COM ports, identifying Digitrax/LocoNet USB hardware.

    Ports are open-checked at the same time, each with a time limit, so one slow or stuck port cannot hold up the scan.
    A port that does not answer in time is reported as such (timed_out) and is not offered as available."""
    results: List[Dict[str, Any]] = []
    try:
        import serial
        import serial.tools.list_ports
        ports = list(serial.tools.list_ports.comports())
    except Exception:
        return results

    devices = [getattr(p, "device", "") or str(p) for p in ports]
    checks: Dict[str, Dict[str, Any]] = {}
    if check_open and devices:
        pool = ThreadPoolExecutor(max_workers=min(8, len(devices)), thread_name_prefix="comprobe")
        futures = {d: pool.submit(_try_open_port, serial, d) for d in devices}
        deadline = time.monotonic() + COM_OPEN_TIMEOUT
        for d, f in futures.items():
            try:
                checks[d] = f.result(timeout=max(0.05, deadline - time.monotonic()))
            except FutureTimeout:
                checks[d] = {"accessible": False, "in_use": False, "ms": int(COM_OPEN_TIMEOUT * 1000), "timed_out": True}
            except Exception:
                checks[d] = {"accessible": False, "in_use": False, "ms": 0}
        pool.shutdown(wait=False, cancel_futures=True)      # a port stuck in the driver is abandoned, not waited for

    for p, device in zip(ports, devices):
        desc = getattr(p, "description", "") or ""
        mfg = getattr(p, "manufacturer", "") or ""
        prod = getattr(p, "product", "") or ""
        hwid = getattr(p, "hwid", "") or ""
        vid = getattr(p, "vid", None)

        blob = f"{desc} {mfg} {prod} {hwid}".lower()
        is_digitrax = (vid == DIGITRAX_VID) or any(kw in blob for kw in DIGITRAX_KEYWORDS)
        is_usb_serial = is_digitrax or (vid in USB_SERIAL_VIDS) or ("usb" in blob)

        chk = checks.get(device) or {"accessible": True, "in_use": False, "ms": 0}
        accessible, in_use, timed_out = bool(chk["accessible"]), bool(chk["in_use"]), bool(chk.get("timed_out"))

        if is_digitrax:
            status = "Digitrax / LocoNet USB (Available)" if accessible else (
                "Digitrax / LocoNet USB (In use, e.g. JMRI)" if in_use else
                "Digitrax / LocoNet USB (Did not respond)" if timed_out else "Digitrax / LocoNet USB (Unavailable)"
            )
        elif is_usb_serial:
            status = "USB Serial (not verified as Digitrax)" if accessible else (
                "USB Serial (In use)" if in_use else
                "USB Serial (Did not respond)" if timed_out else "USB Serial (Unavailable)"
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
            "timed_out": timed_out,
            "open_ms": int(chk.get("ms") or 0),
            "status": status,
        })

    results.sort(key=lambda r: (0 if r["is_digitrax"] else 1 if r["is_usb_serial"] else 2, r["device"]))
    return results


def probe_jmri_web_roster(url: str = "http://127.0.0.1:12080/json/roster", timeout: float = 1.0) -> Tuple[bool, int, str]:
    """Read-only HTTP GET probe for JMRI Web Server JSON roster."""
    try:
        data = fetch_json_roster(url, timeout=timeout)
        count = len(data) if isinstance(data, list) else 0
        if count == 0:
            return True, 0, ("Reachable, but its roster is EMPTY (0 locos). Add locomotives in JMRI "
                             "(or use a local roster file) before syncing")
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


def _ports_to_try(configured: int, default: int) -> List[int]:
    """The port JMRI's files say, then the default port: a file that was read wrongly must not hide a server that is
    answering where JMRI normally puts it."""
    return [configured] if configured == default else [configured, default]


def _probe_l2(ports) -> Dict[str, Any]:
    port, ok, msg = ports[0], False, ""
    for i, p in enumerate(ports):
        r_ok, r_msg = probe_loconet_over_tcp("127.0.0.1", p)
        if i == 0 or r_ok:
            port, ok, msg = p, r_ok, r_msg
        if r_ok:
            break
    return {"port": port, "ok": ok, "msg": msg}


def _probe_l3(ports) -> Dict[str, Any]:
    port, res = ports[0], {}
    for i, p in enumerate(ports):
        r = probe_withrottle("127.0.0.1", p)
        if i == 0 or r["ok"]:
            port, res = p, r
        if r["ok"]:
            break
    return {"port": port, "res": res}


def _probe_web(ports) -> Dict[str, Any]:
    port, ok, count, msg = ports[0], False, 0, ""
    for i, p in enumerate(ports):
        r_ok, r_count, r_msg = probe_jmri_web_roster(f"http://127.0.0.1:{p}/json/roster")
        if i == 0 or r_ok:
            port, ok, count, msg = p, r_ok, r_count, r_msg
        if r_ok:
            break
    return {"port": port, "ok": ok, "count": count, "msg": msg}


def probe_all() -> Dict[str, Any]:
    """Run all passive Layer 2, Layer 3, and Roster probes.

    The probes do not depend on each other (apart from reading JMRI's files first, for its ports), so they run at the
    same time: a refused connection on Windows takes about a second, and they would otherwise add up."""
    timings: Dict[str, int] = {}                  # milliseconds per probe, for the program log

    def timed(name: str, fn, *args):
        t0 = time.monotonic()
        try:
            return fn(*args)
        finally:
            timings[name] = int((time.monotonic() - t0) * 1000)

    jmri = timed("jmri_files", jmri_info.scan)    # read-only look at an installed JMRI; its ports are probed below
    d = jmri_info.DEFAULT_PORTS
    t_all = time.monotonic()
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="setupprobe") as pool:
        f_com = pool.submit(timed, "com", probe_com_ports, True)
        f_l2 = pool.submit(timed, "l2_tcp", _probe_l2, _ports_to_try(jmri.ports["loconet_tcp"], d["loconet_tcp"]))
        f_l3 = pool.submit(timed, "l3_jmri", _probe_l3, _ports_to_try(jmri.ports["withrottle"], d["withrottle"]))
        f_web = pool.submit(timed, "web_roster", _probe_web, _ports_to_try(jmri.ports["web"], d["web"]))
        f_lnwi = pool.submit(timed, "lnwi", probe_withrottle, "192.168.7.1", 12090)
        f_roster = pool.submit(timed, "roster_files", autodetect_roster_paths)
        f_wifi = pool.submit(timed, "wifi", probe_wifi_networks)
        f_fw = pool.submit(timed, "firewall", check_firewall_rule_exists)
        com_ports, l2, l3, web = f_com.result(), f_l2.result(), f_l3.result(), f_web.result()
        lnwi, roster_paths, wifi_info, fw_exists = f_lnwi.result(), f_roster.result(), f_wifi.result(), f_fw.result()
    timings["probes_total"] = int((time.monotonic() - t_all) * 1000)

    return {
        "com_ports": com_ports,
        "jmri_tcp": {"host": "127.0.0.1", "port": l2["port"], "ok": l2["ok"], "msg": l2["msg"]},
        "lnwi": {"host": "192.168.7.1", "port": 12090, **lnwi},
        "jmri_wt": {"host": "127.0.0.1", "port": l3["port"], **l3["res"]},
        "wifi": wifi_info,
        "firewall_8080": fw_exists,
        "roster_paths": roster_paths,
        "jmri": jmri,
        "timings": timings,
        "web_roster": {
            "url": f"http://127.0.0.1:{web['port']}/json/roster",
            "port": web["port"],
            "ok": web["ok"],
            "count": web["count"],
            "msg": web["msg"],
        },
    }


def _state(d: Dict[str, Any]) -> str:
    d = d or {}
    return "verified" if d.get("ok") else "port-open-not-verified" if d.get("listening") else "not-found"


def _l2_state(d: Dict[str, Any]) -> str:
    d = d or {}
    if d.get("ok"):
        return "verified"
    return "port-open-not-verified" if str(d.get("msg") or "").startswith("Port open") else "not-found"


def probe_log_summary(res: Dict[str, Any]) -> str:
    """One privacy-safe line for the program log: what the setup scan found. Counts and status words only: no
    Wi-Fi names, folder paths, COM port names or error text."""
    ports = res.get("com_ports", []) or []
    digitrax = [p for p in ports if p.get("is_digitrax")]
    digitrax_free = [p for p in digitrax if p.get("accessible")]
    web = res.get("web_roster", {}) or {}
    return ("SETUP SCAN: layer2 com_ports=%d digitrax=%d digitrax_available=%d jmri_loconet_tcp=%s | "
            "layer3 lnwi=%s jmri_withrottle=%s | roster local_files=%d jmri_web=%s | firewall_8080=%s"
            % (len(ports), len(digitrax), len(digitrax_free),
               _l2_state(res.get("jmri_tcp")),
               _state(res.get("lnwi")), _state(res.get("jmri_wt")),
               len(res.get("roster_paths", []) or []), ("reachable" if web.get("count") else "reachable-empty") if web.get("ok") else "not-found",
               "present" if res.get("firewall_8080") else "missing"))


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
