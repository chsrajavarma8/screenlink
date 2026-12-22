# Troubleshooting: lag, stutter, input delay, CPU and bandwidth

Start with the HUD (**HUD** button). It shows where the time goes.

| HUD symptom | likely cause | fix |
|---|---|---|
| `capture` > 10 ms (Windows) | GDI capture via mss | `pip install dxcam` (auto-used), or `--capture-backend dxcam` |
| `encode` > ~60 % of budget | CPU-bound scaling/encoding | scale 50 % (fast path), install `opencv-python-headless`, JPEG not WebP, lower quality |
| `rtt(ack)` ≫ ping | network or client decode is the bottleneck | lower quality/scale, `ultra-low-latency`, wired link; check `decode` |
| `decode` > 10 ms | slow client (old phone or tablet, software decode) | lower scale; WebP/PNG decode slower than JPEG |
| `drawn` FPS < server FPS, client drops rising | browser can't keep up | close other tabs, disable browser extensions, lower scale |
| frame age p95 ≫ avg | spikes (Wi-Fi power save, GC, host load) | see the *Stutter* section |
| `dropped` (server) high but age low | expected: stale frames skipped to stay current | nothing; that is the design |
| `inflight` stuck at `max_inflight` | client not ACKing fast enough | as for high RTT; `max_inflight: 1` minimises latency, 3 maximises FPS |

## High latency (everything feels behind)

1. **Never trade latency for FPS.** `max_inflight: 1` gives the lowest latency. Raise it to 2–3 only if FPS on a high-RTT link is too low.
2. Keep **Auto-Q** on. It reacts within about half a second when encode plus send exceeds the budget.
3. **Wi-Fi:** use 5 GHz, keep line of sight, and turn off adapter power saving (Windows: Device Manager → adapter → *Power Management*, plus *Advanced → Roaming Aggressiveness: Lowest*). Ethernet beats any Wi-Fi.
4. Don't route through a VPN hop far away. Use an SSH tunnel (`ssh -L 8765:127.0.0.1:8765 host`) or TLS on the LAN instead.
5. A browser tab in the background is throttled. Keep the viewer visible; the app releases keys when the tab is hidden.

## Stutter or uneven motion

- Look at `encode_ms_p95` in `bench-local`. If p95 is close to the budget, occasional frames miss their tick. Leave **≥ 20 %** headroom: at 60 FPS that means encode p95 ≤ 13 ms.
- On laptops: plug in and use a high-performance power plan. CPU frequency scaling causes periodic 2× slowdowns.
- At 60 FPS on a busy host, 30 FPS at higher quality often *looks* smoother than an unstable 60.
- Make sure the host display's refresh rate is ≥ the target FPS. DXGI only produces new frames when the desktop updates.
- Windows timer resolution: the pacer spins for the last 1.5 ms, so pacing is fine even at the default 15.6 ms timer. Unusual hosts show it as `pacer_missed_ticks` growing in `/api/metrics`.
- The 2-second key frame (`keyframe_interval_s`) causes a periodic size bump. Raise the interval to 5–10 s on bandwidth-limited links.

## Input delay or clicks in the wrong place

- **Wrong position on scaled displays (125 % / 150 %):** the host must be DPI-aware. ScreenLink sets per-monitor DPI awareness at startup. If you embed it, call `screenlink.platform_utils.enable_dpi_awareness()` *before* any capture or window call.
- **Clicks offset on multi-monitor:** coordinates are relative to the *streamed* monitor or region. If you changed monitor in the toolbar, the mapping follows automatically. Check `/api/metrics` → `stream.area`.
- **Input does nothing on some windows (Windows):** that window runs elevated (Task Manager, installers). Windows blocks injection from non-elevated processes (UIPI), so run ScreenLink as Administrator. UAC prompts and the lock screen (the secure desktop) can never be controlled.
- **Ctrl+Alt+Del** cannot be injected on Windows (Secure Attention Sequence).
- **Keys typed wrong on non-US layouts:** physical keys are mapped through the host's layout. For arbitrary text, use **Keys → Type text** (Unicode injection).
- **Browser eats shortcuts** (Ctrl+W, Alt+Tab, Win): use **Fullscreen**; Chromium's Keyboard Lock then forwards them. Or use the Keys tab buttons.
- **Stuck modifier:** press **Release all keys**. Focus loss, tab hide and disconnect release keys automatically.
- **Mouse lag while moving:** moves are sent at most every 8 ms and coalesced on the host, so a backlog shouldn't build. If it does, the host's input thread is blocked by a long `drag` or macro; check the panel for running macros.
- **macOS: nothing happens:** grant *Accessibility* to the terminal/Python app (see PLATFORMS.md).
- **Linux Wayland:** synthetic input is blocked. Use an X11 session.

## High CPU on the host

1. Capture: dxcam instead of GDI on Windows; on Linux, mss uses XShm already.
2. Scale: 50 % / 33 % / 25 % use `Image.reduce` (≈ 3 ms). Other factors resample (Pillow ≈ 25 ms per 1080p frame, OpenCV ≈ 2 ms), so install OpenCV or pick an integer factor.
3. Turn **change detection** on (the default). Static desktops then cost almost nothing, and small changes only encode the changed rectangle.
4. Use a region: `--region 0,0,1280,720` streams only part of the screen.
5. Each connected client is encoded separately. Disconnect idle viewers, or lower `max_clients`.
6. Capture stops entirely when no client is connected.

## High bandwidth

| setting | effect |
|---|---|
| scale 75 % → 50 % | ≈ –55 % bytes |
| quality 80 → 60 | ≈ –35 % bytes |
| WebP instead of JPEG | ≈ –25–35 % bytes, but 5–10× encode CPU |
| change detection on | static UI ≈ 0, typing ≈ a few KB/s |
| 60 → 30 FPS | –50 % for full-motion content |

Rough worst-case math: `avg_kb × fps × 8 / 1000 = Mbps` (from `bench-local`).

## Connection problems

- `401` / closes with 4003: the token is wrong, or the IP is rate-limited after 5 failures. Wait 60 s.
- Closes with 4005: this token was logged out (for example with **Disconnect** in another tab). Pair again.
- `403 not approved by the host` on `/api/...`: REST calls need an open connection the host allowed, even with the master token. Connect first, then call the API with the same token.
- Pairing code rejected: it's single-use and expires after 5 minutes. Restart, or call `auth.new_pairing_code()`. 20 failed guesses rotate it.
- `403 origin not allowed`: you're opening the UI through a different host name than the browser origin, for example behind a reverse proxy. Add the origin to `server.allowed_origins`.
- `503 panic stop active`: on the host, run `curl -X POST -H "Authorization: Bearer TOKEN" http://127.0.0.1:8765/api/resume`, or restart.
- LAN clients can't connect: use `share` (or `--host 0.0.0.0`) and allow TCP 8765 in the firewall. On Windows, `share --add-firewall-rule` adds the rule `ScreenLink-TCP-8765` for Private and Public networks (one Yes/No prompt). If Windows Security has *Block all incoming connections* turned on for Public networks, turn it off. Public and guest Wi-Fi often isolates devices from each other; use a phone hotspot then.
- Clipboard buttons fail in the browser: `navigator.clipboard` needs a secure context (`https://` or `localhost`). Over plain-HTTP LAN, paste into the text box manually, or enable TLS.

## Reaching a friend outside your network

Don't forward a port on your router: that puts your desktop on the public internet. Make the connection look local instead:

- **VPN** (WireGuard, or a mesh VPN you already use). Both computers join the same private network, then use `python -m screenlink share` as on Wi-Fi.
- **SSH tunnel**, if the viewer can SSH to the host: `ssh -L 8765:127.0.0.1:8765 user@host`, then open `http://127.0.0.1:8765/` on the viewer. ScreenLink keeps listening on loopback only.
- **TLS** (`--tls-cert`, `--tls-key`) encrypts the traffic when you can't use either of the above on a network you don't fully trust.

The Allow / Deny popup still applies on every path.
