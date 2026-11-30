"""Windows network helpers for the Layer 3 setup screen: adapter status, Wi-Fi scan and join.

Nothing here touches LocoNet or the layout. Join / auto-connect change only this PC's own Wi-Fi settings and
only when the user clicks the matching button. Passwords are used for one `netsh` call and never stored or logged.
"""
import json
import logging
import os
import socket
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

log = logging.getLogger("totaltraintool")      # written to totaltraintool.log in the log folder
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run(cmd: List[str], timeout: float = 15.0) -> Tuple[int, str]:
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                            creationflags=_NO_WINDOW, errors="replace")
        return cp.returncode, (cp.stdout or "") + (cp.stderr or "")
    except Exception as exc:                       # missing netsh/powershell (non-Windows), timeout, ...
        return 1, str(exc)


# ----------------------------------------------------------------------------------------------- adapters
_PS_ADAPTERS = (
    "$a=@(Get-NetAdapter -Physical -ErrorAction SilentlyContinue | "
    "Select-Object Name,InterfaceDescription,Status,PhysicalMediaType,InterfaceIndex);"
    "$i=@(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | "
    "Select-Object InterfaceIndex,IPAddress,PrefixLength);"
    "$g=@(Get-NetIPConfiguration -ErrorAction SilentlyContinue | ForEach-Object "
    "{[pscustomobject]@{InterfaceIndex=$_.InterfaceIndex;Gateway=($_.IPv4DefaultGateway.NextHop)}});"
    "ConvertTo-Json -Depth 4 -Compress ([pscustomobject]@{adapters=$a;ips=$i;gateways=$g})"
)


def classify_adapter(name: str, media: str, description: str = "") -> str:
    text = f"{name} {media} {description}".lower()
    if "802.11" in text or "wireless" in text or "wi-fi" in text or "wifi" in text or "wlan" in text:
        return "wifi"
    if "802.3" in text or "ethernet" in text or "gbe" in text:
        return "ethernet"
    return "other"


def parse_adapters(ps_json: str) -> List[Dict[str, Any]]:
    """Turn the PowerShell JSON into [{name, kind, status, ips, gateway, description}] (Ethernet first)."""
    try:
        data = json.loads(ps_json)
    except Exception:
        return []

    def as_list(v: Any) -> List[Any]:
        return v if isinstance(v, list) else ([] if v is None else [v])

    ips: Dict[int, List[str]] = {}
    for row in as_list(data.get("ips")):
        ips.setdefault(row.get("InterfaceIndex"), []).append(f"{row.get('IPAddress')}/{row.get('PrefixLength')}")
    gws = {r.get("InterfaceIndex"): r.get("Gateway") for r in as_list(data.get("gateways")) if r.get("Gateway")}
    out = []
    for a in as_list(data.get("adapters")):
        idx = a.get("InterfaceIndex")
        media = str(a.get("PhysicalMediaType") or "")
        out.append({
            "name": a.get("Name") or "?",
            "description": a.get("InterfaceDescription") or "",
            "kind": classify_adapter(a.get("Name") or "", media, a.get("InterfaceDescription") or ""),
            "status": a.get("Status") or "Unknown",
            "ips": ips.get(idx, []),
            "gateway": gws.get(idx, ""),
        })
    order = {"ethernet": 0, "wifi": 1, "other": 2}
    out.sort(key=lambda r: (order[r["kind"]], r["name"]))
    return out


def _kv_blocks(text: str) -> List[Dict[str, str]]:
    """Split netsh 'Key : Value' output into one dict per blank-line separated block."""
    blocks, cur = [], {}
    for line in text.splitlines():
        if not line.strip():
            if cur:
                blocks.append(cur)
                cur = {}
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            cur.setdefault(k.strip().lower(), v.strip())
    if cur:
        blocks.append(cur)
    return blocks


def parse_wlan_interfaces(text: str) -> Dict[str, Dict[str, str]]:
    """`netsh wlan show interfaces` -> {interface name: {state, ssid, signal, profile}}"""
    res: Dict[str, Dict[str, str]] = {}
    for b in _kv_blocks(text):
        name = b.get("name")
        if name:
            res[name] = {"state": b.get("state", ""), "ssid": b.get("ssid", ""),
                         "signal": b.get("signal", ""), "profile": b.get("profile", "")}
    return res


def get_adapters() -> List[Dict[str, Any]]:
    """Ethernet / Wi-Fi adapters with IPv4 address, link status and (for Wi-Fi) SSID / signal."""
    code, out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_ADAPTERS], timeout=20)
    adapters = parse_adapters(out) if code == 0 else []
    _, wl = _run(["netsh", "wlan", "show", "interfaces"])
    wifi = parse_wlan_interfaces(wl)
    for a in adapters:
        info = wifi.get(a["name"])
        if info:
            a["kind"] = "wifi"
            a["ssid"], a["signal"], a["wifi_state"], a["profile"] = (
                info["ssid"], info["signal"], info["state"], info["profile"])
    for name, info in wifi.items():                # Wi-Fi radios that Get-NetAdapter did not list
        if not any(a["name"] == name for a in adapters):
            adapters.append({"name": name, "description": "", "kind": "wifi", "status": info["state"] or "Unknown",
                             "ips": [], "gateway": "", "ssid": info["ssid"], "signal": info["signal"],
                             "wifi_state": info["state"], "profile": info["profile"]})
    return adapters


def adapter_rows(adapters: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Flatten adapters into display rows for a table."""
    rows = []
    for a in adapters:
        if a["kind"] == "other":
            continue
        label = "Ethernet" if a["kind"] == "ethernet" else "Wi-Fi"
        detail = ""
        if a["kind"] == "wifi":
            if a.get("ssid"):
                detail = f'{a["ssid"]} ({a.get("signal", "")})'
            else:
                detail = a.get("wifi_state", "") or "not connected"
        rows.append({"adapter": a["name"], "type": label, "status": a["status"],
                     "ip": ", ".join(a["ips"]) or "-", "gateway": a.get("gateway") or "-", "network": detail or "-"})
    return rows


# ----------------------------------------------------------------------------------------------- scanning
def parse_scan(text: str) -> List[Dict[str, Any]]:
    """`netsh wlan show networks mode=bssid` -> [{ssid, auth, signal(int %), secured}] strongest first."""
    nets: Dict[str, Dict[str, Any]] = {}
    cur: Optional[Dict[str, Any]] = None
    for line in text.splitlines():
        m = re.match(r"^\s*SSID\s+\d+\s*:\s*(.*)$", line, re.I)
        if m:
            ssid = m.group(1).strip()
            cur = nets.setdefault(ssid or "(hidden)", {"ssid": ssid or "(hidden)", "auth": "", "signal": 0})
            continue
        if cur is None or ":" not in line:
            continue
        k, v = (x.strip() for x in line.split(":", 1))
        kl = k.lower()
        if kl.startswith("authentication") and not cur["auth"]:
            cur["auth"] = v
        elif kl.startswith("signal"):
            try:
                cur["signal"] = max(cur["signal"], int(v.rstrip("%").strip()))
            except ValueError:
                pass
    out = list(nets.values())
    for n in out:
        n["secured"] = n["auth"].lower() not in ("open", "")
    out.sort(key=lambda n: -n["signal"])
    return out


def explain_empty_scan(raw: str, code: int) -> str:
    """Turn an empty `netsh wlan show networks` result into something the user can act on."""
    low = (raw or "").lower()
    if "location" in low or "permission" in low or "elevation" in low:
        return ("Windows blocked the scan: Wi-Fi scanning needs Location access. Open Settings > Privacy & security > "
                "Location, turn on Location services and 'Let desktop apps access your location', then scan again. "
                f"(netsh said: {raw.strip()[:160]})")
    if "wlan autoconfig" in low or "not running" in low:
        return "The Windows 'WLAN AutoConfig' service is not running, so Wi-Fi cannot be scanned."
    if "no wireless interface" in low or "no wireless" in low or "there is no" in low:
        return "Windows reports no Wi-Fi adapter on this PC (or Wi-Fi is turned off / airplane mode)."
    if not raw.strip():
        return f"The scan returned nothing (netsh exit code {code}). Check that Wi-Fi is switched on."
    return ("No networks were listed. Wi-Fi may be off, or this adapter is mid-scan - wait a few seconds and press Scan "
            f"again. (netsh said: {raw.strip()[:160]})")


def scan_wifi(interface: str = "") -> Tuple[List[Dict[str, Any]], str]:
    """Scan for Wi-Fi networks. Returns (networks, problem); `problem` is non-empty whenever nothing was found."""
    cmd = ["netsh", "wlan", "show", "networks", "mode=bssid"]
    if interface:
        cmd.append(f"interface={interface}")
    code, out = _run(cmd, timeout=20)
    nets = parse_scan(out)
    if not nets and interface:                       # adapter name rejected? retry without it
        code2, out2 = _run(["netsh", "wlan", "show", "networks", "mode=bssid"], timeout=20)
        nets2 = parse_scan(out2)
        if nets2:
            code, out, nets = code2, out2, nets2
    if not nets:
        msg = explain_empty_scan(out, code)
        log.warning("WIFI scan found nothing (interface=%s, exit=%s): %s | raw=%r", interface or "any", code, msg,
                    out.strip()[:500])
        return [], msg
    log.info("WIFI scan (interface=%s): %d network(s): %s", interface or "any", len(nets),
             ", ".join(f'{n["ssid"]}@{n["signal"]}%' for n in nets[:12]))
    return nets, ""


def saved_profiles() -> List[str]:
    _, out = _run(["netsh", "wlan", "show", "profiles"])
    return [m.group(1).strip() for m in re.finditer(r"All User Profile\s*:\s*(.+)", out)] + \
           [m.group(1).strip() for m in re.finditer(r"^\s*User Profile\s*:\s*(.+)$", out, re.M)]


# ----------------------------------------------------------------------------------------------- join
def build_profile_xml(ssid: str, password: str, auth: str) -> str:
    """Wi-Fi profile XML for netsh. Open / WPA2-Personal / WPA3-Personal (with a password)."""
    a = (auth or "").lower()
    s, p = escape(ssid), escape(password or "")
    if not password:
        sec = "<authEncryption><authentication>open</authentication><encryption>none</encryption>" \
              "<useOneX>false</useOneX></authEncryption>"
    else:
        scheme = "WPA3SAE" if "wpa3" in a or "sae" in a else "WPA2PSK"
        sec = (f"<authEncryption><authentication>{scheme}</authentication><encryption>AES</encryption>"
               f"<useOneX>false</useOneX></authEncryption>"
               f"<sharedKey><keyType>passPhrase</keyType><protected>false</protected><keyMaterial>{p}</keyMaterial></sharedKey>")
    return (
        '<?xml version="1.0"?>'
        '<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">'
        f"<name>{s}</name><SSIDConfig><SSID><name>{s}</name></SSID></SSIDConfig>"
        "<connectionType>ESS</connectionType><connectionMode>manual</connectionMode>"
        f"<MSM><security>{sec}</security></MSM></WLANProfile>"
    )


def join_wifi(ssid: str, password: str = "", auth: str = "", interface: str = "") -> Tuple[bool, str]:
    log.info("WIFI join attempt: ssid=%r interface=%s auth=%s password_supplied=%s",
             ssid, interface or "default", auth or "?", bool(password))
    ok, msg = _join_wifi(ssid, password, auth, interface)
    (log.info if ok else log.error)("WIFI join %s: ssid=%r detail=%s", "requested OK" if ok else "FAILED", ssid, msg[:300])
    return ok, msg


def _join_wifi(ssid: str, password: str = "", auth: str = "", interface: str = "") -> Tuple[bool, str]:
    """Join `ssid`. Uses an existing saved profile when there is no password; otherwise creates one.

    New profiles are created with connectionMode=manual so Windows will not auto-join them later.
    """
    if not ssid:
        return False, "Choose a network first."
    iface = [f"interface={interface}"] if interface else []
    if not password and ssid in saved_profiles():
        code, out = _run(["netsh", "wlan", "connect", f"name={ssid}", *iface], timeout=15)
        return code == 0, out.strip() or "Connect requested."
    if auth and auth.lower() not in ("open", "") and not password:
        return False, "This network is secured - enter its password."
    tmp = Path(tempfile.mkdtemp(prefix="ttt_wifi_"))
    xml = tmp / "profile.xml"
    try:
        xml.write_text(build_profile_xml(ssid, password, auth), encoding="utf-8")
        code, out = _run(["netsh", "wlan", "add", "profile", f"filename={xml}", *iface, "user=current"])
        if code != 0:
            return False, out.strip()[:300] or "Could not add the Wi-Fi profile."
        code, out = _run(["netsh", "wlan", "connect", f"name={ssid}", *iface], timeout=15)
        return code == 0, out.strip() or "Connect requested."
    finally:
        try:
            xml.unlink()
            tmp.rmdir()
        except OSError:
            pass


def set_autoconnect(profile: str, enabled: bool, interface: str = "") -> Tuple[bool, str]:
    """Stop (or allow) Windows automatically re-joining a saved Wi-Fi profile, e.g. the home LAN."""
    if not profile:
        return False, "No profile name."
    iface = [f"interface={interface}"] if interface else []
    code, out = _run(["netsh", "wlan", "set", "profileparameter", f"name={profile}",
                      f"connectionmode={'auto' if enabled else 'manual'}", *iface])
    (log.info if code == 0 else log.error)("WIFI auto-connect %s for profile %r: %s",
                                           "ON" if enabled else "OFF", profile, out.strip()[:200])
    return code == 0, out.strip() or "Done."


def disconnect_wifi(interface: str = "") -> Tuple[bool, str]:
    iface = [f"interface={interface}"] if interface else []
    code, out = _run(["netsh", "wlan", "disconnect", *iface])
    return code == 0, out.strip() or "Disconnected."


# ----------------------------------------------------------------------------------------------- LNWI status
_last_lnwi_state = {"key": None}


def _tcp_reachable(host: str, port: int, timeout: float = 1.0) -> Tuple[bool, str]:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True, "reachable"
    except Exception as exc:
        return False, str(exc)


def lnwi_prefix(ssid_note: str) -> str:
    """'Dtx1-LnServer_XXXX-7' -> 'dtx1-lnserver' (match any LNWI); a full SSID is matched as-is."""
    note = (ssid_note or "").strip()
    if not note or "XXXX" in note.upper():
        note = note.split("_")[0] if note else "Dtx1-LnServer"
    return note.lower()


def lnwi_status(ssid_note: str, host: str, port: int, adapters: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Is this PC on the LNWI Wi-Fi network, and does the LNWI answer? -> {color, headline, detail, ssid, ip}.

    color: 'green' (joined and LNWI reachable), 'orange' (joined, but LNWI not answering), 'red' (not joined).
    State changes are written to the program log for troubleshooting.
    """
    adapters = adapters if adapters is not None else get_adapters()
    prefix = lnwi_prefix(ssid_note)
    wifi = [a for a in adapters if a.get("kind") == "wifi"]
    joined = [a for a in wifi if a.get("ssid") and a["ssid"].lower().startswith(prefix)]
    if not joined:
        elsewhere = [f'{a["name"]}: {a["ssid"]}' for a in wifi if a.get("ssid")]
        res = {"color": "red", "headline": "NOT connected to the LNWI Wi-Fi network",
               "detail": ("PC Wi-Fi is on " + "; ".join(elsewhere)) if elsewhere else
                         ("No Wi-Fi adapter connected to any network" if wifi else "No Wi-Fi adapter found"),
               "ssid": "", "ip": ""}
        key = ("red", res["detail"])
    else:
        a = joined[0]
        ip = a["ips"][0].split("/")[0] if a.get("ips") else ""
        ok, why = _tcp_reachable(host, port) if host else (False, "no LNWI address set")
        weak = ""
        try:
            weak = " (weak signal)" if int(str(a.get("signal", "100")).rstrip("%")) < 30 else ""
        except ValueError:
            pass
        if ok:
            res = {"color": "green", "headline": f'CONNECTED to LNWI Wi-Fi "{a["ssid"]}"{weak}',
                   "detail": f"PC address {ip or '?'} on {a['name']}; LNWI answers at {host}:{port}",
                   "ssid": a["ssid"], "ip": ip}
        else:
            res = {"color": "orange", "headline": f'Joined "{a["ssid"]}" but the LNWI is not answering{weak}',
                   "detail": f"PC address {ip or '?'} on {a['name']}; {host}:{port} - {why}",
                   "ssid": a["ssid"], "ip": ip}
        key = (res["color"], a["ssid"], ip, why if not ok else "ok")
    if key != _last_lnwi_state["key"]:
        _last_lnwi_state["key"] = key
        (log.info if res["color"] == "green" else log.warning)("LNWI status -> %s: %s | %s",
                                                               res["color"].upper(), res["headline"], res["detail"])
    return res
