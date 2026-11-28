# TotalTrainTool — Passive DCC Protocol Sniffer & Diagnostic Suite

**TotalTrainTool** is a passive, read-only Windows diagnostic and protocol-sniffing application built with **Python + NiceGUI**. It is tailored for model railroad layouts using a **Digitrax DCS52 Zephyr Express**, a **Digitrax LNWI (LocoNet WiFi Interface)**, and an optional **JMRI** server.

The tool runs a local web server on your Windows PC and serves a live tabbed dashboard at `http://localhost:8080` (with a clean upgrade path to view the dashboard from roaming phones/tablets over your home Wi-Fi LAN).

---

## Project Scope & Safety Boundary

* **Approved Scope (Phase 1 & Phase 2):**
  * **Layer 2 — Control Bus (Digitrax LocoNet):** Captures and decodes LocoNet frames via the DCS52 rear USB port or JMRI's `LocoNetOverTcp` server. Tracks the DCS52's 20-slot table, `SLOTMAX` exhaustion, `STEAL`/`DISPATCH` events, consist/MU state, speed-step modes (14/28/128), `SWITCH` turnout commands, and `OpSw` activity.
  * **Layer 3 — Network & Throttle (WiThrottle / LNWI):** Passively connects to the LNWI (`192.168.7.1:12090` by default) or JMRI WiThrottle server to monitor connection reachability, handshake latency, server version, heartbeat interval, track power status, and 4-device LNWI capacity issues.
* **Out of Scope (Not Approved):**
  * **Phase 3 / Layer 1 (Raw Track Signal Capture):** Any hardware build requiring an external `6N137` optocoupler and microcontroller tapping `RAIL A/B` or `PROG A/B` is excluded.
* **Strict Passive / Read-Only Mode:**
  * Phase 1 and Phase 2 contain **zero transmit code** for LocoNet or the rails, ensuring live trains, slots, and option switches cannot be disrupted during diagnostics.

---

## Key Features Implemented

* **Tabbed Web Interface (NiceGUI):**
  * **Persistent Status Bar:** Displays the locked `PASSIVE / READ-ONLY` badge, Layer 2 connection status, Track Power state, live DCS52 slot gauge (`X / 20`, turning red at 18+), and **Start / Stop / Setup** controls.
  * **Tab 1 — Live Stream:** Unified chronological log of Layer 2 (LocoNet) and Layer 3 (WiThrottle) events with live address/text filtering, idle/ACK noise suppression, pause/resume, and one-click **CSV** and **JSON** session export.
  * **Tab 2 — DCS52 Slots (20):** Real-time 20-row slot table tracking locomotive address, status (`Free`, `Common`, `Idle`, `In-Use`), MU/Consist role, speed-step mode (`14`, `28`, `128`), direction, speed, and functions (`F0–F4`).
  * **Tab 3 — WiThrottle & LNWI:** Live connection cards for status, protocol version, handshake latency, and heartbeat interval.
  * **Tab 4 — Switch & OpSw Log:** Dedicated history of turnout (`SWITCH`) and Option Switch (`OpSw`) commands.
* **Runtime Setup Menu (`sniffer_config.json`):**
  * Launches with zero hard-coded layout details.
  * Automatically scans available Windows COM ports.
  * Lets the user switch at runtime between **Direct DCS52 USB (COM Port)**, **JMRI `LocoNetOverTcp` (TCP Socket)**, and **Offline Simulator (Test Mode)**.

---

## Project Directory Contents

| File | Purpose |
| :--- | :--- |
| `app.py` | Main NiceGUI web server, tabbed UI, runtime Setup dialog, and CSV/JSON log exporter |
| `config.py` | Loads and saves runtime user settings to `sniffer_config.json` |
| `loconet_decoder.py` | Passive LocoNet binary frame parser, XOR checksum validator, DCS52 20-slot state tracker, and Switch/OpSw decoder |
| `transports.py` | Selectable Layer 2 readers (Direct USB COM, JMRI `LocoNetOverTcp`, Offline Simulator) and Layer 3 passive WiThrottle monitor |
| `requirements.txt` | Python package dependencies (`nicegui`, `pyserial`) |
| `Run_TotalTrainTool.bat` | One-click Windows launcher that sets up a local virtual environment, installs dependencies, and starts `app.py` |
| [`doc/DCC_Architecture_Summary_Figure.jpg`](doc/DCC_Architecture_Summary_Figure.jpg) | Visual diagram of the 3-layer DCC/LocoNet/WiThrottle architecture and diagnostic tap points |
| [`doc/TotalTrainTool End-User Testing & Data Collection Guide.pdf`](doc/TotalTrainTool%20End-User%20Testing%20%26%20Data%20Collection%20Guide.pdf) | End-user testing, setup, and log collection guide |

### Architecture Overview

![DCC Architecture Summary](doc/DCC_Architecture_Summary_Figure.jpg)

---

## Additional Software Required & Windows Installation Commands

### 1. Operating System & Browser
* **Windows 10 or Windows 11 (64-bit)**
* Any modern web browser (**Microsoft Edge**, **Google Chrome**, or **Firefox**)
* **Internet connection** is required **only once** during initial setup to install Python and its packages. After setup, the tool runs completely offline on `localhost`.

### 2. Install Python 3.10+ (Required)
TotalTrainTool requires **Python 3.10 or newer** (which includes `pip` and `venv`).

**Option A — Install via Windows Package Manager (`winget`) (Recommended):**
Open **PowerShell** or **Command Prompt** and run:

```powershell
winget install -e --id Python.Python.3.12
```

Close and reopen PowerShell after installation, then verify Python and `pip` are on your `PATH`:

```powershell
python --version
pip --version
```

**Option B — Manual Installer:**
Download the 64-bit Windows installer from `https://www.python.org/downloads/`. On the first installer screen, be sure to check **"Add python.exe to PATH"**.

### 3. Install Supporting Python Packages (`nicegui` & `pyserial`)
The required Python libraries listed in `requirements.txt` are:
* `nicegui>=2.0.0` (Local FastAPI/WebSocket web UI framework)
* `pyserial>=3.5` (Windows USB COM port serial reader and port scanner)

**Automatic Install (Easiest):**
Double-click **`Run_TotalTrainTool.bat`**. On first run, it automatically creates a local virtual environment at `%LOCALAPPDATA%\TotalTrainTool\venv` (keeping Google Drive fast by not syncing venv files) and installs `requirements.txt`.

**Manual Install via PowerShell:**
If you prefer to set up the environment manually, run the following commands in **PowerShell**:

```powershell
# 1. Clone the repository and navigate to the project folder
git clone https://github.com/<your-username>/TotalTrainTool.git
cd TotalTrainTool

# 2. Create a local virtual environment (stored in %LOCALAPPDATA% by default)
python -m venv "$env:LOCALAPPDATA\TotalTrainTool\venv"

# 3. Allow script execution for the current PowerShell session (if prompted)
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

# 4. Activate the virtual environment
& "$env:LOCALAPPDATA\TotalTrainTool\venv\Scripts\Activate.ps1"

# 5. Upgrade pip and install required packages
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 4. DCS52 USB Serial Driver Check (Built into Windows 10/11)
When you connect your Windows PC to the rear **USB** port of the **Digitrax DCS52**, Windows 10/11 automatically assigns a standard USB Serial COM port. To check which COM port was assigned, run in PowerShell:

```powershell
Get-PnpDevice -Class Ports -Status OK | Format-Table FriendlyName, Status
```

*(You can also check **Device Manager → Ports (COM & LPT)**.)*

### 5. Optional: JMRI & Java (Only if Using `LocoNetOverTcp` Mode)
If you want to run **JMRI** and **TotalTrainTool** at the same time on the same Windows PC, Windows will not allow both programs to open the DCS52 USB COM port simultaneously. Instead:
1. Ensure **Java 11+** and **JMRI** are installed on your PC.
2. In JMRI, open **LocoNet → Start LocoNetOverTcp Server** (default port `1234`).
3. In TotalTrainTool's **Setup** menu, select **JMRI LocoNetOverTcp (TCP Socket)** pointing to `127.0.0.1:1234`.

### 6. Optional: Windows Firewall Rule (For Future Roaming Tablet Access)
For local testing on the same PC (`http://localhost:8080`), no firewall changes are needed. Later, when you add a second USB Wi-Fi adapter to let tablets/phones on your home LAN view the dashboard, allow inbound TCP port `8080` on Private networks (run PowerShell **as Administrator**):

```powershell
New-NetFirewallRule -DisplayName "TotalTrainTool NiceGUI (Port 8080)" -Direction Inbound -Protocol TCP -LocalPort 8080 -Profile Private -Action Allow
```

---

## How to Run & Test

### Quick Launch
1. Double-click **`Run_TotalTrainTool.bat`** in the project root folder.
2. Open **`http://localhost:8080`** in your browser on that PC.

### Recommended 3-Stage Verification
1. **Stage 1 — Offline Simulator (No Hardware Required):**
   * Click **Start** in the top bar (defaults to Simulator Mode).
   * Verify live packets stream in **Live Stream**, 3 sample locos appear in **DCS52 Slots (20)**, turnouts log in **Switch & OpSw Log**, and **Export CSV / JSON** writes files to `./logs`.
2. **Stage 2 — Direct DCS52 USB:**
   * Close JMRI (so the COM port is free) and plug your PC into the DCS52 rear USB port.
   * Click **Setup**, choose **Direct DCS52 USB (COM Port)**, select your DCS52 COM port (`57600` baud, RTS/CTS enabled), and click **Save & Connect**.
   * Operate a throttle or throw a turnout to watch live LocoNet frames decode.
3. **Stage 3 — JMRI `LocoNetOverTcp` + LNWI Wi-Fi:**
   * Start JMRI's **LocoNetOverTcp Server** (port `1234`).
   * Connect your PC's Wi-Fi to the LNWI SSID (`Dtx1-LnServer_XXXX-7`). *(Uncheck "Connect automatically" on your home Wi-Fi while testing on a single adapter so Windows does not drop the LNWI network.)*
   * In **Setup**, select **JMRI LocoNetOverTcp** (`127.0.0.1:1234`), enable **Layer 3 Passive WiThrottle Monitor** (`192.168.7.1:12090`), and click **Save & Connect**.

---

## Operational Notes
* **LNWI 4-Device Limit:** Each LNWI supports up to 4 concurrent Wi-Fi devices. Connecting the Windows PC to the LNWI Wi-Fi uses 1 of those 4 slots, leaving 3 for mobile throttles.
* **LNWI Traffic Visibility:** Joining the LNWI Wi-Fi does not mirror raw TCP packets from other phones, but every throttle command those phones send is translated by the LNWI onto LocoNet—where TotalTrainTool captures it in full over Layer 2.
