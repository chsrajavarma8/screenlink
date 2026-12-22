# ScreenLink

**A self-hosted remote desktop in your browser.** Run one command on your computer, and the person you trust opens a link: they see your screen at up to 60 FPS and, after you click **Allow**, can use your mouse and keyboard. No account, no cloud, nothing to install on their side.

[![CI](https://github.com/chsrajavarma8/screenlink/actions/workflows/ci.yml/badge.svg)](https://github.com/chsrajavarma8/screenlink/actions/workflows/ci.yml)
[![Security](https://github.com/chsrajavarma8/screenlink/actions/workflows/security.yml/badge.svg)](https://github.com/chsrajavarma8/screenlink/actions/workflows/security.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)

![The ScreenLink viewer: the remote screen fills the window, with a floating toolbar](site/img/stream.webp)

> Only use ScreenLink on computers you own or have permission to access. The host always sees who connects and can stop everything instantly.

## Contents

- [Features](#features)
- [Screenshots](#screenshots)
- [Download for Windows (ScreenLink.exe)](#download-for-windows-screenlinkexe)
- [Requirements](#requirements)
- [Installation](#installation)
- [Quick start](#quick-start)
- [Using the web UI](#using-the-web-ui)
- [Recordings](#recordings)
- [Configuration](#configuration)
- [Deployment](#deployment)
- [Architecture](#architecture)
- [Development](#development)
- [Troubleshooting](#troubleshooting)
- [Security](#security)
- [Roadmap](#roadmap)
- [Contributing, support and license](#contributing-support-and-license)
- [Terms, privacy and contact](#terms-privacy-and-contact)

## Features

- **Low-latency streaming.** 30, 60 or custom FPS. Only changed regions are sent, slow viewers skip frames instead of lagging, and quality adapts automatically. In our tests on a 1920×1200 laptop: about 60 FPS, 10–15 ms from screen to browser ([benchmarks](docs/BENCHMARK.md)).
- **Full remote control.** Mouse, scroll, drag, every key and shortcut. An **on-screen keyboard** with sticky modifiers and 28 one-tap shortcuts works on phones and tablets.
- **Window management.** List, focus, snap to 15 layouts, tile, move between monitors, switch virtual desktops.
- **Recordings.** Four quality presets, pause/resume, a library with search, rename and delete, a built-in player, and export to MP4 or WebM.
- **Files and clipboard.** Drag-and-drop transfer with SHA-256 integrity checks; clipboard sync in the direction you choose.
- **Macros and layouts.** Record and replay steps; save and restore window arrangements.
- **Consent built in.** An Allow / Deny popup for every connection, a view-only mode enforced by the server, a visible recording sign, and an emergency-stop hotkey.
- **Private by design.** Listens only on your own computer by default. No telemetry, no accounts, no third-party servers.

## Screenshots

| Recordings library | Built-in player | On a phone |
|---|---|---|
| ![Recordings dialog](site/img/recordings.webp) | ![Recording player](site/img/player.webp) | ![Phone with keyboard](site/img/mobile-keyboard.webp) |

All screenshots use the built-in synthetic test screen.

## Download for Windows (ScreenLink.exe)

No Python needed.

1. Download **`ScreenLink.exe`** from the [latest release](https://github.com/chsrajavarma8/screenlink/releases/latest).
2. Double-click it. If Windows SmartScreen warns about an unknown publisher, click **More info → Run anyway** (the program is open source but not code-signed).
3. A **share window** opens with a one-click link, a **Copy link** button and a QR code. Send the link (or let them scan the QR code on a phone): it connects with no code to type. On a Public Wi-Fi, click **Yes** once when Windows asks to open the firewall.
4. When they connect, click **Allow control**, **Allow view only** or **Deny**. Close the window to stop sharing.

`ScreenLink.exe` takes the same options as the Python command, for example `ScreenLink.exe share --view-only`, `ScreenLink.exe serve` (this computer only) or `ScreenLink.exe --help`. Each release also lists the file's SHA-256 checksum in `SHA256SUMS.txt`.

## Requirements

| | |
|---|---|
| Host (shared computer) | Windows 10/11, macOS 12+, or Linux with X11; Python 3.10 or newer |
| Viewer | Any recent Chrome, Edge, Firefox or Safari (desktop, Android, iOS) |
| Optional | `dxcam` (Windows, much faster capture), `opencv-python-headless` (fast scaling, WebM export), `ffmpeg` on PATH (MP4 export) |

Per-OS details (macOS permissions, Linux packages, Wayland limits): [docs/PLATFORMS.md](docs/PLATFORMS.md).

## Installation

```bash
git clone https://github.com/chsrajavarma8/screenlink.git
cd screenlink
python -m venv .venv
# Windows: .venv\Scripts\activate        macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

Or install it as a package with the `screenlink` command: `pip install .` (or `pip install ".[fast]"` for the optional accelerators).

The optional packages make a big difference (1920×1200 laptop):

| Stage | Without | With |
|---|---|---|
| Capture (Windows) | mss/GDI ≈ 33 ms | dxcam/DXGI ≈ 2–4 ms |
| 75 % resize | Pillow ≈ 19 ms | OpenCV ≈ 5 ms |

## Quick start

### On this computer (try it out)

```bash
python -m screenlink serve
```

Open the printed `http://127.0.0.1:8765/#token=…` link. The token sits in the `#fragment`, so it is never sent to the server or written to logs.

### Share with someone on the same Wi-Fi

1. Run `python -m screenlink share`, or on Windows double-click **`share-lan.bat`**. Add `--view-only` if they should only watch, or `--fps 60` for smoother motion.
2. Windows Firewall: on a *Public* network, ScreenLink asks once (a Windows **Yes / No** prompt) to open its port for Private and Public networks. If Windows shows its own firewall popup instead, click **Allow** with both boxes ticked. `share --add-firewall-rule` opens the port on any network; `--no-firewall-rule` never touches the firewall.
3. A share window (and the terminal) shows what to send:
   - **fastest:** a one-click link with the code built in, for example `http://192.168.1.20:8765/#code=482913`, also as a QR code for phones;
   - or the address plus the 6-digit **pairing code**: single use, valid for 5 minutes, renewed automatically.
4. They open the link (or open the address, type the code and click **Connect**).
5. **A popup appears on your screen:** *"192.168.x.x wants to control this computer"*.
   - Choose **Allow control** (Alt+C), **Allow view only** (Alt+V) or **Deny** (Esc).
   - No answer within 30 seconds means Deny.

While connected, **Ctrl+Alt+Shift+Q** disconnects everyone and invalidates every code. **Ctrl+C** stops sharing.

Sharing works on *Public* and *Private* networks. On a Public network anyone on the same Wi-Fi can open the page, but they still need the pairing code **and** your click on **Allow**. Some public or guest Wi-Fi blocks devices from reaching each other; then use a phone hotspot. Plain `http` is not encrypted, so only share on networks you trust (or enable [TLS](#deployment)).

### Over the internet

Don't open a port on your router. Use a VPN or an SSH tunnel so ScreenLink still looks local. See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md#reaching-a-friend-outside-your-network).

### Other commands

| Command | What it does |
|---|---|
| `serve` | Run the host (default) |
| `share` | Share on the LAN and print what to send |
| `monitors`, `windows` | List monitors and windows |
| `bench-local` | Capture + encode benchmark, no network |
| `client`, `bench` | Python client; 30 vs 60 FPS benchmark against a running host |

`python -m screenlink <command> -h` lists every flag.

## Using the web UI

The remote screen fills the window. A small floating toolbar at the top (bottom on phones) holds everything. A few seconds after you connect it slides out of the way so nothing covers the remote screen; move the pointer to the top edge, or tap the small handle (at the bottom on phones), to bring it back.

- **Status**: Live or Watching, current FPS and delay.
- **30 | 60** FPS and **Smooth / Balanced / Sharp** quality.
- **Control**: turns your mouse and keyboard on or off for the remote computer.
- **Keys**: opens the on-screen keyboard.
  - Every key, including F1–F12, Win and Menu.
  - Tap Ctrl / Shift / Alt / Win once to hold it for the next key, twice to lock it.
  - **Shortcuts** tab: 28 one-tap combos (Alt+Tab, Win+D, Win+R, Ctrl+Shift+Esc …) plus custom combos.
  - **Type text** tab: any text, including other languages and emoji.
- **Physical keyboard** works anywhere on the page. Browsers reserve a few combos (Win, Alt+Tab, Ctrl+W); press **Full screen** in Chrome or Edge to send those too. Ctrl+Alt+Del can't be sent by any app on Windows; use Ctrl+Shift+Esc for Task Manager.
- **More** opens dialogs only when you need them: windows and desktops, clipboard, files, macros and layouts, display settings, recordings, screenshot, performance overlay.
- **Disconnect** logs you out; **Stop** is the emergency stop.

View-only viewers see only the watch controls, and the server rejects everything else.

## Recordings

Open **More → Recordings** (controllers only).

- **Record on the host**: pick a name and quality (Low, Balanced, High, Ultra), then Start. Pause, resume, **Stop & save** or **Discard**. A red **Recording your screen** sign with a Stop button stays on top of the host's screen the whole time.
- **Record on this device**: records what you see in your own browser (WebM), without storing anything on the host.
- **Library**: search, sort (newest, oldest, longest, largest, name), rename, delete, and a storage meter.
- **Player**: play/pause, timeline, ±5 s, speed 0.25×–4×, full screen, download. Long recordings stream in chunks.
- **Export**: MP4 (H.264) if `ffmpeg` is on PATH, otherwise WebM (VP8) through OpenCV.

Recordings are stored in `~/.screenlink/recordings/` (see [PRIVACY.md](PRIVACY.md)). Old recordings are removed after `retention_days` (30), the total is capped at `max_total_mb` (10 GB), and recording refuses to start when the disk is nearly full. A recording interrupted by a crash is recovered on the next start.

## Configuration

Settings are applied in this order; later layers win:

defaults → config file (`-c config.yaml`) → `.env` → environment variables → command-line flags

- [`config.example.yaml`](config.example.yaml) documents every setting.
- [`.env.example`](.env.example) shows the environment form: `SCREENLINK_<SECTION>__<KEY>`, for example `SCREENLINK_STREAM__FPS=60`.
- Copy it to `.env` (git-ignored) to use it. Set `SCREENLINK_ENV_FILE` to read another file.

Commonly changed settings:

| Setting | Default | Meaning |
|---|---|---|
| `server.host` / `--host` | `127.0.0.1` | Bind address; `0.0.0.0` for the LAN (`share` does this) |
| `server.port` / `--port` | `8765` | |
| `server.token` / `--token` | random | Fixed access token (keep it secret, never commit it) |
| `stream.fps` / `--fps` | `30` | 30, 60 or 1–240 |
| `control.require_approval` | `true` | Allow / Deny popup for remote connections |
| `control.view_only` / `--view-only` | `false` | Nobody gets control |
| `control.panic_hotkey` | `ctrl+alt+shift+q` | Emergency stop |
| `recording.max_total_mb` | `10240` | Cap for all recordings |
| `recording.retention_days` | `30` | `0` keeps recordings forever |

Invalid values are rejected at startup with a clear message.

## Deployment

ScreenLink is meant to run on the computer being shared; there is no central server to deploy.

- **Encryption:** start with `--tls-cert cert.pem --tls-key key.pem` to serve HTTPS/WSS. Viewers then use `https://`.
- **Remote access:** reach the host through a VPN or `ssh -L 8765:127.0.0.1:8765 user@host`. Never port-forward.
- **Run at login:** use Task Scheduler (Windows), a LaunchAgent (macOS) or a systemd user service (Linux) running `python -m screenlink serve -c /path/config.yaml`. It must run in the user's desktop session to capture the screen.
- **Release builds:** `python -m build` produces a wheel and sdist. Tagged versions (`v*`) are published as GitHub Releases by CI.

## Architecture

```
capture thread ─► latest-frame slot ─► per-viewer encoder ─► WebSocket ─► browser (decode, draw, ACK)
                                    └► recorder (optional)
browser input ─► JSON command ─► schema + role check ─► input / window / file handlers
```

- One frame slot, not a queue, so a slow viewer drops frames instead of falling behind.
- The browser ACKs each frame after drawing it; at most 2 frames are in flight.
- Capture, encoding, input and window operations run on separate executors, so encoding never delays a click.
- Only changed rectangles are encoded, and a lag guard lowers quality, then scale, when the frame budget is exceeded.

Modules, protocols, REST endpoints and the recording format are covered in [ARCHITECTURE.md](ARCHITECTURE.md).

**Stack:** Python with asyncio and aiohttp; NumPy, Pillow and optional OpenCV/dxcam; Tkinter for host popups; a plain HTML, CSS and JavaScript web client with no framework or build step.

## Development

```bash
pip install -r requirements-dev.txt
python -m screenlink serve --capture-backend synthetic    # safe: streams a test pattern
```

| Check | Command |
|---|---|
| Tests (147) | `pytest -q` |
| Without the browser test | `pytest -q -m "not e2e"` |
| Lint and security rules | `ruff check screenlink tests` |
| Types | `mypy` |
| Dependency audit | `pip-audit -r requirements.txt` |
| Build | `python -m build` |

The suite covers pacing, coordinate mapping, command validation, authentication and authorization, the server end to end, recordings, and a browser test that drives real Chrome against a synthetic host. That test is skipped when Chrome isn't installed; set `CHROME_PATH` to choose a browser. CI runs everything on Linux, Windows and macOS (see [`.github/workflows`](.github/workflows)).

## Troubleshooting

| Problem | Try |
|---|---|
| Friend can't connect | The firewall prompt was declined: run `share --add-firewall-rule` and click **Yes**. On public/guest Wi-Fi that isolates devices, use a phone hotspot |
| Choppy or delayed | Choose **Smooth**, 30 FPS, or install `dxcam` and `opencv-python-headless` |
| Black screen (macOS) | Grant Screen Recording permission to your terminal, then restart it |
| Clicks land in the wrong place | Check display scaling; see the troubleshooting guide |
| No popup appeared | It may be behind other windows or on another monitor; the terminal also shows the request |

More in [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

## Security

- Remote connections need a token or a one-time pairing code, **and** the host's approval.
- View-only sessions can only watch; the server enforces it for every command and REST endpoint.
- The emergency stop disconnects everyone and revokes every pairing token.
- Strict security headers: CSP, frame denial, and a WebSocket Origin check.

Details: [SECURITY.md](SECURITY.md) (including how to report a vulnerability privately), [threat model](docs/THREAT_MODEL.md), [security audit](docs/SECURITY_AUDIT.md), [privacy](PRIVACY.md).

## Roadmap

Planned, in order of value: system audio, WebRTC for connections across NAT without a VPN, hardware H.264 encoding, built-in self-signed TLS, signed installers with a tray icon, and an accessibility pass. Reasoning and sizes are in [docs/AUDIT.md](docs/AUDIT.md#5-roadmap).

Known limits: no audio yet; Wayland is restricted by its security model; Ctrl+Alt+Del can't be injected on Windows; MP4 export needs ffmpeg.

## Contributing, support and license

- Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md).
- Questions and bugs: [SUPPORT.md](SUPPORT.md). Changes per release: [CHANGELOG.md](CHANGELOG.md).
- Licensed under the [MIT License](LICENSE).

## Terms, privacy and contact

- [Terms and Conditions](TERMS.md): only use ScreenLink on computers you own or have permission to access.
- [Privacy Policy](PRIVACY.md): no telemetry, no accounts; everything stays on your computer.
- [Security policy](SECURITY.md): how to report a vulnerability privately.

ScreenLink is created and maintained by **Chekuri Satyanarayana Raja Varma**.

- Email: [satyanarayanarajavarma@gmail.com](mailto:satyanarayanarajavarma@gmail.com)
- Phone: +91 79934 16574
