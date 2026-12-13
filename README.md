# Unofficial OPPO Enco Buds2 — Windows Companion Dashboard

> **Unofficial Community Project:** This software is an independent, unofficial Windows companion utility built for personal interoperability with OPPO Enco Buds2. It is **not affiliated with, endorsed by, sponsored by, or associated with OPPO, HeyTap, or HeyMelody**. All product names remain the property of their respective owners.

A local Windows desktop app, System Tray utility, and web dashboard that brings HeyMelody-style battery telemetry, charging status, **Enco Master Audio Effects**, **Game Mode**, and **one-press Bluetooth reconnect** to Windows 10/11 over Bluetooth Classic RFCOMM (`OPOv1`).

---

## Features

### 1. Live Battery & Charging Telemetry (`Left`, `Right`, `Charging Case`)
- **Per-component battery gauges:** Circular gauges and status badges for Left Bud, Right Bud, and Charging Case over OPOv1 (`0x0106` / `0x8106`).
- **Real-time charging & placement states:** Decodes OPOv1 battery charging bit (`0x80`) and component state flags (`0x0109` / `0x0204`) to distinguish *Active*, *In Case*, *In Case · Charging*, *Lid Open / Closed*, *Buds Out*, and *Disconnected*.
- **Smart context hints:** Automatically explains open-lid standby (where Enco Buds2 pauses bud charging while the case lid stays open) and out-of-case case readings.
- **Persistent charging case cache (`state_cache.json`):** Because the charging case has no independent Bluetooth radio, its latest percentage and timestamp are cached locally (`state_cache.json` / `%LOCALAPPDATA%\EncoBuds2Dashboard\state_cache.json`) and shown with a relative timer when earbuds are removed.

### 2. Instant Live Push + Fast Polling
- Handshakes via `0x0100` + `REGISTER_FRAME`, subscribes with `0x0200` / `0x0201` (event IDs `1–6`), and reacts immediately to live `0x0204` push notifications (docking/removing buds, opening/closing lid, Game Mode toggles) alongside `1.5s` polling.
- Filters noisy diagnostic push subtypes (`0xF2`, `0xF4`) while surfacing useful telemetry.

### 3. Enco Master Audio Effects (EQ Control)
- Read and switch equalizer presets directly from Windows using OPOv1 `0x010F` / `0x0406`:
  - **Original Sound** (`0` — Balanced natural)
  - **Bass Boost** (`1` — Deep punchy bass)
  - **Clear Vocals** (`2` — Crisp voice focus)
- Available in the Desktop App, System Tray **Audio Effects** submenu, and Web UI, and stays synced if changed externally (`0x0504` push).

### 4. Low-Latency Game Mode Toggle
- Toggle **Game Mode** (`ON` / `OFF`) from the Desktop App, System Tray (**Game Mode (Low Latency)**), or Web UI using OPOv1 `0x010D` / `0x0403` (feature ID `6`) with live `0x0204` subtype `0x05` state synchronization.

### 5. One-Press Bluetooth Connect (`Connect` Button & Tray Action)
- **Connect** button in the header (plus **Connect Earbuds** in the System Tray menu and `POST /api/connect`) triggers Windows Kernel Streaming Bluetooth audio reconnect (`IOCTL_KS_PROPERTY` / `KSPROPSETID_BtAudio` `KSPROPERTY_ONESHOT_RECONNECT`) across both A2DP (`BTHENUM\...\SRC`) and Intel Smart Sound Technology Hands-Free offload (`IntcBtTopoRender_*`), with an `AF_BLUETOOTH` RFCOMM wake fallback and immediate telemetry reattachment.
- *Hardware note:* OPPO Enco Buds2 uses single-connection Bluetooth 5.2 (no simultaneous dual-device multipoint). Pressing **Connect** pulls the link when the buds allow handoff; if another device holds an active audio lock and refuses takeover, the UI displays a clear prompt to pause/disconnect there and retry.

### 6. Native Windows Desktop App, System Tray & Standalone `.exe`
- **Native UI (`PySide6`):** Dark and Light theme toggle (with Windows DWM dark titlebar integration), **Compact Mini Mode** (`⊟`), single-instance lock (`QLocalSocket` / `QLocalServer`), and minimize-to-tray support.
- **System Tray companion:** Live custom-drawn battery status tray icon, `L / R / Case` tooltip, quick **Connect Earbuds**, **Refresh Now**, **Audio Effects** submenu, **Game Mode** toggle, **Run at Windows Startup** (`HKCU\...\Run`) toggle, and optional low-battery Windows toast notifications (`<= 20%`).
- **PyInstaller `.spec` ready:** Includes `EncoBuds2Dashboard.spec` and procedural icon generator (`make_icon.py` -> `enco_icon.ico`) for building a standalone single-file `EncoBuds2Dashboard.exe`.

### 7. Zero-Dependency Web Dashboard & Local API
- `server.py` uses Python 3 standard library only (`http.server` + Server-Sent Events on `127.0.0.1:18765`) and serves `index.html`.
- Includes `Start-Enco-Dashboard.bat` (starts server and opens Microsoft Edge in `--app` mode) and `Stop-Enco-Dashboard.bat`.
- REST & SSE endpoints: `GET /api/status`, `GET /api/events` (SSE), `POST /api/refresh`, `POST /api/connect`, `POST /api/eq`, `POST /api/game-mode`, `POST /api/shutdown`.

### 8. Diagnostics & Live Protocol Drawer
- Expand **Device Info, Settings & Live Feed** to inspect Bluetooth MAC, dynamic SDP RFCOMM channel, Product ID (`0x0103`), Left / Right / Case firmware versions (`0x0105`), raw latest hex frames (`0x8106`, `0x8109`, `0x810F`, `0x810D`), and a live timestamped event feed.

---

## Supported & Compatible Earbuds

Device discovery (`find_target_device`) automatically finds any paired earbuds exposing the HeyMelody / **OPOv1** Classic Bluetooth RFCOMM service (`0000079a-d102-11e1-9b23-00025b00a5a5`) as well as paired `"oppo"`, `"enco"`, `"oneplus"`, `"nord"`, `"realme"`, `"dizo"`, or `"buds"` audio devices.

| Brand / Family | Models | Status | Notes |
| --- | --- | --- | --- |
| **OPPO Enco** | **OPPO Enco Buds2** (`120C06`) | **Verified (Tested)** | All features verified on Windows 11: L/R/Case battery, charging flags, docking/lid detection, Enco Master EQ (`0/1/2`), Game Mode (`feature 6`), and One-Press BT Connect. |
| **OPPO Enco (Other)** | Enco Buds (`062410`), Enco Air / Air2 / Air2 Pro / Air3 / Air3 Pro / Air5 Pro, Enco Free2 / Free2i, Enco X / X2 / X3 | **Untested (OPOv1 Ecosystem)** | Shares the HeyMelody `0000079a-...` RFCOMM protocol. Battery, placement, Game Mode, and basic EQ (`0/1/2`) may work; untested firmware may differ in handshake or preset IDs. |
| **OnePlus Buds / Nord** | OnePlus Buds / Buds 2 / Buds 3 / Buds 4, Buds Pro / Pro 2 / Pro 3, Nord Buds / Nord Buds 2 / Nord Buds 3 / 3 Pro, Buds Ace / Ace 3 | **Untested (OPOv1 Ecosystem)** | Uses the shared OPOv1 / HeyMelody protocol. No ANC, Transparency, or Multipoint UI controls are included yet. |
| **realme / DIZO** | realme Buds Air 3 / Air 5 / Air 5 Pro / Air 7, Buds T300 / T200 Lite, DIZO OPOv1 models | **Untested (OPOv1 Ecosystem)** | Older/OPOv1 Classic RFCOMM models use the same protocol stack; BLE-only (`0x1107` or GATT-only) models are not supported. |

> Tested another OPOv1 model? Check your **Device Info** drawer (`Product ID`, firmware, and raw frames) or open an issue/PR with results!

---

## Requirements

- Windows 10 / 11 with Bluetooth Classic
- Paired OPPO Enco Buds2 (or another compatible OPOv1 / HeyMelody earbud)
- **For Web Dashboard (`server.py`):** Python 3.10+ (zero third-party packages required)
- **For Native Desktop App (`desktop_app.py`) / `.exe` build:** `PySide6` (and `PyInstaller` + `Pillow` if rebuilding the `.exe` or regenerating `enco_icon.ico`)

---

## Usage

> **Note:** Windows allows only one application at a time to hold the earbuds' OPOv1 RFCOMM channel. Run **either** the Desktop/Tray app (`desktop_app.py` / `EncoBuds2Dashboard.exe`) **or** the Web Server (`server.py`), not both simultaneously.

### Option A: Native Desktop & System Tray App
```powershell
python desktop_app.py
```
Optional flags:
- `--tray` / `--minimized` — start minimized to the Windows System Tray
- `--smoke-test 3.5 --screenshot preview.png` — run briefly, print snapshot JSON + save screenshot, and exit

### Option B: Web Dashboard
Double-click `Start-Enco-Dashboard.bat` (launches `server.py` and opens Edge `--app`), or run manually:
```powershell
python server.py --port 18765
```
Then open `http://127.0.0.1:18765`. Stop it via `Stop-Enco-Dashboard.bat`.

### Option C: Build Standalone Windows `.exe`
```powershell
pip install PySide6 pyinstaller
pyinstaller --noconfirm EncoBuds2Dashboard.spec
```
The compiled executable is output to `dist\EncoBuds2Dashboard.exe`.

### Run Unit Tests
```powershell
python test_opov1.py
```

---

## Project Structure

| File | Purpose |
| --- | --- |
| `opov1_client.py` | Windows Bluetooth/SDP auto-discovery, KS audio reconnect, OPOv1 varint codec, live monitor, EQ & Game Mode controls, cache |
| `desktop_app.py` | Native `PySide6` window + System Tray app (single-instance, startup toggle, toast alerts) |
| `server.py` | Local stdlib HTTP + SSE dashboard server (`127.0.0.1:18765`) |
| `index.html` | Single-page HeyMelody-style web dashboard UI |
| `make_icon.py` / `enco_icon.ico` | Programmatic multi-resolution Windows `.ico` generator & icon asset |
| `EncoBuds2Dashboard.spec` | PyInstaller build spec for standalone `.exe` |
| `test_opov1.py` | Unit tests for OPOv1 framing, battery/state decoding, EQ, Game Mode, caching, and BT connect logic |
| `Start-Enco-Dashboard.bat` / `Stop-Enco-Dashboard.bat` | One-click Windows web dashboard launcher and stopper |

---

## License

Licensed under the [MIT License](LICENSE). Provided `"AS IS"` without warranty of any kind.
