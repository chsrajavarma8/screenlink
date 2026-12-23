# ScreenLink

**A self-hosted remote desktop in your browser.** Start ScreenLink on your computer and send one link to the person you trust. They open it on a phone, tablet or computer on the same Wi-Fi and see your screen live at up to 60 FPS. After you click **Allow**, they can use your mouse and keyboard. No account, no cloud, nothing to install on their side.

[![CI](https://github.com/chsrajavarma8/screenlink/actions/workflows/ci.yml/badge.svg)](https://github.com/chsrajavarma8/screenlink/actions/workflows/ci.yml)
[![Security](https://github.com/chsrajavarma8/screenlink/actions/workflows/security.yml/badge.svg)](https://github.com/chsrajavarma8/screenlink/actions/workflows/security.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
[![Latest release](https://img.shields.io/github/v/release/chsrajavarma8/screenlink)](https://github.com/chsrajavarma8/screenlink/releases/latest)

![The ScreenLink viewer: the remote screen fills the window, with a floating toolbar](site/img/stream.webp)

> Only use ScreenLink on computers you own or have permission to access. The host always sees who connects and can stop everything instantly.

## Contents

1. [The idea](#the-idea)
2. [Features](#features)
3. [Screenshots](#screenshots)
4. [Platforms and requirements](#platforms-and-requirements)
5. [Windows: ScreenLink.exe](#windows-screenlinkexe)
6. [Install from source (Windows, macOS, Linux)](#install-from-source-windows-macos-linux)
7. [Start sharing](#start-sharing)
8. [Find your IP address](#find-your-ip-address)
9. [Connect from another device](#connect-from-another-device)
10. [Using the viewer on a phone or tablet](#using-the-viewer-on-a-phone-or-tablet)
11. [Remote control](#remote-control)
12. [Streaming quality and speed](#streaming-quality-and-speed)
13. [Recordings](#recordings)
14. [Security and privacy](#security-and-privacy)
15. [Firewall](#firewall)
16. [Troubleshooting](#troubleshooting)
17. [Configuration](#configuration)
18. [Build and development](#build-and-development)
19. [Known limitations](#known-limitations)
20. [License, terms and contact](#license-terms-and-contact)

## The idea

ScreenLink is a remote desktop that you run yourself:

- **Self-hosted.** One program runs on the computer being shared. Viewers only need a web browser.
- **Local first.** It is built for the same Wi-Fi or LAN. It never opens itself to the internet.
- **Consent first.** Every connection needs a single-use pairing code **and** your click on **Allow**. You choose control or view only, and you can stop everything with one click.
- **Private.** No accounts, no telemetry, no servers of ours: nothing leaves your network.

## Features

- **Fast streaming.** 30 or 60 FPS (or any value 1–240). Only the changed parts of the screen are sent, and identical frames are skipped. Quality adapts automatically when the network or computer is busy. A slow viewer drops frames instead of lagging behind.
- **Up to native resolution.** Choose **Sharp** for full resolution with crisp text, or a smaller size for speed (100 %, 75 %, 50 %, 33 %, 25 % or a custom size).
- **One-click connect.** A link with the pairing code built in, a **QR code** for phones, and **Copy IP / Copy address / Copy link** buttons in the host window.
- **Full remote control.** Mouse, double-click, right-click, scroll, drag, every key and shortcut, and an on-screen keyboard with sticky modifiers and 28 one-tap shortcuts.
- **Made for phones too.** Tap to click, long-press to right-click, two-finger scroll, pinch to zoom, drag to pan. The toolbar hides itself while you work.
- **Window management.** List, focus, snap, tile, move between monitors, switch virtual desktops.
- **Files and clipboard.** Drag-and-drop file transfer with SHA-256 checks; clipboard sync in the direction you choose.
- **Recordings.** Four quality presets, pause/resume, a library with search, rename and delete, a built-in player, and export to MP4 or WebM.
- **Macros and layouts.** Record and replay steps; save and restore window arrangements.
- **Safety built in.** Allow / Deny popup, server-enforced view-only mode, a visible recording sign, an emergency stop with **Resume sharing**, and an emergency hotkey.

## Screenshots

| Connect | Recordings | On a phone |
|---|---|---|
| ![Connect screen](site/img/connect.webp) | ![Recordings dialog](site/img/recordings.webp) | ![Phone with keyboard](site/img/mobile-keyboard.webp) |

All screenshots use the built-in synthetic test screen.

## Platforms and requirements

| | |
|---|---|
| **Host** (the shared computer) | Windows 10 or 11 (best supported, with a ready-made `ScreenLink.exe`); macOS 12+ or Linux with X11 from source, with Python 3.10 or newer |
| **Viewer** | Any recent Chrome, Edge, Firefox or Safari on Windows, macOS, Linux, Android, iPhone or iPad. Nothing to install |
| **Network** | Both devices on the same Wi-Fi or LAN |
| **Optional, from source** | `dxcam` (Windows, much faster capture) and `opencv-python-headless` (faster scaling and JPEG encoding, WebM export). Both are included in `ScreenLink.exe`. `ffmpeg` on PATH for MP4 export |

Per-OS details (macOS permissions, Linux packages, Wayland limits): [docs/PLATFORMS.md](docs/PLATFORMS.md).

## Windows: ScreenLink.exe

No Python needed.

1. Download **`ScreenLink-Setup.exe`** (installer) or **`ScreenLink.exe`** (single file, nothing to install) from the [latest release](https://github.com/chsrajavarma8/screenlink/releases/latest).
2. Run it. If Windows SmartScreen warns about an unknown publisher, click **More info → Run anyway**. The program is open source but not code-signed. The installer adds ScreenLink to the Start menu (with a *view only* shortcut), optionally to the desktop, and to *Installed apps* for uninstalling; it needs no administrator rights. Uninstalling keeps your settings and recordings in `%USERPROFILE%\.screenlink`.
3. The **ScreenLink window** opens with your IP address, a one-click link and a QR code (see [Start sharing](#start-sharing)). A console window shows the same information and a log.
4. To stop, close the console window.

`ScreenLink.exe` accepts the same commands and options as the Python version, for example `ScreenLink.exe share --view-only`, `ScreenLink.exe serve` (this computer only), `ScreenLink.exe about` or `ScreenLink.exe --help`. Each release lists checksums in `SHA256SUMS.txt`.

## Install from source (Windows, macOS, Linux)

```bash
git clone https://github.com/chsrajavarma8/screenlink.git
cd screenlink
python -m venv .venv
# Windows: .venv\Scripts\activate        macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

Or install it as a package that provides the `screenlink` command: `pip install .` (or `pip install ".[fast]"` for the optional accelerators).

On Windows you can skip activating the environment and run `.venv\Scripts\python -m screenlink …` directly, or double-click **`share-lan.bat`**.

## Start sharing

| What you want | Command |
|---|---|
| Share with a device on the same Wi-Fi | `python -m screenlink share` (or double-click `ScreenLink.exe` / `share-lan.bat`) |
| Let them only watch | `python -m screenlink share --view-only` |
| Smoother motion | `python -m screenlink share --fps 60` |
| Try it on this computer only | `python -m screenlink serve`, then open the printed `http://127.0.0.1:8765/#token=…` link |
| Everything else | `python -m screenlink --help`, `python -m screenlink share --help` |

When sharing starts, the **ScreenLink window** opens on your screen:

- **IP ADDRESS, PORT, ADDRESS** of this computer, with **Copy IP** and **Copy address**;
- **NETWORK**: the Wi-Fi name and whether Windows treats it as Private or Public;
- a **one-click link** with **Copy link**, a **QR code**, and the 6-digit **pairing code**;
- who is **CONNECTED** and with which rights;
- **Stop sharing** / **Resume sharing**, and **Hide**.

The window minimizes itself while someone is connected, so it never covers what you share. It comes back when they leave. If your Wi-Fi changes (another network, a new address, a cable unplugged), the window and the terminal update automatically.

## Find your IP address

You don't need to look it up: it's the big **IP ADDRESS** in the ScreenLink window, and it's printed in the terminal (for example `192.168.0.105`). ScreenLink picks the address of the network adapter that actually carries your traffic and lists other adapters (VPN, virtual machines) separately as "other addresses".

To check it yourself: on Windows run `ipconfig` and look for **IPv4 Address** under your Wi-Fi or Ethernet adapter; on macOS, System Settings → Wi-Fi → Details; on Linux, `ip -4 addr`.

## Connect from another device

The other device must be on the **same Wi-Fi or LAN**.

1. **Fastest:** send them the one-click link (**Copy link**), or let them scan the **QR code** with their phone camera. It opens and connects straight away. The pairing code is built into the link, so there is nothing to type.
2. **Or:** they open the address (for example `http://192.168.0.105:8765`) in a browser and type the 6-digit pairing code.
3. **On your screen** a popup asks: *"192.168.x.x wants to control this computer"*. Choose **Allow control** (Alt+C), **Allow view only** (Alt+V) or **Deny** (Esc). No answer within 30 seconds means Deny.

Each code works **once** and expires after **5 minutes**. A new one appears automatically after each connection, in the window, its title and the terminal. Always send the newest one.

**Stop sharing** (or **Ctrl+Alt+Shift+Q** anywhere) disconnects everyone at once. Nobody can connect again until you click **Resume sharing** (or press Enter in the ScreenLink console), which gives you a fresh code.

## Using the viewer on a phone or tablet

The remote screen fills the display in portrait or landscape. The toolbar slides away a few seconds after you connect; tap the small handle at the bottom to bring it back.

| Gesture | Does |
|---|---|
| Tap | Left click (tap twice quickly for a double-click) |
| Long-press | Right click (with a short vibration where supported) |
| Drag with one finger | Left-button drag: select text, move windows |
| Two-finger drag | Scroll |
| Pinch | Zoom in to see small text, then move the picture with two fingers. **Reset zoom** shows the whole screen again |

**Keys** opens the on-screen keyboard with every key, including Ctrl, Alt, Shift, Win, Esc and F1–F12. Tap a modifier once to hold it for the next key, twice to lock it. The **Shortcuts** tab has 28 one-tap combos (Alt+Tab, Win+D, Ctrl+Shift+Esc …), and **Type text** sends whole sentences, including other languages and emoji.

View-only viewers can still pinch to zoom and pan; they just can't send input.

## Remote control

On a computer the viewer works like a local screen:

- mouse move, left/middle/right click, double-click, scroll wheel, drag;
- the physical keyboard works anywhere on the page, with every shortcut. Browsers keep a few combos for themselves (Win, Alt+Tab, Ctrl+W): press **Full screen** in Chrome or Edge to send those too. Ctrl+Alt+Del can't be sent by any app on Windows; use Ctrl+Shift+Esc for Task Manager;
- **Control** in the toolbar turns your input on or off; **More → Lock remote input** makes the session view-only;
- keys are released automatically when the window loses focus or the connection drops, so nothing stays stuck. **Release stuck keys** on the keyboard panel forces it.

The toolbar's **More** menu has windows and desktops, clipboard, files, macros and layouts, display settings, recordings, screenshot and a performance overlay. **Disconnect** logs you out; the red **Stop** is the emergency stop for everyone.

## Streaming quality and speed

Pick in the toolbar, any time:

| Choice | Resolution | Best for |
|---|---|---|
| **Smooth** | 50 %, JPEG q55 | Wi-Fi, phones, lots of motion |
| **Balanced** (default) | 75 %, JPEG q72 | Most use |
| **Sharp** | 100 % (native), JPEG q90 with full-colour text | Reading small text, wired or fast Wi-Fi |

**30 | 60** sets the frame rate. **More → Display settings** offers exact resolution (up to native, or a custom size), image quality, format (JPEG, WebP, PNG), which monitor, "send only changed areas", and "lower quality automatically when lagging".

Measured on a 1920×1200 Windows laptop with the included accelerators (`python -m screenlink bench-local`):

| Preset | 60 FPS reached | Capture | Encode (avg) |
|---|---|---|---|
| Smooth | 60 | 2.2 ms | 4.9 ms |
| Balanced | 60 | 2.4 ms | 9.3 ms |
| Sharp (native) | 60 | 2.1 ms | 10.0 ms |

Run the same benchmark on your own computer to see what it can sustain. 2K and 4K screens stream at native resolution, but each frame costs roughly 2–4× more to encode and send; use **Balanced** or 30 FPS there if the picture stutters. Real-world speed also depends on your Wi-Fi.

## Recordings

Open **More → Recordings** (controllers only).

- **Record on the host:** pick a name and quality (Low, Balanced, High, Ultra), then Start. Pause, resume, **Stop & save** or **Discard**. A red **Recording your screen** sign with a Stop button stays on top of the host's screen the whole time.
- **Record on this device:** records what you see in your own browser (WebM), without storing anything on the host.
- **Library:** search, sort (newest, oldest, longest, largest, name), rename, delete, and a storage meter.
- **Player:** play/pause, timeline, ±5 s, speed 0.5×–4×, full screen, download.
- **Export:** MP4 (H.264) if `ffmpeg` is on PATH, otherwise WebM (VP8) through OpenCV.

Recordings are stored in `~/.screenlink/recordings/`. Old recordings are removed after `retention_days` (30), the total is capped at `max_total_mb` (10 GB), and recording refuses to start when the disk is nearly full. A recording interrupted by a crash is recovered on the next start.

## Security and privacy

- **Two locks on every connection:** a single-use, 5-minute pairing code (or the long access token) **and** your click on **Allow**.
- **Rights enforced by the server:** view-only sessions can only watch. Input, files, clipboard, recordings, macros, settings and the window list are refused for them on every message and REST endpoint.
- **Disconnect revokes the session**, and **Stop sharing** disconnects everyone, stops recording and revokes every session token.
- **Rate limiting** on codes and tokens, strict security headers (CSP, frame denial) and a WebSocket Origin check.
- **Nothing sensitive in logs:** the one-click link and the local link carry the code or token in the `#fragment`, which browsers never send to the server.
- **No telemetry, no accounts, no internet access.** Recordings, screenshots and files stay on your computer.

Details: [SECURITY.md](SECURITY.md) (report a vulnerability privately), [Privacy Policy](PRIVACY.md), [threat model](docs/THREAT_MODEL.md), [security audit](docs/SECURITY_AUDIT.md).

## Firewall

ScreenLink listens on TCP port **8765** (change it with `--port`).

- **Windows, Public network:** `share` asks **once** through the normal Windows Yes/No prompt to add the inbound rule `ScreenLink-TCP-8765` for Private and Public networks. Nothing changes without your click. `--no-firewall-rule` skips this.
- **Windows, Private network:** if Windows shows its own "allow access" popup, click **Allow**. `share --add-firewall-rule` adds the rule on any network.
- **Remove the rule:** Windows Defender Firewall → Advanced settings → Inbound Rules, or `netsh advfirewall firewall delete rule name=ScreenLink-TCP-8765` in an Administrator terminal.
- **macOS / Linux:** allow incoming connections for Python when asked, or open the port in `ufw`/`firewalld`.

On a Public network anyone on the same Wi-Fi can open the page, but they still need the code and your **Allow**. Plain `http` is not encrypted: only share on networks you trust, or use [TLS](#advanced-encryption-remote-access-and-run-at-login).

## Troubleshooting

| Problem | Try |
|---|---|
| The other device can't open the page | Same Wi-Fi? Click **Yes** when ScreenLink asks about the firewall (or run `share --add-firewall-rule`). Public and guest Wi-Fi often blocks devices from reaching each other: use your home Wi-Fi or a phone hotspot |
| "Wrong or expired code" | Codes work once and last 5 minutes. Send the newest code or link from the ScreenLink window |
| "Sharing was stopped" | The emergency stop is on. Click **Resume sharing** in the ScreenLink window, then send the new code |
| No Allow popup appeared | It may be behind other windows or on another monitor; the terminal shows the request too |
| Choppy or delayed picture | Choose **Smooth** or 30 FPS; move closer to the router; on a source install add `dxcam` and `opencv-python-headless` |
| `ModuleNotFoundError: No module named 'aiohttp'` | You ran a Python without the dependencies: use `.venv\Scripts\python -m screenlink share` (or `pip install -r requirements.txt`), or `ScreenLink.exe` |
| Black screen (macOS) | Grant Screen Recording permission to your terminal, then restart it |
| Clicks land in the wrong place | Check display scaling; see the troubleshooting guide |
| The IP address changed | The window and terminal update by themselves; send the new link |

More in [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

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

## Advanced: encryption, remote access and run at login

ScreenLink is meant to run on the computer being shared; there is no central server to deploy.

- **Encryption:** start with `--tls-cert cert.pem --tls-key key.pem` to serve HTTPS/WSS. Viewers then use `https://`.
- **Remote access:** reach the host through a VPN or `ssh -L 8765:127.0.0.1:8765 user@host`. Never port-forward.
- **Run at login:** use Task Scheduler (Windows), a LaunchAgent (macOS) or a systemd user service (Linux) running `python -m screenlink serve -c /path/config.yaml`. It must run in the user's desktop session to capture the screen.

## How it works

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

## Build and development

```bash
pip install -r requirements-dev.txt
python -m screenlink serve --capture-backend synthetic    # safe: streams a test pattern, not your screen
```

| Task | Command |
|---|---|
| All tests | `pytest -q` |
| Without the browser test | `pytest -q -m "not e2e"` |
| Lint and security rules | `ruff check screenlink tests packaging` |
| Types | `mypy` |
| Dependency audit | `pip-audit -r requirements.txt` |
| Python package (wheel + sdist) | `python -m build` |
| Windows `ScreenLink.exe` and `ScreenLink-Setup.exe` | `pip install pyinstaller` then `python packaging/build_exe.py --installer` (needs [Inno Setup 6](https://jrsoftware.org/isinfo.php) for the installer; see [CONTRIBUTING.md](CONTRIBUTING.md#building-the-windows-app)) |
| Speed on this computer | `python -m screenlink bench-local --fps 30 60` |

The tests cover pacing, encoding, coordinate mapping, command validation, authentication and authorization, pairing, emergency stop and resume, the server end to end, recordings, and a browser test that drives real Chrome (mouse, touch gestures, keyboard, toolbar, recordings, one-click link) against a synthetic host. That test is skipped when Chrome isn't installed; set `CHROME_PATH` to choose a browser. CI runs everything on Linux, Windows and macOS, builds `ScreenLink.exe`, and publishes tagged versions (`v*`) as GitHub Releases.

## Known limitations

- **No audio.** Only the picture is shared.
- **Same network by design.** For access from outside, use a VPN or an SSH tunnel; never forward a router port.
- **Plain HTTP by default.** Use `--tls-cert/--tls-key` on networks you don't fully trust.
- **Very high resolutions** (4K at 60 FPS) depend on the host's CPU and the Wi-Fi; JPEG frames are encoded on the CPU (no hardware H.264 yet).
- **Wayland** on Linux restricts capture and input; use an X11 session. macOS needs Screen Recording and Accessibility permissions.
- **Windows secure screens** (UAC prompts, the lock screen) can't be captured or controlled, and Ctrl+Alt+Del can't be injected.
- **Phones:** tested with Chrome's touch emulation in the automated browser test; real-device behaviour can differ slightly between Android and iOS browsers.
- `ScreenLink.exe` is not code-signed, so SmartScreen warns on first run.

## License, terms and contact

- Licensed under the [MIT License](LICENSE). Contributions welcome: [CONTRIBUTING.md](CONTRIBUTING.md), [Code of Conduct](CODE_OF_CONDUCT.md).
- [Terms and Conditions](TERMS.md): only use ScreenLink on computers you own or have permission to access.
- [Privacy Policy](PRIVACY.md): no telemetry, no accounts; everything stays on your computer.
- Help: [SUPPORT.md](SUPPORT.md). Changes per release: [CHANGELOG.md](CHANGELOG.md).

ScreenLink is created and maintained by **Chekuri Satyanarayana Raja Varma**.

- Email: [satyanarayanarajavarma@gmail.com](mailto:satyanarayanarajavarma@gmail.com)
- Phone: +91 79934 16574
- GitHub: [github.com/chsrajavarma8/screenlink](https://github.com/chsrajavarma8/screenlink)
