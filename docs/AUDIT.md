# Technical audit and roadmap

The audit covers ScreenLink as of the work leading to the 1.0.0 release (December 2026). Security findings are in [SECURITY_AUDIT.md](SECURITY_AUDIT.md); this document covers everything else.

## 1. What the project is

A self-hosted remote desktop. One Python process runs on the computer being shared (the **host**). It captures the screen, streams it to browsers over WebSocket, and injects the mouse and keyboard input they send back. There is no cloud component, account system or database, by design: it is a peer-to-peer tool like VNC, not a SaaS.

## 2. Technology inventory

| Area | Technology |
|------|-----------|
| Language | Python ≥ 3.10 (tested on 3.10–3.14); vanilla JavaScript (ES2020), HTML, CSS; no build step |
| Server | `aiohttp` (HTTP + WebSocket), asyncio plus thread pools |
| Capture | `dxcam` (Windows DXGI), `mss` (all OSes), synthetic test source |
| Image pipeline | NumPy (change detection), Pillow / libjpeg-turbo (JPEG/WebP/PNG), optional OpenCV (scaling, WebM export) |
| Input / windows | Win32 `SendInput` and user32/DWM via `ctypes`; `pynput`; `wmctrl`/`xdotool` (X11); AppleScript (macOS) |
| Host UI | Tkinter (approval popup, banner, recording sign) |
| Storage | Plain files under `~/.screenlink` (JSON, JSONL, MJPEG); no database needed |
| Config | Dataclasses; YAML/JSON file, `.env`, environment variables, CLI flags |
| Tests | pytest (unit, integration with a real aiohttp server, API, authorization, recording, browser end-to-end via the Chrome DevTools Protocol) |
| Tooling | ruff (lint + security rules), mypy, pip-audit, build; GitHub Actions |

## 3. Findings

| # | Area | Finding | Severity | Status |
|---|------|---------|----------|--------|
| A1 | Security | Authorization gaps for view-only sessions and REST (see SECURITY_AUDIT H1–H4, M1) | High | Fixed |
| A2 | Recording | Recordings were raw MJPEG: no list, player, delete, retention, pause or recovery; browsers can't play MJPEG | High (feature) | Rebuilt |
| A3 | Correctness | OpenCV patch path misaligned dirty rectangles (fractional source offset), visible as seams | Medium | Fixed (`warpAffine` with exact mapping; test) |
| A4 | Performance | OpenCV `INTER_AREA` at 0.75 scale took 34 ms (slower than Pillow) and broke the 60 FPS budget | Medium | Fixed: `INTER_LINEAR` for ≥ 50 %, ~5 ms |
| A5 | Performance | Pillow fallback used BILINEAR (29 ms at 75 %) | Low | BOX for downscaling (19 ms) |
| A6 | UX | The picture "zoomed" whenever the lag guard changed stream resolution | Medium | Fixed: fixed fit-to-window display size |
| A7 | UX | Keyboard input only worked while the canvas had focus; no on-screen keyboard; browser-reserved keys impossible to send | Medium | Page-wide capture, on-screen keyboard with sticky modifiers, 28 shortcuts |
| A8 | Reliability | Windows 11 Notepad dropped characters from large `SendInput` Unicode bursts | Low | Typed text is sent in paced batches |
| A9 | Code quality | 26 mypy errors (Optional misuse, untyped attributes), about 1,100 lint findings, unused imports | Low | 0 / 0 under the committed configuration |
| A10 | Config | No `.env` support or example; secrets guidance missing | Low | `.env` reader, `.env.example`, validation of every key |
| A11 | Project | No license file, contribution docs, CI, templates or changelog | Medium | All added |
| A12 | Docs | README out of date (old sidebar UI), no architecture or privacy docs | Low | Rewritten |

### Dependencies

All are current, and `pip-audit` is clean. `mss.mss()` is deprecated in mss 10, so the code uses `mss.MSS` with a fallback. The `opencv-python-headless` PyPI wheel has no H.264 encoder, so MP4 export uses `ffmpeg` when installed and OpenCV WebM otherwise.

### Tests

The suite went from 131 to 147 automated tests, and every fix above has a test. A browser end-to-end test (`tests/test_web_e2e.py`) drives real Chrome through the web UI against the synthetic host.

## 4. Deliberately out of scope

An earlier brief also described a hosted screen-recording SaaS: user accounts, teams, a recordings database, webcam and microphone recording, and S3/R2 storage. The project owner chose to keep ScreenLink a **self-hosted remote desktop**, so these were not built. They would add a database, a password store and cloud credentials to a tool whose security model depends on having none. Recording is included as a host-side feature: video only, stored locally.

## 5. Roadmap

Ordered by value, with rough size.

1. **Audio streaming** (system audio, opt-in). Medium; per-OS loopback capture (WASAPI, PulseAudio monitor, macOS needs a virtual device).
2. **WebRTC transport** with WebSocket signaling and STUN/TURN, so peers can connect across NAT without a VPN. Large. Keep the current WebSocket path as the LAN default and the fallback.
3. **H.264 hardware encoding** (NVENC/QSV/VideoToolbox via PyAV) for lower bandwidth at 1080p60. Large.
4. **Built-in TLS** with an auto-generated self-signed certificate and a fingerprint shown in the approval popup. Small.
5. **Signed desktop installers** (PyInstaller + MSIX/pkg/AppImage) with a tray icon. Medium.
6. **Multi-monitor picker in the toolbar** and per-viewer monitor selection. Small.
7. **Accessibility pass** (screen-reader labels for every control, high-contrast theme). Small.
