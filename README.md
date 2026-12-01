# TotalTrainTool 2.x — Passive DCC Operating-Board Monitor & Diagnostic Suite

**TotalTrainTool** is a passive, read-only Windows diagnostic and monitoring application built with **Python + NiceGUI**. It is tailored for model railroad layouts using a **Digitrax DCS52 Zephyr Express**, a **Digitrax LNWI (LocoNet WiFi Interface)**, and an optional **JMRI** server.

The tool runs a local web server on your Windows PC and serves a live dashboard at `http://localhost:8080`. It listens on all network interfaces, so a phone or tablet on your home Wi-Fi can open `http://<pc-ip>:8080` (there is **no login** — only use it on a network you trust).

> **Release lineage:** release **1.x** was the original passive sniffer (four flat tabs). Release **2.x** (this version, `2.0.0`) adds the operating-board navigation, alerting, occupancy/transponding tracking, consist views, passive L2↔L3 correlation and JMRI roster integration. A copy of the tested 1.x source is kept in `archive/release_1.x_baseline/`. Please also tag the 1.x commit in git (`git tag v1.x <commit>`) before tagging 2.x.

---

## Project Scope & Safety Boundary

* **Strict Passive / Read-Only Mode:** the application contains **zero transmit code** for LocoNet or the rails. The WiThrottle monitor only *reads* what the server pushes to it, and the optional roster sync performs read-only HTTP `GET` requests against the JMRI web server. Nothing can change slots, turnouts, option switches or locomotive state.
* **Layer 2 — Control Bus (Digitrax LocoNet):** captures and decodes LocoNet frames via the DCS52 rear USB port or JMRI's `LocoNetOverTcp` server.
* **Layer 3 — Network & Throttle (WiThrottle / LNWI):** passively connects to the LNWI (`192.168.7.1:12090` by default) or a JMRI WiThrottle server.
* **Out of scope:** Layer 1 raw track-signal capture (external optocoupler hardware) and anything that would require transmitting (command round-trip probing, throttle emulation).

---

## What's New in 2.x

### Navigation (left rail, grouped by task)

| Group | Page | What it shows |
| :--- | :--- | :--- |
| **OPERATE** | **Overview** (home) | Slot gauge, track power, occupied blocks, link health, active locomotives, and a **Recent Alerts** strip (1–4 lines, newest first; click a line to open it in the Alerts page) |
| | **Locos** | 20-slot table with roster names, thumbnails and function labels, plus a **Consists** tree view |
| | **Layout** | **Occupancy** tiles, **Transponding** zones, **Turnouts** state and history |
| | **Alerts** | Full filterable alert history, acknowledge, details, optional browser beep |
| **DIAGNOSE** | **Network** | LNWI/WiThrottle telemetry, capacity, and L2↔L3 correlation statistics |
| | **Stream** | The 1.x raw decoded message log (now with a roster **Name** column) |
| **FLEET** | **Roster** | Loaded JMRI roster, unrostered addresses, speed-step (CV29) mismatches |

* **Header:** passive badge, L2/L3 status, track power, slot gauge, roster count, alert bell (unacknowledged count), sound toggle, focus-filter chip, Start / Stop / Setup.
* **Critical banner:** appears under the header only while a critical condition is active (e.g. slot exhaustion, SLOTMAX, LNWI rejection); **Acknowledge** dismisses it.
* **Shared focus:** clicking a loco, turnout, sensor/zone or alert narrows the Stream and Turnout history to that item. Clear it with the **✕** in the header.
* **Technician / Operator switch** (bottom of the rail) hides the DIAGNOSE and FLEET groups for people who only want the layout views.

### Alerts (all passive)

| Alert | Trigger |
| :--- | :--- |
| Slot starvation | Warning at `slot_warn_threshold` (default 16), critical at `slot_crit_threshold` (18), critical at 20/20; separate **SLOTMAX** alert on a refused locomotive request; "recovered" notice when usage returns to normal |
| Steal | A `NULL move` (`0xBA` with source = destination) on a slot already tracked as **In-Use**; escalates to **critical** if the loco is in a consist |
| Steal contention | N steals of the same loco within a time window (default 3 in 60 s) |
| Dispatch | Dispatch PUT / GET (informational) |
| Speed-step edit | A slot's speed-step mode changes (14 / 28 / 128) while the loco is in use |
| Consist | Link / unlink events; **conflict** when a slot is re-linked to a different master |
| Uncommanded occupancy | A block goes occupied with no locomotive commanded to move recently and no transponding loco identified |
| Unidentified occupancy | Block occupied, no transponding loco (only once transponding has been seen) |
| Transponding loss | A moving loco leaves a zone and is not seen in any zone within the timeout, or a zone clears without the loco reporting an exit |
| L2↔L3 sync | A power/turnout change seen on one layer has no counterpart on the other within the timeout (see below) |
| LNWI capacity | You enter the number of *other* devices on the LNWI; the app warns when this PC plus those devices reach the 4-device limit. A server that closes the connection immediately is reported as a **possible** client-limit rejection |
| Roster | Address not in the roster (address 3 is called out as the decoder factory default); slot speed-step mode disagrees with roster `CV29` |

Repeated alerts are merged into one line with a count (`x6`). History is capped (`max_alerts`).

### Passive L2↔L3 correlation (Section 2.1)

A passive monitor only sees what the WiThrottle server sends **to this PC's own connection** — it cannot see other throttles' commands. The Network page therefore compares **state the server broadcasts** (track power, turnouts) with the same state appearing on LocoNet, records which layer led and the latency, and counts matches/misses. A miss only raises an alert after that kind of update has been seen working at least once, so servers that never broadcast turnouts don't generate false alarms. True command round-trip timing, "where the drop happened", and Net-number shifts across multiple LNWIs are **not observable passively** and are intentionally not attempted.

### JMRI roster (Section 6)

Set **Setup → Roster → Roster path** to any of: the JMRI folder, a `roster.xml`, a JMRI **`.roster` / `.zip` export archive**, a copied roster folder, or an exported `.csv` / `.json`. Archives are extracted (XML and image files only, with a zip-slip guard) into a temporary cache folder. **Auto-detect** looks in `%USERPROFILE%\JMRI` and `%USERPROFILE%\.jmri`. The optional **Sync from JMRI web server** button reads `http://127.0.0.1:12080/json/roster` (read-only). Roster data supplies names, function labels (`F0–F28`), thumbnails, `CV29` speed-step capability, `CV61` transponding flag and `CV15/16` lock state.

### Logs and exports

Nothing is written to disk unless you ask for it. Files go to the **Log Export Folder** (`log_dir` in Setup → Logging); the folder is created on first use.

| File | How it is made | Contents |
| :--- | :--- | :--- |
| `dcc_session_<date>_<time>.csv` / `.json` | **Stream → Export CSV / JSON** (or automatically before the in-memory log resets, if *Auto-save CSV before auto-reset* is on) | The events currently held in the Stream log |
| `dcc_alerts_<date>_<time>.csv` | **Alerts → Export alerts** | Every alert in history, oldest first: first/last seen (full date and time), severity, category, message, count, acknowledged |
| `dcc_stream_<YYYYMMDD>.csv` | **Continuous log** switch (Stream page or Setup → Logging) | Every event that passes the *Logging Verbosity* filter, appended as it arrives, one file per day |
| `dcc_alertlog_<YYYYMMDD>.csv` | Same switch | Every alert and every repeat of an alert (`new` = 1 for the first occurrence) |

Continuous files rotate to `_p2`, `_p3`, ... when they reach a quarter of the disk cap (at least 1 MB), and the folder is trimmed oldest-first to **Max Log Disk Cap (MB)**; the file being written is never deleted. If the folder cannot be written, continuous logging switches itself off and raises a warning alert. It is off by default. Avoid pointing it at a cloud-synced folder (e.g. Google Drive), because the sync client will keep re-uploading the growing file.

### iPhone / iPad over your home Wi-Fi (PWA-style, plain HTTP)

Open `http://<pc-ip>:8080` in **Safari**, tap **Share → Add to Home Screen**. The app then launches full-screen from its own icon (no Safari bars), with dark status bar, safe-area padding around the notch / home indicator, and a tablet/phone layout.

* **Layout switch** (header button with the devices icon): **Auto** (default; compact layout below 900 px wide, so a phone or a portrait iPad is compact and desktop browsers are unchanged), **Always compact**, **Always full**. The choice is remembered per browser/device.
* **Compact layout:** bottom navigation bar (Overview / Locos / Layout / Alerts / More), cards stack full width, secondary badges and table columns are hidden, header buttons become icons.
* **Sound:** iOS only allows audio after a tap. The first touch on the page unlocks it; the speaker button in the header also plays a test beep when you turn sound on.
* **Limits over plain HTTP** (iOS requires HTTPS for these): no service worker, **no push notifications, no offline mode, and no screen wake-lock** — the screen will still auto-lock and background tabs freeze, so alerts only sound while the app is open. Set *Settings → Display & Brightness → Auto-Lock → Never* (or use Guided Access) on a wall-mounted iPad.
* Give the PC a **DHCP reservation** in your router so `<pc-ip>` never changes, otherwise the home-screen icon will stop working when the address changes.
* Not yet verified on a real iPhone/iPad; please report layout problems.

---

## Verification Status (please read)

| Area | Status |
| :--- | :--- |
| Decoder state tracking, alert engine, correlation logic, roster parsing | **Unit-tested** with synthetic data (`tests/`, 47 tests, 1 skipped when FastAPI is absent) |
| Simulator scenario → every alert type | **Replayed and verified** in virtual time |
| NiceGUI pages | Built and exercised against a mock UI; **needs a first real run in a browser** to confirm layout/styling. The iOS/compact layout (`pwa.py`, bottom nav) is likewise untested on a real iPhone/iPad |
| **JMRI roster parsing** | Written from the documented JMRI layout; unit-tested on **synthetic** files, including the ZIP `.roster` export layout. Not yet run against your real 50 MB export — run `python roster_loader.py "user test data\JRMI Complete Roster as of July 26.roster"` and check the summary |
| **WiThrottle message formats** (`PPA`, `PTA`, `PTL`) | Based on published protocol notes; **unverified** against a real LNWI/JMRI capture |
| `0xED` (DCC immediate) packet byte count | Changed from 1.x to use REPS bits 4–6 per the LocoNet spec; verify against real `0xED` traffic |
| Consist chain direction (`0xB9` slave → master) | Assumed from the LocoNet spec; verify with a real consist |
| Transponding zone number vs. sensor number | Assumed equal (`link_zone_to_sensor`); switch off in Setup if your detectors number them differently |

### 2.0.8 changes

* **Layer 2 defaults to Disabled.** Nothing is captured until you choose Simulator, Direct USB or JMRI TCP in Setup. When the Simulator is active the header badge turns orange ("SIMULATOR (not live)") and an amber banner says the traffic is scripted. Existing `sniffer_config.json` files keep whatever mode they saved.
* **PC network panel (Setup -> Connection -> Layer 3):** shows Ethernet / Wi-Fi adapters with IPv4 address, gateway, link status and current SSID; **Scan** lists nearby Wi-Fi networks (LNWI SSIDs are called out); **Join selected network** (with password when needed); **Stop auto-connecting to current network** stops Windows jumping back to the home LAN when the LNWI drops. These change only this PC's Wi-Fi settings.
* **Wi-Fi scan needs Windows Location access.** On Windows 11 24H2 and newer, Windows refuses to list nearby Wi-Fi networks (this app's Scan, and `netsh wlan show networks`) unless **Settings -> Privacy & security -> Location** has *Location services* **and** *Let desktop apps access your location* turned on. If a scan finds nothing, the app shows a "No Wi-Fi networks found" pop-up that explains the cause and, for this case, offers an **Open Location settings** button. The scan result is also written to `totaltraintool.log`.
* **Tray app (Setup -> System):** run as a tray icon that supervises the web server. RED = Layer 2 not connected / server stopped, YELLOW = Layer 2 OK but Layer 3 or roster missing, GREEN = Layer 2 + Layer 3 + roster. Double-click opens the web interface; right-click: Start/Stop web server, Open configuration folder, Quit. Needs `pystray` and `Pillow` (in `requirements.txt`). Command-line flags: `--server` (headless web server), `--boot` (no browser pop-up), `--no-tray` (ignore the tray setting).
* **Start with Windows** (off by default) adds a per-user startup entry.

* **Stored-CSV limit** (Setup -> Logging, default 100 MB, 0 = no limit): every 5 minutes the app totals the `dcc_stream_*`, `dcc_alertlog_*` and `dcc_alerts_*` CSVs in the log folder. Over the limit, it raises a warning alert and a prompt offers to delete the oldest files needed to get back under it. Nothing is deleted without approval, and while a limit is set the old silent auto-trim is off.
* **Housekeeping page** (SYSTEM group, Technician view): lists log and CSV files with type, size and date, shows usage against the limit, and lets you tick files to delete (with a confirmation). Files in use are protected, and only managed log file names can ever be deleted. Deletions are written to `totaltraintool.log`.
* **LNWI connection indicator** (green / orange / red) at the top of the Layer 3 setup area, plus program-log entries for Wi-Fi scans, join attempts (never the password), auto-connect changes and LNWI/WiThrottle status changes.

* **Submit Logs provider:** logs go to the developer through **Forminit** first (protected mode, up to 20 MB zip) and fall back to staticforms (4.3 MB limit) if Forminit fails. Keys are never in source: they come from the `TTT_FORMINIT_KEY` / `TTT_FORMINIT_FORM` / `TTT_STATICFORMS_KEY` environment variables or a git-ignored `_secrets.py` (see `_secrets.example.py`). The release workflow writes `_secrets.py` from the repository secrets `SECRET_FORMINIT_API`, `SECRET_FORMINIT_TTT_FORM` and `STATICFORMS_API_KEY`. Every attempt and its result is written to `totaltraintool.log`.

### Behavior changes from 1.x
* Connection errors (`USB Error: …`, `TCP Error: …`) now **stay visible** instead of being replaced by "Disconnected".
* **Pause** is now **Freeze display** on the Stream page: capture and exports keep running (1.x discarded events while paused).
* The old per-packet "slots ≥ 18" alert is replaced by the threshold alerts above.
* The simulator is now a scripted ~90-second scenario that exercises every alert; with it you can demo the whole app without hardware.
* The Stream filters (address text, hide idle) are now remembered in `sniffer_config.json`.

---

## Connection Topologies & Available Data (USB vs. Wi-Fi)

You do **not** need to connect your Windows PC via both DCS52 USB and LNWI Wi-Fi at the same time. **TotalTrainTool** adapts to whichever connection mode(s) you enable in the runtime **Setup** dialog:

### Is LNWI Wi-Fi Needed When Connected via DCS52 USB?
* **No.** When your Windows PC is connected to the DCS52's rear USB port (or to JMRI's `LocoNetOverTcp` server), the app already receives the complete **Layer 2 (LocoNet)** stream. Because the LNWI translates every mobile throttle command onto LocoNet, all mobile throttle speed, direction, function, and turnout actions are captured in full over Layer 2 without joining the LNWI Wi-Fi.
* *(If JMRI is running on the same PC and occupying the DCS52 USB COM port, close JMRI for Direct USB mode or use JMRI `LocoNetOverTcp` mode to share the stream without a COM port conflict.)*

### What Extra Data Is Available With Both USB and Wi-Fi Connected?
Enabling the **Layer 3 Passive WiThrottle Monitor** alongside **Layer 2** adds:
* **Socket & session metrics:** reachability, TCP connect latency, server software/protocol version, heartbeat interval.
* **WiThrottle-level power state** and server protocol messages.
* **Cross-layer diagnostics:** the L2↔L3 correlation above and LNWI capacity/rejection hints.

### Connection Topology Comparison

| Setup Scenario | DCS52 USB Needed? | LNWI Wi-Fi Needed? | Data & Telemetry Captured |
| :--- | :--- | :--- | :--- |
| **1. Direct DCS52 USB Only** *(Recommended starting mode)* | Yes (PC to DCS52 rear USB, JMRI closed) | No | Full Layer 2 traffic: slots, `SLOTMAX`/steal/dispatch, consists, turnouts, occupancy, transponding, and all mobile-throttle commands translated onto LocoNet |
| **2. JMRI `LocoNetOverTcp` Only** | No (JMRI holds the USB port) | No | Full Layer 2 relayed over TCP port `1234`, plus optional Layer 3 if WiThrottle points at JMRI |
| **3. Direct USB + LNWI Wi-Fi** | Yes | Yes (PC joined to `Dtx1-LnServer_XXXX-7`) | Layer 2 **plus** Layer 3 telemetry and correlation |
| **4. Offline Simulator** | No | No | Scripted synthetic traffic for demos and UI checks |

### Operational Notes for LNWI Wi-Fi
* **LNWI 4-Device Limit:** an LNWI supports up to **4 concurrent Wi-Fi devices**. Connecting your PC uses **1 of the 4**, leaving 3 for throttles. The app cannot observe how many others are connected — enter that number in Setup.
* **Traffic visibility:** joining the LNWI Wi-Fi creates a point-to-point link to `192.168.7.1:12090`; it does not mirror other phones' traffic and does not route Internet traffic. With a single Wi-Fi adapter, uncheck *Connect automatically* on your home Wi-Fi profile during testing so Windows does not drop the LNWI SSID.

---

## Project Directory Contents

| Path | Purpose |
| :--- | :--- |
| `app.py` | NiceGUI app shell: application state/capture logic, header, alert banner, navigation rail, timers, sound, log export |
| `ui_pages/` | One module per page (`overview`, `locos`, `layout_view`, `alerts_page`, `network`, `stream`, `roster_page`), plus `setup_dialog.py` and shared `common.py` |
| `diagnostics.py` | Alert log, alert rules (slots, steal, consist, occupancy, transponding, roster) and L2↔L3 correlation engine |
| `loconet_decoder.py` | LocoNet frame parser, 20-slot tracker, plus sensor / transponding / turnout / consist state and a signal queue |
| `l3_parser.py` | Passive WiThrottle message interpreter (`PPA`, `PTA`, `PTL`) — **unverified** |
| `roster_loader.py` | Read-only JMRI roster loader (folder / XML / `.roster` ZIP export / CSV / JSON / web JSON); `python roster_loader.py <path>` prints a quick summary |
| `replay_capture.py` | Offline tool: replays a saved session CSV through the 2.x decoder and alert engine and prints a report |
| `transports.py` | Layer 2 readers (USB COM, `LocoNetOverTcp`, scripted Simulator) and the passive WiThrottle monitor |
| `config.py` | Loads/saves `sniffer_config.json` |
| `stream_logger.py` | Continuous daily CSV logging of events and alerts, alert export, and log-folder disk cap |
| `pwa.py` | Home-screen manifest, generated icons, iOS meta tags, safe-area CSS, compact-layout switch, iOS audio unlock |
| `version.py` | Release number (`2.0.0`) |
| `tests/test_core.py`, `tests/test_pwa.py` | Unit tests (no NiceGUI needed) |
| `archive/release_1.x_baseline/` | Copy of the tested 1.x source |
| `simulated_traffic/` | LocoNet test data, generator and JMRI replay instructions |
| `doc/` | Roadmap, layout guide, testing guide and architecture figure |
| `requirements.txt` | `nicegui`, `pyserial` |
| `Run_TotalTrainTool.bat` | One-click Windows launcher (creates a venv, installs dependencies, starts `app.py`) |

### Running the tests

```powershell
python -m unittest discover -s tests -v
python replay_capture.py "path\to\dcc_session_XXXX.csv" --roster "path\to\roster"
```

---

## Additional Software Required & Windows Installation Commands

### 1. Operating System & Browser
* **Windows 10 or Windows 11 (64-bit)**
* Any modern web browser (**Microsoft Edge**, **Google Chrome**, or **Firefox**)
* An internet connection is required **only once** to install Python and its packages (not needed for the standalone `TotalTrainTool.exe` release). After setup the tool runs offline.

### 2. Install Python 3.10+ (When Running From Source)
```powershell
winget install -e --id Python.Python.3.12
```
or download the 64-bit installer from [python.org/downloads](https://www.python.org/downloads/) with **"Add python.exe to PATH"** checked.

### 3. Install Python Supporting Libraries
* `nicegui>=2.0.0` (local FastAPI/WebSocket web UI framework)
* `pyserial>=3.5` (Windows USB COM port reader and port scanner)

**Automatic:** double-click **`Run_TotalTrainTool.bat`** (creates `%LOCALAPPDATA%\TotalTrainTool\venv` and installs `requirements.txt`).

**Manual (PowerShell):**

```powershell
python -m venv "$env:LOCALAPPDATA\TotalTrainTool\venv"
& "$env:LOCALAPPDATA\TotalTrainTool\venv\Scripts\Activate.ps1"
python -m pip install --upgrade pip
pip install -r requirements.txt
python app.py
```

### 4. DCS52 USB Serial Driver Check
```powershell
Get-PnpDevice -Class Ports -Status OK | Format-Table FriendlyName, Status
```
(or **Device Manager → Ports (COM & LPT)**).

### 5. Optional: JMRI & Java (Only for `LocoNetOverTcp` Mode)
1. Open **JMRI** (Java 11 or 17).
2. **LocoNet → Start LocoNetOverTcp Server** (default TCP port `1234`).
3. In TotalTrainTool **Setup**, choose **JMRI LocoNetOverTcp (TCP Socket)** at `127.0.0.1:1234`.
4. For roster sync, enable JMRI's web server (default port `12080`).
