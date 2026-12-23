# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.0.1] - 2026-12-23

### Added

- **Windows installer: `ScreenLink-Setup.exe`.** Installs ScreenLink with Start-menu shortcuts (including a *view only* one), an optional desktop shortcut and an entry in *Installed apps* for uninstalling. It installs for your account without an administrator prompt (you can choose all users instead), closes a running ScreenLink before upgrading, and keeps your settings and recordings in `%USERPROFILE%\.screenlink` when you uninstall. The single-file `ScreenLink.exe` is still attached for those who prefer no installation.

## [1.0.0] - 2026-12-22

The first public release. It includes everything below; earlier internal builds (numbered 1.0.0 and 1.1.0 during development) were never published.

### Added

- **About 40 % faster encoding for 60 FPS.** JPEG frames go straight from the captured buffer through OpenCV's libjpeg-turbo instead of a Pillow round trip: 7 ms instead of 12 ms for a 1920×1200 frame, with the same size and quality. On the reference laptop, Balanced and Sharp (native resolution) now sustain 60 FPS (Balanced reached 45 before). Recordings use the same path.
- **Host home window.** Shows the **IP address** (large), port, full address and network (name and Private/Public), with **Copy IP**, **Copy address** and **Copy link**, the QR code, the pairing code, who is connected with which rights, and **Stop sharing** / **Resume sharing**. It minimizes itself during a session and follows network changes: a new IP address, another Wi-Fi, or a disconnect.
- **Touch gestures on phones and tablets:** tap = click (double-tap = double-click), long-press = right-click, one-finger drag = drag, two-finger drag = scroll, pinch = zoom and pan with **Reset zoom**. View-only viewers can zoom and pan too.
- **One-click connect link.** `share` prints a link with the pairing code in its `#fragment` (for example `http://192.168.1.20:8765/#code=482913`): opening it connects straight away, with no code to type. The host still clicks **Allow**.
- **Share window on the host** with that link, a **Copy link** button, a **QR code** for phones and the current code. It hides itself while someone is connected and updates after every connection.
- **Sharing works on Public Wi-Fi.** On a *Public* network, `share` asks once (the normal Windows Yes/No prompt) to open its port for Private and Public networks (rule `ScreenLink-TCP-<port>`). `--add-firewall-rule` does the same on any network, `--no-firewall-rule` leaves the firewall alone, and the terminal warns when Windows blocks all incoming connections.
- **Resume after an emergency stop.** After **Stop** or Ctrl+Alt+Shift+Q, a **Sharing stopped** popup offers **Resume sharing** (Enter in the ScreenLink window works too) and issues a fresh code. While stopped, pairing doesn't use up the code and the viewer is told why it can't connect.
- New pairing codes stand out in the ScreenLink window, and its title bar shows the current code.
- **Windows app: `ScreenLink.exe`.** A single-file program attached to the GitHub release; no Python needed. Double-click it to share your screen on the same Wi-Fi: it shows the address and pairing code to send, and asks you to Allow each connection.
- **Terms and Conditions** ([TERMS.md](TERMS.md)) and developer contact details in the Privacy Policy, README, Support and Security pages, the landing page, the connect screen and `screenlink --about`.
- **Toolbar hides itself after you connect.** The remote screen gets the whole window; move the pointer to the top edge (or tap the handle at the bottom on phones) to bring the toolbar back.
- **Allow / Deny popup** on the host for every remote connection. You can allow control, allow view only, or deny; Alt+C, Alt+V and Esc work as shortcuts. No answer within 30 seconds denies.
- **Recordings library**:
  - four quality presets, pause/resume, discard, and a time limit;
  - search, sort, rename and delete;
  - storage usage display;
  - crash recovery, and export to MP4 (ffmpeg) or WebM (OpenCV);
  - a built-in **player** with timeline, speed control, ±5 s skip, full screen and download, streamed with HTTP Range requests.
- **Record what I see to this device**: records in the browser (WebM) without involving the host.
- **On-screen keyboard** with every key, sticky and lockable modifiers, auto-repeat and 28 one-tap shortcuts. Physical keys now work anywhere on the page.
- `share` command and `share-lan.bat` for same-Wi-Fi sharing. They show the LAN address and a rotating pairing code, check the firewall profile, and offer `--add-firewall-rule`.
- `.env` support with `.env.example`; a `recording:` config section; `--banner` and `--no-approval` flags.
- Open-source project files: LICENSE (MIT), CONTRIBUTING, CODE_OF_CONDUCT, SECURITY, PRIVACY, SUPPORT, ARCHITECTURE, threat model, audits, issue and PR templates, CI, CodeQL, secret scanning, and a GitHub Pages landing page.
- A browser end-to-end test that drives real Chrome against a synthetic host.
- Core features:
  - 30/60/custom FPS streaming with monotonic pacing, ACK flow control and stale-frame dropping;
  - multi-monitor and region capture, change detection with dirty-rectangle patches, and a lag guard;
  - full mouse and keyboard control;
  - window management (focus, move, resize, snap, tile, workspaces), clipboard sync, file transfer, macros and layouts;
  - snapshots and session recording, a telemetry HUD and benchmarks;
  - token and pairing-code authentication, a panic hotkey, and view-only mode.

### Changed

- A new full-screen web UI with no sidebar: a floating toolbar, with dialogs that open only when needed. It is responsive and keeps the toolbar at the bottom on phones.
- The remote picture keeps a fixed size when the stream resolution adapts, so it no longer appears to zoom.
- OpenCV scaling uses `INTER_LINEAR` (about 5 ms instead of 28 ms at 75 %), and the Pillow fallback uses BOX (19 ms instead of 29 ms). All presets sustain 60 FPS on the reference laptop.
- The sharing banner is off by default (`--banner` turns it on).
- Typed text is sent in paced batches, so apps like Windows 11 Notepad no longer drop characters.

### Security

Found and fixed before release; see [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md).

- View-only sessions can now only watch. File transfer, clipboard, recordings, macros, settings and the window list need control (H1).
- REST endpoints need a live, host-approved connection. Screenshots, file downloads and recordings also need the controller role (H2, H3).
- The emergency stop revokes every pairing token (H4). The new `POST /api/logout` endpoint revokes a single token, and **Disconnect** calls it (M1).
- Recordings: disk-space guard, size cap, retention cleanup, and an always-visible **Recording your screen** sign on the host (M2).
- The master token no longer bypasses the host's approval on REST. `/api/snapshot`, `/api/files/download`, `/api/recordings/...` and `/api/metrics` need a live connection the host allowed, and the controller role where it applies (#10).
- `POST /api/logout` now also disconnects every open session that used the token, with close code 4005 (#7).
- Limits on resources: the rate limiter's memory is capped, uploads are capped by `files.max_concurrent_uploads` and `files.max_uploads_per_session`, and WebSockets that haven't authenticated yet count against `max_clients` (#8).
- Download file names are made safe in the `Content-Disposition` header, and the exact name is sent percent-encoded in `filename*` (#9).

### Fixed

- At exactly 33 % or 25 % scale, on screens whose size isn't divisible by 3 or 4, frames came out one pixel larger than announced.
- Dirty-rectangle patches were misaligned on the OpenCV path.
- Same-machine connections briefly showed "Waiting for Allow".
- All mypy errors and lint findings are resolved.
- Two uploads with the same name running at once no longer overwrite each other. The second one is saved as `name (1).ext` (#12).
- The test helper for WebSocket messages made one logout test fail on every Python 3.10 run; the server itself was already correct.
- **The picture froze when Windows refused fast (DXGI) capture**, for example during a UAC prompt or on the lock screen. It now falls back to GDI capture frame by frame and switches back to DXGI by itself (retried every 2 s).
- **On Python 3.10 an emergency stop or Discard could fail to stop a recording.** `asyncio.wait_for` on 3.10 can swallow a cancellation that races with a new frame arriving; the recorder now also stops on an explicit flag.

[Unreleased]: https://github.com/chsrajavarma8/screenlink/compare/v1.0.1...HEAD
[1.0.1]: https://github.com/chsrajavarma8/screenlink/releases/tag/v1.0.1
[1.0.0]: https://github.com/chsrajavarma8/screenlink/releases/tag/v1.0.0
