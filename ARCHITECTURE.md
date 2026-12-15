# Architecture

ScreenLink is a single Python process on the shared computer (the **host**) that serves a static web client. Browsers connect over one WebSocket for frames and commands, plus a few authenticated REST endpoints for downloads.

```
                       host computer                                      browser
┌──────────────────────────────────────────────────────────┐      ┌─────────────────────┐
│ capture thread  ──► FrameSlot (latest frame only)        │      │ app.js              │
│   dxcam / mss          │                                 │      │  decode (ImageBitmap)│
│                        ├─► per-client encoder (pool) ────┼─ WS ─┤  draw → ACK         │
│                        │     change detect, patches,     │binary│  input → JSON       │
│                        │     lag guard                   │      │  dialogs, player    │
│                        └─► SessionRecorder (optional)    │      └─────────────────────┘
│                                                          │
│ Session (per client) ◄─ JSON commands ── validate ─► Host.execute
│                                                  │       │
│   input thread (SendInput / pynput)  ◄───────────┤       │
│   window pool  (user32 / wmctrl / AppleScript) ◄─┤       │
│   files, clipboard, macros, layouts, recordings ◄┘       │
│                                                          │
│ HostUI (Tk thread): Allow/Deny popup, banner, REC sign   │
│ Server (aiohttp): /ws, /api/*, static files, security headers │
└──────────────────────────────────────────────────────────┘
```

## Modules

| Package | Responsibility |
|---------|---------------|
| `screenlink/config.py` | Dataclass config; layering defaults < file < `.env` < environment < CLI; validation |
| `screenlink/cli.py` | `serve`, `share`, `monitors`, `windows`, `bench-local`, `client`, `bench` |
| `screenlink/host.py` | `Host`: owns capture, executors and backends; command dispatcher (`_cmd_*`); approval; panic; recordings |
| `screenlink/host_ui.py` | Tkinter on its own thread, driven through a queue: approval popup, sharing banner, recording sign |
| `screenlink/capture/` | Grabbers, scaler (Pillow/OpenCV), encoder, change detection, pacer, telemetry, lag guard, pipeline, recorder |
| `screenlink/control/` | Input backends, window managers per OS, coordinate mapping, keys, command schema, files, clipboard, macros, layouts, safety |
| `screenlink/transport/` | `Server` (HTTP, WebSocket, REST, security headers), `Session` (per-client sender with ACK flow control), `Authenticator`, binary frame protocol |
| `screenlink/client/` | Web client (`web/index.html`, `style.css`, `app.js`); Python client and network benchmark |

## Key design decisions

1. **Latest frame only, never a queue.** `FrameSlot` holds one frame. Slow clients skip frames instead of building lag.
2. **ACK-based flow control.** At most `max_inflight` un-ACKed frames per client. The browser ACKs after *drawing*, so slow decoding also throttles.
3. **Monotonic pacing on a fixed grid** with spin-wait for the last 1.5 ms. Missed ticks are skipped, never bursted.
4. **Separate executors** for capture, encoding, ordered input and window operations, so heavy encoding never delays a click.
5. **Change detection on raw BGRA** (`uint32` compare, about 1 ms per 1920×1200). Only changed rectangles are converted, scaled and encoded.
6. **Lag guard** lowers JPEG quality, then scale, when `encode + send + in-flight wait` exceeds 85 % of the frame budget.
7. **Normalized coordinates (0–1)** from the client, mapped to physical pixels on the host (per-monitor DPI aware).
8. **Security by layering:** loopback default → token or pairing code → host approval popup → role allowlist → per-command schema validation.
9. **Files instead of a database.** Recordings are folders with `meta.json` and an append-only `index.jsonl`, so a crash still leaves a playable recording. Nothing needs migrations, and the user can delete everything with one folder.

## Protocols

**Binary frame** (server → client): a 40-byte big-endian header `!4sBBHIdffHHHHHH`, then an image.
- Header fields: magic `SLF1`, version, format, flags (`KEY`=1, `PATCH`=2), seq, timestamp, capture/encode ms, patch x/y/w/h, full w/h.
- The image is JPEG, WebP or PNG.

**JSON messages:** `{"type": "...", "id": n, ...fields}`. Every request gets `{"type":"result","id":n,"ok":bool,"data"|"error"}`. Pushes: `hello`, `settings`, `metrics`, `safety`, `cursor`, `lag_guard`, `clipboard`, `file.chunk`, `file.done`, `recording`, `record.export`, `approval`. The full command list with field types is in `screenlink/control/commands.py` (`SCHEMA`).

**REST:**

| Endpoint | Auth | Purpose |
|----------|------|---------|
| `GET /api/health` | none | `{ok, auth, pairing, panicked}` |
| `POST /api/pair` | rate-limited | pairing code → token |
| `POST /api/logout` | token | revoke this token and close its sessions |
| `POST /api/panic` | token (loopback: none) | emergency stop |
| `POST /api/resume` | loopback + token | clear the panic |
| `GET /api/metrics` | approved connection | telemetry |
| `GET /api/snapshot`, `/api/snapshots/{name}` | controller | screenshots |
| `GET /api/files/download?path=` | controller | file transfer download |
| `GET /api/recordings/{id}/{video,index,export.mp4,export.webm}` | controller | recordings; supports HTTP Range |

## Recording format

`~/.screenlink/recordings/<YYYYMMDD-HHMMSS-xxxxxx>/`:

- `meta.json`: name, status (`recording`, `paused`, `complete`, `recovered`, `stopped (disk full)` …), created, duration, frames, width, height, quality, fps.
- `video.mjpeg`: JPEG frames appended back to back.
- `index.jsonl`: `{"o": offset, "n": length, "t": seconds}` per frame. Variable frame rate: a frame is stored only when the screen changed. Paused time is excluded.
- `events.jsonl`: per-frame capture/encode timings, input and settings events (for diagnosing lag).
- `export.mp4` (ffmpeg, H.264) or `export.webm` (OpenCV, VP8): optional, built on request.

The browser player fetches `index`, then reads frames with HTTP Range requests about 60 frames at a time, so long recordings play without a full download.
