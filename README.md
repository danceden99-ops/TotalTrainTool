# TotalTrainTool — Passive DCC Operating-Board Monitor & Diagnostic Suite

**TotalTrainTool** is a passive, read-only Windows diagnostic and monitoring application built with **Python + NiceGUI**. It is tailored for model railroad layouts using a **Digitrax DCS52 Zephyr Express**, a **Digitrax LNWI (LocoNet WiFi Interface)**, and an optional **JMRI** server.

The tool runs a local web server on your Windows PC and serves a live dashboard at `http://localhost:8080`. It listens on all network interfaces, so a phone or tablet on your home Wi-Fi can open `http://<pc-ip>:8080` (there is **no login**, so only use it on a network you trust).

---

## Project Scope & Safety Boundary

* **Strict Passive / Read-Only Mode:** the application contains **zero transmit code** for LocoNet or the rails. The WiThrottle monitor only *reads* what the server pushes to it, and the optional roster sync performs read-only HTTP `GET` requests against the JMRI web server. Nothing can change slots, turnouts, option switches or locomotive state.
* **The only things that change anything** are PC-side actions you click: joining Wi-Fi, auto-connect toggles, deleting log files, and the Windows startup entry.
* **Layer 2 — Control Bus (Digitrax LocoNet):** captures and decodes LocoNet frames via the DCS52 rear USB port or JMRI's `LocoNetOverTcp` server.
* **Layer 3 — Network & Throttle (WiThrottle / LNWI):** passively connects to the LNWI (`192.168.7.1:12090` by default) or a JMRI WiThrottle server.
* **Out of scope:** raw track-signal capture (external optocoupler hardware) and anything that would require transmitting (command round-trip probing, throttle emulation).

---

## Installation, Program Folder & Updates

### 1. Manual install from GitHub (`TotalTrainTool.zip`)
1. Open the GitHub **Releases** page: [github.com/danceden99-ops/TotalTrainTool/releases](https://github.com/danceden99-ops/TotalTrainTool/releases).
2. Download **`TotalTrainTool.zip`** from the latest release.
3. Extract **all** contents of `TotalTrainTool.zip` into a folder on your PC (for example `C:\TotalTrainTool\`). Avoid placing it inside a cloud-synced folder (such as Google Drive or OneDrive) so continuous log writes do not trigger constant cloud re-uploads.
4. Double-click **`TotalTrainTool.exe`** to start the app.

> **Manual upgrade:** Extract the new `TotalTrainTool.zip` into your existing program folder and allow it to replace `TotalTrainTool.exe` and `_internal\`. Your `sniffer_config.json` and `logs\` folder are not overwritten by the zip and are kept intact.

### 2. In-program update (available starting in `v3.1.8`)
1. Ensure the PC has an active internet connection (if you are connected only to the LNWI Wi-Fi, switch back to your regular network first).
2. In the left navigation rail under **SYSTEM**, click **Check for Updates** (your current version is shown in the badge next to **TotalTrainTool** in the top bar).
3. Select the release you want to install and start the update.
4. TotalTrainTool downloads `TotalTrainTool.zip` into the program folder, replaces `TotalTrainTool.exe` and `_internal\` in place while preserving your existing `sniffer_config.json` and `logs\`, and automatically restarts the updated version.
*(Note: in-program updates apply when running the packaged `TotalTrainTool.exe` release; if you run from Python source, use `git pull` instead.)*

### 3. Running program directory structure
When you extract `TotalTrainTool.zip` and run `TotalTrainTool.exe`, your program folder contains:

| File / Folder | Purpose |
| :--- | :--- |
| `TotalTrainTool.exe` | Main application executable. |
| `_internal\` | **PyInstaller runtime directory.** Holds the embedded Python interpreter, NiceGUI web framework, supporting libraries, and runtime assets required by `TotalTrainTool.exe`. **Keep `_internal\` in the same folder as `TotalTrainTool.exe`**—do not delete or move it. Packaging as a folder (`--onedir`) with `_internal\` instead of a single self-extracting `.exe` avoids the packer stub that commonly triggers Windows Defender false positives and lets the app start faster. |
| `sniffer_config.json` | Your saved configuration (Layer 2/3 settings, logging options, roster path, AI keys/models). Created next to `TotalTrainTool.exe` (or next to `app.py` when running from source) when you finish the Setup Wizard or save Setup. |
| `logs\` | Default log and capture folder (`log_dir` in **Setup → Logging**, created on first use). Contains: <br>• `totaltraintool.log` (and rotated backups `.1`, `.2`) — runtime program log <br>• `updater.log` — written during an in-program update <br>• `.csv` / `.json` captures & exports (`dcc_stream_YYYYMMDD.csv`, `dcc_alertlog_YYYYMMDD.csv`, `dcc_session_*.csv/.json`, `dcc_alerts_*.csv`) <br>• `ai_prompts\`, `ai_reports\`, `ai_transcripts\` — locally saved AI prompts, Word reports, and chat transcripts |

---

## Features & Capabilities

### JMRI-aware setup and waiting for connections

* **The setup wizard looks for JMRI on this PC** (read-only). It finds the program folder (recognised by `LaunchJMRI.exe`, `DecoderPro.exe`/`PanelPro.exe` or `jmri.jar`; looked for in `JMRI_HOME`, `Program Files\JMRI` or `Program Files (x86)\JMRI`, including a versioned folder such as `JMRI\JMRI 5.x`, or `%LOCALAPPDATA%\Programs\JMRI`) and the JMRI profile your own JMRI used last. Profiles are looked for under `%USERPROFILE%\JMRI` (or wherever `JMRI_PREFSDIR` / `JMRI_USERHOME` point, and in any folder JMRI's `profiles.xml` names); the profile named in JMRI's own per-application settings files (`DecoderProConfig3.properties`, `PanelProConfig2.properties`, ...) wins, and if those do not name one the most recently written profile is used. It reads only: the LocoNetOverTcp, WiThrottle and web server ports, which of those servers JMRI starts by itself, the kind of LocoNet connection JMRI uses (its built-in simulator, hardware, or other), and how many locomotives its roster holds. It never writes to JMRI's files. The wizard then probes the ports JMRI is set to use (all the scan's probes run at the same time, and a COM port that takes more than 2.5 seconds to open is reported as not responding instead of holding up the scan), and JMRI's default ports (1234, 12090 and 12080) if those differ, to see which servers are actually running, and shows advice under the Layer 2, Layer 3 and Roster steps (for example "JMRI is set to start its WiThrottle server but it is not answering yet", or "JMRI's own connection is its simulator, so this traffic is simulated").
* **The JMRI FILES report (program log).** So the JMRI detection can be checked against a real install, each time the wizard opens it writes a read-only picture of JMRI's files to `totaltraintool.log`: the program folder's contents, the names of the files and folders JMRI keeps in its settings folder and in the profile it chose, which settings file named the last-used profile and how it matched, the XML element and attribute names in `profiles.xml`, `profile.xml` and `WiThrottlePreferences.xml`, property key names, and where each server port was read from. Values are written only if they are a number, yes/no, a JMRI class name or a JMRI folder keyword such as `preference:`; everything else is shown as its length. Profile and node folders are masked (`<profile#1>`, `jmri-<node>`), your own files in the settings folder show only as `<file.xml>`, and your user folders and Windows user and PC names are replaced. Nothing is written to JMRI. It is capped at about 170 lines, and the program log rotates at 1 MB. To check JMRI detection on a PC with JMRI but no layout, run the wizard, finish or quit it, then send `totaltraintool.log` (or use Submit Logs).
* **The preferred setup check.** The preferred setup is for JMRI to hold the Digitrax USB port and serve Layer 2 (LocoNetOverTcp, default port 1234), Layer 3 (WiThrottle, 12090) and the roster (web server, 12080) while TotalTrainTool only listens. After the first scan the wizard shows a banner with how many of those three services answered, and if any is missing it opens a prompt that lists what is working and what is not, and for each missing service whether JMRI is not set to start it, is set to start it but is not answering, or was not found, with the JMRI menu path and Start Up action that turn it on. The prompt offers **Quit setup so I can set up JMRI** (nothing is saved, so the wizard opens again next start or from Setup > Run Setup Wizard), **Re-scan** (the prompt closes by itself once everything answers), and **Continue with direct DCS52 USB / LNWI**, which selects Direct DCS52 USB for Layer 2 (if a Digitrax USB port is free) and the Digitrax LNWI for Layer 3, for only the layers JMRI is not serving. A Digitrax USB port that JMRI already holds is never selected. The roster has no direct alternative; a roster file on this PC is used if one was found. The choice survives later re-scans.
* **A warning for an unusable JMRI setup.** If JMRI is found, is set to use the DCS52 over USB, and none of its LocoNetOverTcp or WiThrottle servers are turned on (set to start or running), the Layer 2 and Layer 3 steps show a warning: JMRI should not run alongside TotalTrainTool like that, because JMRI holds the USB port and there are no servers to read from. The preferred setup is to let JMRI start first, attached to the DCS52 over USB, with its Layer 2 and Layer 3 servers turned on.
* **Start JMRI first if it should own the USB port.** Only one program can open the Digitrax COM port. If you want JMRI to use it, start JMRI before TotalTrainTool and choose **JMRI LocoNetOverTcp** (and, for Layer 3, the JMRI WiThrottle option) so TotalTrainTool reads from JMRI's servers. TotalTrainTool never launches JMRI and only listens.
* **Layer 3 checks that the server is really a WiThrottle server.** It listens for the WiThrottle greeting that JMRI and the LNWI send on connect (nothing is sent), so another program on port 12090 is not mistaken for one. An LNWI that closes the connection at once is reported as possibly at its 4-device limit.
* **Keeps trying.** If JMRI (or the port) is not ready, the Layer 2 USB, Layer 2 LocoNetOverTcp and Layer 3 WiThrottle connections try again every 5 seconds and show "Waiting for ...". After 5 minutes they raise a warning alert and a pop-up, then carry on every 30 seconds until the source appears or you press **Stop**. An LNWI that is full is not retried.
* **Start-up delay (Setup → System, and the wizard's Windows Tray & Startup step).** When TotalTrainTool starts from Windows sign-in it can wait a number of seconds (0 to 600, default **0**) before it starts listening, so that JMRI or other programs that start with Windows can start first. It applies only to starts from Windows sign-in. A start from Windows sign-in now also starts listening by itself when a real Layer 2 or Layer 3 source is set up (the Simulator and "Disabled" are never started automatically); starting the program by hand still waits for you to press Start.
* **Empty rosters are called out.** A JMRI roster (local file or web server) with no locomotives is flagged in amber instead of being offered as a roster to load.

### Finding out what went wrong (all listen-only)

These write ordinary alerts, so they appear on the Alerts page and, with **Continuous log to file** on, in `dcc_alertlog_*.csv`. None of them sends anything to the layout.

* **Mark problem** (header button): when something goes wrong on the layout, press it and choose *Stalled*, *Reversed*, *Lost roster* or *Other*, with an optional note. The time is stamped into the message log (layer `MARK`, whatever the log level) and the alert log, with the locomotives last commanded to move.
* **Stuck command:** the same STOP, E-STOP or take-this-slot request arriving about every second (10 or more times). Repeated while it continues (every 5 minutes) and summarised when it has been quiet for a minute.
* **Refused request:** the command station refused to move or take a slot, or to add one to a consist, naming the locomotive. The same refusal is reported at most once a minute.
* **Driven together:** locomotives that receive the same speed commands together (consists made in a throttle or app, which the command station does not know about). Records the members, direction changes, mixed directions, any unit that stops following, and, when the group ends, its top speed step. It is worked out from commands, so two locomotives driven identically by chance would also be listed, and it cannot see whether a locomotive is physically moving.
* **Connection outages:** when a live connection is lost and restored, with the length of the outage and what was seen at the time (whether a Java program such as JMRI was still running, whether JMRI's web port answered, whether this PC had just slept).
* **One copy only:** starting TotalTrainTool while it is already running opens the running copy's page instead of starting a second one.

### Analysis and AI Assist (DIAGNOSE group)

The DIAGNOSE group has four pages: **WiThrottle**, **Messages** (the raw decoded log, formerly *Stream*), **Analysis** and **AI Assist**. The split is deliberate: **Analysis is local only** and never uses an AI or sends anything anywhere; **AI Assist** is the only place data can leave the PC, and only through something you do (paste it into Gemini yourself, or press Send in the API chat).

#### Analysis (local only)

1. **Data source.** *Saved logs* is the default: pick one or more stream and alert log files from your log folder (the newest of each is pre-selected). Switch to *Live buffer* for what is in memory now (only the newest events are kept), or press **Save live buffer to logs, then analyze** to write the buffer to files and analyze those. **Download selected** saves a log file to the device you are using (for example an iPad's Files app).

2. **Session digest and local analysis.** Packet count and time range, event types, alert totals by severity and category, the most important alerts, track-power events, the busiest locomotives with their JMRI roster names, turnout command and throw counts, decode-error count, and addresses seen that are not in your roster (address 3, the decoder factory default, is called out). **Show local analysis** displays a shortened analysis on screen (summary of findings, alerts, activity tables, the events around the most important alerts, power and error events). **Build report (.docx)** makes the full version as a formatted Word document (see below). Both are local, with no AI.
3. **Log viewer.** Searchable, paged tables of the loaded events (with a roster Name column) and alerts.

#### AI Assist (copy and paste, and API chat)

**Using AI Assist costs nothing.** Both providers offer a free tier that needs only a free registration: sign in with a Google account at aistudio.google.com/apikey to create a Google Gemini key, and register at console.groq.com/keys to create a Groq key. You need only one of them (a second is useful as a backup), and no payment details are required for the free tiers. Copy and paste into gemini.google.com needs no key at all. Free tiers have usage limits (per minute and per day) that the providers set and may change, so a busy or over-limit answer is normal; the chat then tries your backup model. Free-tier terms also differ by provider and may allow the provider to review or use what you send, so check each provider's current terms before sending anything you consider private. TotalTrainTool never sends anything until you press Send, and **Disable AI functions** in Setup turns all of this off.

AI Assist has its own data picker (the same controls as Analysis). It starts from whatever you last analyzed on the Analysis page and shows what is loaded; to use different data, choose it there and press **Analyze** on AI Assist, which leaves the Analysis page unchanged. **Use the Analysis page data** switches back. Then:

1. **Copy and paste to Gemini (nothing is sent by the app).** Use a quick-prompt button (summarize, why did a loco stop, which turnouts are chattering, when did we hit capacity, explain the alerts) or type your own. Mention a locomotive address, slot or turnout number and the prompt focuses on the events involving it; otherwise it includes alert, error and power events. In both cases it also includes the events around each alert (30 s before to 10 s after), with repeated identical events merged. The prompt tells Gemini to treat the data as real, to separate what the data shows from what it infers and from general advice, and to end with a list of its assumptions.
2. **Prompt preview and handoff.** The preview shows exactly what you would paste. IP addresses, Wi-Fi names, file paths and keys are always removed; roster names and function labels are included unless you turn **Include JMRI roster names** off. **Copy prompt**, **Open gemini.google.com** and **Download prompt (.md)** work from the PC and from a tablet or phone. Copy and download run inside your tap so iPadOS Safari allows them; if copying is blocked, press and hold the preview text and choose Copy.
3. **Google account and API key help.** An expandable panel explains how to get a free Google AI Studio key, the usual reasons a key fails (work or school accounts blocked by an administrator, regions without the free tier, restricted or deleted keys, typos or extra spaces, quota used up, a PC joined only to the LNWI Wi-Fi), and notes that signing in at gemini.google.com is optional here. TotalTrainTool never sees your Google sign-in.
4. **API chat** (below the copy-and-paste card): ask a question in the app through Google Gemini or Groq; see *In-app AI chat*.
5. **Messages shortcut.** **Send to AI Assist** on the Messages page opens AI Assist and carries your address filter into the question.

Notes: free Gemini accounts may use pasted content to improve Google's products, so check your account's data settings first. Event times in the logs are time-of-day only; alert logs carry full dates. Settings in `sniffer_config.json`: `ai_include_roster`, `ai_max_rows` (event rows in a prompt, default 150), `gemini_api_key` and `gemini_model`.

**Disable AI functions (Setup → AI Assistant, also the first thing in the wizard's AI step).** For anyone who wants no AI at all: switch it on and the wizard skips the rest of the AI step. The **AI Assist** menu item stays in the list but is greyed out; pressing it shows a message explaining that AI is turned off, with a button to run the Setup Wizard again. While disabled the program never contacts Google or Groq (no model checks at start-up, no key tests, no chat), and saved keys and models are kept but unused. Turn the switch off again in Setup to re-enable AI Assist. The Analysis page is local and is not affected. Setting: `ai_enabled` in `sniffer_config.json`.

**AI keys and models (Setup → AI Assistant, also a wizard step).** Optional, and only needed for the in-app chat. Two free providers are supported, each with its own key: **Google Gemini** (key from aistudio.google.com/apikey) and **Groq** (key from console.groq.com/keys). Paste keys on the PC itself (the fields are not available from tablets or phones). The app fixes common paste mistakes (spaces or line breaks, quotation marks, a `NAME=` prefix, hidden characters), tells you what it changed, and flags a key with a space inside or one pasted twice. Only **Test key** decides whether a key works: it asks the provider which models the key can use, reports in plain words whether the key is accepted, rejected, restricted, rate-limited or could not reach the provider, and loads the model list (never built into the program). Then choose a **primary model** and, optionally, a **backup model**; each can be on either provider. At start-up the app warns if a saved model is no longer offered. Keys are stored only in `sniffer_config.json`, shown only masked, and redacted from Submit Logs. Testing sends only your key to that provider.

**In-app AI chat (on the AI Assist page).** Works from a browser on the PC itself only; tablets and phones keep copy, download and Open Gemini (Send is disabled there with a note). It uses the keys and models saved in Setup → AI Assistant.
* **Choosing who answers.** The API chat has **Provider** and **Model** drop-downs that start at your Setup primary; change them for this conversation only (Setup keeps the default). **Refresh models** loads the provider's current list. Switching mid-conversation is allowed: the history is resent to the new model.
* **Backup model.** If a send fails with a temporary or model-specific problem (busy or HTTP 5xx, over a free limit, model retired, timeout, empty answer), the same conversation is sent once to your backup model, which can be on the other provider, and the answer says which model replied. Problems that a second model cannot fix (bad key, conversation too long, blocked content, no internet) are not retried. If both fail, the message names both and their reasons.
* **The API chat has its own message box and the same quick-prompt buttons as the copy-and-paste card.** A line above the box says exactly what the first message will attach (digest, number of event rows, alerts, roster names, data source) before you press Send. If you leave the box empty on the first send, the question from the copy-and-paste card is used. The copy-and-paste card never sends anything.
* **First message** carries your session digest and the relevant event rows (scrubbed of IP addresses, paths, Wi-Fi names and keys) plus your question, unless you turn off *Include my analysis in the first message*. Press **Analyze** first. Later messages carry only what you type, but every send resends the whole conversation (Gemini is stateless), so long chats use more of your quota. An expander under your first message shows exactly what was sent.
* **Repeated events are merged** before they are sent: the same event repeated within 10 seconds becomes one line with a count. This applies to the chat and to the copy-and-paste prompt, and keeps usage down without losing the picture.
* **Size meter.** Shows the conversation's approximate size against the model's input limit from Google; it warns at 75% and blocks Send when over (press **Clear**). It warns, it never trims silently.
* **Clear** starts a new conversation. The history is kept in memory only. **Save transcript** writes a Markdown file to `ai_transcripts` in your log folder (newest 20 kept) and offers it as a download. If you rebuild the Analysis after the chat started, a hint tells you the chat's data is older.
* **Test chat** sends one tiny real request to the chosen model (and to the backup, if set) to confirm each answers with its key (Test key only lists models).
* **Usage button** opens the provider's own limits page (Google: ai.dev/usage; Groq: console.groq.com/settings/limits). Google gives no usage figure to apps, so TotalTrainTool cannot show one. Groq reports what is left in each reply, so after a Groq answer the card shows the remaining requests and tokens. If the free limit is reached, the chat says so in plain words, with the wait time when Google gives one, and your message is returned to the input box so nothing is lost.
* **Saved and logged.** Each message sent is saved in `ai_prompts` (`..._chatN.md`, newest 50 kept). The program log gets one privacy-safe line per send/test (`AI CHAT send: provider, model, status, http, sizes, time`) and per save/clear. For troubleshooting, a failed call also logs the provider's own error status and message (trimmed, with anything key-like masked), Groq's request id and remaining-quota headers, any fall back to the backup (`AI CHAT fall back: ...`) and key-test failures (`AI key test (gemini|groq): ...`). Never the key, your text or the answers. Housekeeping lists and opens the transcripts folder.
* Free (unpaid) tiers, at Google and at Groq, may let the provider review or use what you send; check each provider's current terms for your account.

### Navigation (left rail, grouped by task)

| Group | Page | What it shows |
| :--- | :--- | :--- |
| **OPERATE** | **Overview** (home) | Slot gauge, track power, occupied blocks, link health, active locomotives, and a **Recent Alerts** strip (1–4 lines, newest first; click a line to open it in the Alerts page) |
| | **Locos** | 20-slot table with roster names, thumbnails and function labels, plus a **Consists** tree view (hardware `MU` and inferred WiFi/app consists) |
| | **Layout** | **Occupancy** tiles, **Transponding** zones, **Turnouts** state and history |
| | **Alerts** | Full filterable alert history, acknowledge, details, optional browser beep |
| **DIAGNOSE** | **WiThrottle** | LNWI/WiThrottle telemetry, capacity, and Layer 2 / Layer 3 correlation statistics |
| | **Messages** | The raw decoded message log (with a roster **Name** column); formerly *Stream* |
| | **Analysis** | Local only: session digest, on-screen local analysis, Word report and log viewer |
| | **AI Assist** | Prompt to copy and paste into Gemini, and the API chat (Google Gemini or Groq) |
| **FLEET** | **Roster** | Loaded JMRI roster, unrostered addresses, speed-step (CV29) mismatches |
| **SYSTEM** | **Housekeeping** | Log and CSV files plus saved prompt copies and reports, storage used against your limit, full folder paths with Open folder buttons (PC only), select and delete |

* **Header:** passive badge, L2/L3 status, track power, slot gauge, roster count, alert bell (unacknowledged count), sound toggle, focus-filter chip, Start / Stop / Setup.
* **Critical banner:** appears under the header only while a critical condition is active (for example slot exhaustion, SLOTMAX, LNWI rejection); **Acknowledge** dismisses it.
* **Shared focus:** clicking a loco, turnout, sensor/zone or alert narrows the Messages and Turnout history to that item. Clear it with the **✕** in the header.
* **Technician / Operator switch** (bottom of the rail) hides the DIAGNOSE, FLEET and SYSTEM groups for people who only want the layout views.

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

### Passive Layer 2 ↔ Layer 3 correlation

A passive monitor only sees what the WiThrottle server sends **to this PC's own connection**; it cannot see other throttles' commands. The WiThrottle page therefore compares **state the server broadcasts** (track power, turnouts) with the same state appearing on LocoNet, records which layer led and the latency, and counts matches and misses. A miss only raises an alert after that kind of update has been seen working at least once, so servers that never broadcast turnouts don't generate false alarms. True command round-trip timing, "where the drop happened", and Net-number shifts across multiple LNWIs are **not observable passively** and are intentionally not attempted.

### JMRI roster

Set **Setup → Roster → Roster path** to any of: the JMRI folder, a `roster.xml`, a JMRI **`.roster` / `.zip` export archive**, a copied roster folder, or an exported `.csv` / `.json`. Archives are extracted (XML and image files only, with a zip-slip guard) into a temporary cache folder. **Auto-detect** looks in `%USERPROFILE%\JMRI` and `%USERPROFILE%\.jmri`. The optional **Sync from JMRI web server** button reads `http://127.0.0.1:12080/json/roster` (read-only). Roster data supplies names, function labels (`F0–F28`), thumbnails, `CV29` speed-step capability, `CV61` transponding flag and `CV15/16` lock state, and feeds the AI digest.

### Logs and exports

Nothing is written to disk unless you ask for it. Files go to the **Log Export Folder** (`log_dir` in Setup → Logging); the folder is created on first use.

| File | How it is made | Contents |
| :--- | :--- | :--- |
| `dcc_session_<date>_<time>.csv` / `.json` | **Messages → Export CSV / JSON** (or automatically before the in-memory log resets, if *Auto-save CSV before auto-reset* is on, or from Analysis → *Save live buffer to logs*) | The events currently held in the Stream log |
| `dcc_alerts_<date>_<time>.csv` | **Alerts → Export alerts** (or Analysis → *Save live buffer to logs*) | Every alert in history, oldest first: first/last seen (full date and time), severity, category, message, count, acknowledged |
| `dcc_stream_<YYYYMMDD>.csv` | **Continuous log** switch (Messages page or Setup → Logging) | Every event that passes the *Logging Verbosity* filter, appended as it arrives, one file per day |
| `dcc_alertlog_<YYYYMMDD>.csv` | Same switch | Every alert and every repeat of an alert (`new` = 1 for the first occurrence) |

Continuous files rotate to `_p2`, `_p3`, ... when they reach a quarter of the disk cap (at least 1 MB). The **stored-CSV limit** (Setup → Logging, default 100 MB, 0 = no limit) checks the stream, alert-log and alert-export CSVs every 5 minutes; over the limit, a prompt offers to delete the oldest files, and nothing is deleted without your approval. The **Housekeeping** page lists the files and lets you tick and delete them (files in use are protected, and only managed log file names can be deleted). It also lists the saved Gemini prompt copies (`ai_prompts`) and Analysis reports (`ai_reports`), which do not count toward the CSV limit. The page shows the full path of each folder and has **Open log folder / Open prompt copies / Open reports** buttons that open File Explorer there. These work only for a browser on the PC itself (loopback, or the PC's own LAN address); from a tablet or another computer the buttons are turned off and a note says so, because they would open Explorer on the PC, not on your device. Continuous logging is off by default. If the folder cannot be written, continuous logging switches itself off and raises a warning alert. Avoid pointing the log folder at a cloud-synced folder (for example Google Drive), because the sync client will keep re-uploading the growing file.

### Setup, network and tray features

* **First-run wizard** (shown when no `sniffer_config.json` exists): probes Layer 2, Layer 3 and the roster (for Layer 3 it checks both the LNWI at `192.168.7.1:12090` and a JMRI WiThrottle server on this PC at `127.0.0.1:12090`, listening for the WiThrottle greeting so a different program on that port is not mistaken for one; you can connect to either, or skip), then has an optional **AI Assistant** step (the Google AI Studio key, with Test key and the live model list; skip it if you have no key), an optional **Windows Tray & Startup** step (both off by default), and the logging and firewall step. Every optional step has a Skip button.
* **Layer 2 defaults to Disabled.** Nothing is captured until you choose Simulator, Direct USB or JMRI TCP in Setup. When the Simulator is active the header badge turns orange ("SIMULATOR (not live)") and an amber banner says the traffic is scripted.
* **PC network panel (Setup → Connection → Layer 3):** shows Ethernet / Wi-Fi adapters with IPv4 address, gateway, link status and current SSID; **Scan** lists nearby Wi-Fi networks (LNWI SSIDs are called out); **Join selected network** (with password when needed); **Stop auto-connecting to current network** stops Windows jumping back to the home LAN when the LNWI drops. These change only this PC's Wi-Fi settings. A green / orange / red **LNWI connection indicator** sits at the top of the Layer 3 setup area.
* **Wi-Fi scan needs Windows Location access.** On Windows 11 24H2 and newer, Windows refuses to list nearby Wi-Fi networks unless **Settings → Privacy & security → Location** has *Location services* **and** *Let desktop apps access your location* turned on. If a scan finds nothing, the app explains the cause and offers an **Open Location settings** button. Wi-Fi scans, joins and LNWI status changes are written to `totaltraintool.log`.
* **Tray app (Setup → System):** run as a tray icon that supervises the web server. RED = Layer 2 not connected / server stopped, YELLOW = Layer 2 OK but Layer 3 or roster missing, GREEN = Layer 2 + Layer 3 + roster. Double-click opens the web interface; right-click: Start/Stop web server, Open configuration folder, Quit. Needs `pystray` and `Pillow` (in `requirements.txt`). Command-line flags: `--server` (headless web server), `--boot` (no browser pop-up), `--no-tray` (ignore the tray setting).
* **Start with Windows** (off by default) adds a per-user startup entry. The optional **start-up delay** (default 0 seconds) makes TotalTrainTool wait after Windows sign-in before it starts listening, to let JMRI or other programs start first.
* **Analysis report (Word).** The **Build report (.docx)** button under the session digest creates a formatted Word report from the local analysis, with no AI and nothing sent anywhere: when and where the data was collected, a summary of findings, the alerts in a colour-coded table, tables of locos, turnouts, sensors, transponding and event types, and samples of the relevant events (the events around each warning or critical alert, and power/error events, with repeats merged; never the whole log). It follows the roster-names switch and removes IP addresses, Wi-Fi names, paths and keys. The file is saved in `ai_reports` inside your log folder (newest 20 kept) and downloads through the browser, including from a tablet. The program log records its file name and counts.
* **Prompts sent to Gemini are saved locally.** Each time you press Copy prompt, Open gemini.google.com or Download prompt, the exact (already scrubbed) prompt is saved in `ai_prompts` inside your log folder (newest 50 kept) and the program log records its file name, size, event-row and alert counts, alert categories and a short id. These copies are not part of Submit Logs. The prompt tells Gemini to treat the data as real, to keep observed facts, inferences and general advice apart, and to finish with an ASSUMPTIONS list. Besides power and error rows, it includes each alert's neighbouring events (30 s before to 10 s after, for the same loco when the alert names one), with repeated identical events merged.
* **What the program log records for the AI features.** `totaltraintool.log` gets short status lines only: key test result (status, HTTP code, model count, milliseconds), paste fixes applied, settings saved (key new/cleared/unchanged, model name), the start-up model check, Analysis and AI Assist page actions (data source, prompt size and row count, Copy / Open Gemini / Download presses, log downloads) a one-line **SETUP SCAN** result for each scan the wizard runs (COM ports found, whether JMRI LocoNetOverTcp, the LNWI and a JMRI WiThrottle server were verified, how many roster files and whether the JMRI web roster answered, and whether it was empty; status words and counts only, no names or paths), the result of each Wi-Fi connect request (sent or failed), Layer 2 and Layer 3 connection status changes, the outcome of each roster load or JMRI web sync, a one-line **JMRI SCAN** result (whether JMRI is installed, a profile was found, which servers JMRI starts, their ports, its connection kind and roster size; no folder or user names), **WIZARD[...]** event lines for each run of the Setup Wizard (when it opened, each scan and how long each probe took, the steps visited, each choice and whether the user, the scan or the direct-attach plan made it, the JMRI prompt and what was chosen, button presses, and how the wizard ended; status words, numbers and yes/no only, never names, addresses or paths; an error the wizard recovered from is logged with its trace, with your user folders and Windows user and PC names replaced), a **JMRI FILES** report once each time the wizard opens (see below), a **PREFERRED SETUP** line (whether JMRI's Layer 2, Layer 3 and roster services answered, as state words, and whether the user chose to quit or to continue with direct attach), a **JMRI ADVICE** line naming the warnings the wizard showed (fixed code words such as `usb_and_no_servers` or `roster_empty`, not the message text), and a WARNING line when JMRI uses the DCS52 over USB with no servers turned on, connection retries (the first failure, every 10th attempt, and the give-up after 5 minutes), the start-up delay and automatic start after a Windows sign-in, and a one-line Setup Wizard summary. It never contains the key, the prompt, your question text or log content.
* **Submit Logs** sends a sanitized zip (the program log and its two older backups first, then the newest capture files, plus a sanitized `sniffer_config.json`; the `ai_*` folders are never included) to the developer through **Forminit** first (up to 20 MB) and falls back to staticforms (4.3 MB limit). Keys are never in source: they come from the `TTT_FORMINIT_KEY` / `TTT_FORMINIT_FORM` / `TTT_STATICFORMS_KEY` environment variables or a git-ignored `_secrets.py` (see `_secrets.example.py`). The release workflow writes `_secrets.py` from the repository secrets `SECRET_FORMINIT_API`, `SECRET_FORMINIT_TTT_FORM` and `STATICFORMS_API_KEY`. Every attempt and its result is written to `totaltraintool.log`.

### iPhone / iPad over your home Wi-Fi (PWA-style, plain HTTP)

Open `http://<pc-ip>:8080` in **Safari**, tap **Share → Add to Home Screen**. The app then launches full-screen from its own icon (no Safari bars), with dark status bar, safe-area padding around the notch / home indicator, and a tablet/phone layout.

* **Layout switch** (header button with the devices icon): **Auto** (default; compact layout below 900 px wide, so a phone or a portrait iPad is compact and desktop browsers are unchanged), **Always compact**, **Always full**. The choice is remembered per browser/device.
* **Touch-friendly mode** (header **touch** button, or the Layout menu: Auto / Always on / Off). It makes buttons, tabs, list rows, table rows, check boxes and switches at least about 44 px, keeps text fields at 16 px (so an iPad does not zoom in when you tap one), makes dialogs nearly full width, and stops **Enter** from sending the AI Assist question (use the button). **Auto** turns it on for an iPhone or iPad only. A Windows 2-in-1 stays off until you tap the touch button when you flip it into tablet mode, and the choice is remembered on that device. It is independent of the Compact layout (screen width).
* **Compact layout:** bottom navigation bar (Overview / Locos / Layout / Alerts / More), cards stack full width, secondary badges and table columns are hidden, header buttons become icons.
* **Sound:** iOS only allows audio after a tap. The first touch on the page unlocks it; the speaker button in the header also plays a test beep when you turn sound on.
* **Limits over plain HTTP** (iOS requires HTTPS for these): no service worker, **no push notifications, no offline mode, and no screen wake-lock**. The screen will still auto-lock and background tabs freeze, so alerts only sound while the app is open. Set *Settings → Display & Brightness → Auto-Lock → Never* (or use Guided Access) on a wall-mounted iPad.
* Give the PC a **DHCP reservation** in your router so `<pc-ip>` never changes, otherwise the home-screen icon will stop working when the address changes.
* An iPad joined only to the LNWI Wi-Fi has no internet and cannot reach the PC's home-LAN address; for the Analysis handoff it must be on a network that can reach the PC and the internet.

---

## Verification Status

| Area | Status |
| :--- | :--- |
| Decoder state tracking, alert engine, correlation logic, roster parsing, AI digest | **Unit-tested** with synthetic data (`tests/`); the digest is also run against a real capture when one is present |
| Simulator scenario → every alert type | **Replayed and verified** in virtual time |
| NiceGUI pages | Built and syntax-checked; **need a real run in a browser** to confirm layout and styling. This includes the Analysis and AI Assist pages. The iOS / compact layout (`pwa.py`, bottom nav) is likewise unverified on a real iPhone or iPad |
| **JMRI roster parsing** | Unit-tested on **synthetic** files, including the ZIP `.roster` export layout. Run `python roster_loader.py "user test data\JRMI Complete Roster as of July 26.roster"` against your real export and check the summary |
| **WiThrottle message formats** (`PPA`, `PTA`, `PTL`) | Based on published protocol notes; **unverified** against a real LNWI/JMRI capture |
| `0xED` (DCC immediate) packet byte count | Uses REPS bits 4–6 per the LocoNet spec; verify against real `0xED` traffic |
| Consist chain direction (`0xB9` slave → master) | Assumed from the LocoNet spec; verify with a real consist |
| Transponding zone number vs. sensor number | Assumed equal (`link_zone_to_sensor`); switch off in Setup if your detectors number them differently |
| Wi-Fi parsing | Assumes English-language Windows `netsh` output |
| Key test against Google | Tested with a simulated network only; try it once with your real key |
| Tray icon, startup entry, copy / download from Analysis on iPad | Windows-only or browser-only behavior; verify on your devices |

---

## Companion Utility: USB_Power_Checker

**`USB_Power_Checker.exe`** is a small separate Windows utility (it is not part of `TotalTrainTool.zip` and TotalTrainTool does not need it) for making the DCS52 USB connection more stable. Run it as administrator. It:

* lists every USB host controller (xHCI), root hub and generic USB hub and shows, and lets you change, **Allow the computer to turn off this device to save power**;
* shows and changes the Windows power plan settings **USB selective suspend** and **USB 3 Link Power Management**;
* finds train equipment (DCS52, NCE USB interface, LocoBuffer-USB/NG, Lenz LI-USB, and any USB-serial/COM device) and shows which USB hub it is plugged into, so you can see whether Windows may power that hub down.

Download `USB_Power_Checker.exe` from the Assets list of a [release](https://github.com/danceden99-ops/TotalTrainTool/releases). Source is in [`tools/USB_Power_Checker`](tools/USB_Power_Checker) (C# / .NET 8; build with `build.bat`). After changing settings, unplug and re-plug the DCS52 USB cable.

---

## Connection Topologies & Available Data (USB vs. Wi-Fi)

You do **not** need to connect your Windows PC via both DCS52 USB and LNWI Wi-Fi at the same time. **TotalTrainTool** adapts to whichever connection mode(s) you enable in the runtime **Setup** dialog.

### Is LNWI Wi-Fi needed when connected via DCS52 USB?
* **No.** When your Windows PC is connected to the DCS52's rear USB port (or to JMRI's `LocoNetOverTcp` server), the app already receives the complete **Layer 2 (LocoNet)** stream. Because the LNWI translates every mobile throttle command onto LocoNet, all mobile throttle speed, direction, function and turnout actions are captured over Layer 2 without joining the LNWI Wi-Fi.
* *(If JMRI is running on the same PC and occupying the DCS52 USB COM port, close JMRI for Direct USB mode or use JMRI `LocoNetOverTcp` mode to share the stream without a COM port conflict.)*

### What extra data is available with both USB and Wi-Fi connected?
Enabling the **Layer 3 Passive WiThrottle Monitor** alongside **Layer 2** adds:
* **Socket and session metrics:** reachability, TCP connect latency, server software/protocol version, heartbeat interval.
* **WiThrottle-level power state** and server protocol messages.
* **Cross-layer diagnostics:** the Layer 2 ↔ Layer 3 correlation above and LNWI capacity/rejection hints.

### Connection topology comparison

| Setup Scenario | DCS52 USB Needed? | LNWI Wi-Fi Needed? | Data & Telemetry Captured |
| :--- | :--- | :--- | :--- |
| **1. Direct DCS52 USB Only** *(recommended starting mode)* | Yes (PC to DCS52 rear USB, JMRI closed) | No | Full Layer 2 traffic: slots, `SLOTMAX`/steal/dispatch, consists, turnouts, occupancy, transponding, and all mobile-throttle commands translated onto LocoNet |
| **2. JMRI `LocoNetOverTcp` Only** | No (JMRI holds the USB port) | No | Full Layer 2 relayed over TCP port `1234`, plus optional Layer 3 if WiThrottle points at JMRI |
| **3. Direct USB + LNWI Wi-Fi** | Yes | Yes (PC joined to `Dtx1-LnServer_XXXX-7`) | Layer 2 **plus** Layer 3 telemetry and correlation |
| **4. Offline Simulator** | No | No | Scripted synthetic traffic for demos and UI checks |

### Operational notes for LNWI Wi-Fi
* **LNWI 4-device limit:** an LNWI supports up to **4 concurrent Wi-Fi devices**. Connecting your PC uses **1 of the 4**, leaving 3 for throttles. The app cannot observe how many others are connected, so enter that number in Setup.
* **Traffic visibility:** joining the LNWI Wi-Fi creates a point-to-point link to `192.168.7.1:12090`; it does not mirror other phones' traffic and does not route Internet traffic. With a single Wi-Fi adapter, uncheck *Connect automatically* on your home Wi-Fi profile during testing so Windows does not drop the LNWI SSID.

---

## Project Directory Contents

| Path | Purpose |
| :--- | :--- |
| `app.py` | NiceGUI app shell: application state and capture logic, header, alert banner, navigation rail, timers, sound, log export |
| `ui_pages/` | One module per page (`overview`, `locos`, `layout_view`, `alerts_page`, `network`, `stream`, `ai_analysis`, `roster_page`, `housekeeping_page`), plus the setup dialog and wizard (and its preferred-setup prompt, `setup_preferred.py`), network panel, Submit Logs dialog and shared `common.py` |
| `ai_client.py` | Google Gemini key cleaning, live key test, model list and chat, plus the shared error-detail and log helpers (standard library only) |
| `ai_settings.py` | The optional AI key / model controls, shared by the Setup dialog and the first-run wizard |
| `ai_report.py`, `docx_writer.py` | The Word analysis report: the content builder, and a standard-library-only .docx writer (no extra package) |
| `localclient.py` | Tells whether a browser is on the PC itself (used to enable PC-only features such as Open folder and the key field) |
| `ai_digest.py` | Offline AI helper: reads saved logs or the live buffer, builds the session digest and the privacy-scrubbed prompt (no AI library, no network) |
| `diagnostics.py` | Alert log, alert rules (slots, steal, consist, occupancy, transponding, roster) and Layer 2 ↔ Layer 3 correlation engine |
| `loconet_decoder.py` | LocoNet frame parser, 20-slot tracker, plus sensor / transponding / turnout / consist state and a signal queue |
| `l3_parser.py` | Passive WiThrottle message interpreter (`PPA`, `PTA`, `PTL`); unverified |
| `roster_loader.py` | Read-only JMRI roster loader (folder / XML / `.roster` ZIP export / CSV / JSON / web JSON); `python roster_loader.py <path>` prints a quick summary |
| `replay_capture.py` | Offline tool: replays a saved session CSV through the decoder and alert engine and prints a report |
| `transports.py` | Layer 2 readers (USB COM, `LocoNetOverTcp`, scripted Simulator) and the passive WiThrottle monitor |
| `net_tools.py`, `setup_probe.py` | PC network adapter / Wi-Fi helpers and connection probes (including the WiThrottle greeting check) |
| `wizard_log.py` | The Setup Wizard's event lines for the program log, the field-cleaning and the redaction of this PC's folders and user names |
| `jmri_info.py` | Read-only detection of an installed JMRI (program folder, last-used profile, server ports, start-up servers, connection kind, roster size), the wizard's JMRI advice, the preferred-setup verdict and the direct-attach alternative |
| `ai_providers.py` | Primary and backup model slots, provider dispatch and the one-time fall back to the backup |
| `groq_client.py` | Groq key test, model list and chat (OpenAI-style API), with rate-limit headers |
| `retry_policy.py` | Retry timing (every 5 s, then every 30 s after 5 minutes), its messages, and the start-up delay limits |
| `capture_insights.py` | Stuck-command, refused-request, driven-together and outage detection (listen-only, pure logic) |
| `instance_lock.py` | Stops a second copy from starting |
| `tray_app.py`, `winstart.py` | System-tray supervisor and the Windows startup entry |
| `config.py` | Loads and saves `sniffer_config.json` |
| `stream_logger.py`, `housekeeping.py` | Continuous daily CSV logging, alert export, disk cap, and log-file listing / deletion |
| `log_submitter.py` | Program log, and the sanitized Submit Logs bundle |
| `pwa.py` | Home-screen manifest, generated icons, iOS meta tags, safe-area CSS, compact-layout switch, iOS audio unlock |
| `version.py` | Application release version |
| `tests/` | Unit tests (no NiceGUI needed) |
| `simulated_traffic/` | LocoNet test data, generator and JMRI replay instructions |
| `doc/` | Roadmap, AI assistant plan, layout guide, testing guide and architecture figure |
| `requirements.txt` | `nicegui`, `pyserial`, `pystray`, `pillow` |
| `Run_TotalTrainTool.bat` | One-click Windows launcher (creates a venv, installs dependencies, starts `app.py`) |

### Running the tests

```powershell
python -m unittest discover -s tests -v
python replay_capture.py "path\to\dcc_session_XXXX.csv" --roster "path\to\roster"
```

---

## Additional Software Required & Windows Installation Commands

### Required just to run the packaged release (`TotalTrainTool.exe`)
1. **Operating system and browser:**
   * **Windows 10 or Windows 11 (64-bit)**
   * Any modern web browser (**Microsoft Edge**, **Google Chrome**, or **Firefox**)
   * No Python installation or internet connection is required to run `TotalTrainTool.exe` offline. An internet connection is only used for optional features (**Check for Updates**, **AI Assist**, **Submit Logs**, and JMRI web roster sync).
2. **DCS52 USB serial driver check** *(only if using Direct USB mode)*:
   ```powershell
   Get-PnpDevice -Class Ports -Status OK | Format-Table FriendlyName, Status
   ```
   (or **Device Manager → Ports (COM & LPT)**).
3. **Optional: JMRI and Java** *(only for `LocoNetOverTcp`, JMRI WiThrottle, or JMRI web roster sync)*:
   1. Open **JMRI** (Java 11 or 17) **before** starting TotalTrainTool if JMRI should own the DCS52 USB port. If TotalTrainTool starts first it keeps looking for JMRI's servers for 5 minutes.
   2. **LocoNet → Start LocoNetOverTcp Server** (default TCP port `1234`).
   3. In TotalTrainTool **Setup**, choose **JMRI LocoNetOverTcp (TCP Socket)** at `127.0.0.1:1234`.
   4. For roster sync, enable JMRI's web server (default port `12080`).

---

### Required only to run or build locally from source (instead of using GitHub release binaries)
An internet connection is required **once** to install Python and its supporting packages.

1. **Install Python 3.10+:**
   ```powershell
   winget install -e --id Python.Python.3.12
   ```
   or download the 64-bit installer from [python.org/downloads](https://www.python.org/downloads/) with **"Add python.exe to PATH"** checked.
2. **Install Python supporting libraries** (`nicegui>=2.0.0`, `pyserial>=3.5`, `pystray`, `pillow`):
   * **Automatic:** double-click **`Run_TotalTrainTool.bat`** (creates `%LOCALAPPDATA%\TotalTrainTool\venv`, installs `requirements.txt`, and launches `app.py`).
   * **Manual (PowerShell):**
     ```powershell
     python -m venv "$env:LOCALAPPDATA\TotalTrainTool\venv"
     & "$env:LOCALAPPDATA\TotalTrainTool\venv\Scripts\Activate.ps1"
     python -m pip install --upgrade pip
     pip install -r requirements.txt
     python app.py
     ```
3. **Build the standalone Windows folder (`TotalTrainTool.exe` + `_internal\`) locally with PyInstaller (optional):**
   ```powershell
   pip install pyinstaller
   pyinstaller --onedir --name TotalTrainTool --collect-all nicegui --hidden-import _secrets --collect-submodules pystray --clean app.py
   ```
