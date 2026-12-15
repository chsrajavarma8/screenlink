# Benchmarking 30 FPS vs 60 FPS

There are three layers to measure. Each one isolates a different bottleneck.

| tool | measures | network |
|---|---|---|
| `screenlink bench-local` | capture + scale + encode cost on the host, and the FPS it can sustain | none |
| `screenlink bench` | end-to-end FPS, frame age, bandwidth, RTT, drops | localhost or LAN |
| Web UI HUD | the same, live, while you use it | any |

## 0. Prepare

1. Install the accelerators (`pip install -r requirements.txt` includes them). Confirm the `capture backend:` log line at startup says `dxcam` on Windows.
2. Plug in the laptop and use a high-performance power plan. On battery, CPUs throttle and the numbers swing by 2–3×.
3. Put **motion** on the host screen: play a video, or drag a window around. On a static desktop, change detection sends almost nothing, so you'd be benchmarking an idle screen. To measure the worst case, add `--no-change-detect`.

## 1. Host-only cost (no network)

```bash
python -m screenlink bench-local --fps 30 60 --seconds 8
python -m screenlink bench-local --fps 30 60 --presets balanced --monitor 2
python -m screenlink bench-local --synthetic          # headless CI machines
```

How to read the output:

- `capture_ms_avg + encode_ms_avg` must fit inside `budget_ms` (33.3 ms at 30 FPS, 16.7 ms at 60 FPS). `headroom_pct` shows how much room is left. It needs to be **≥ 20 %** at the FPS you want, or you'll see stutter on spikes (check `encode_ms_p95`).
- `achieved_fps` below `target_fps` means the host CPU is the bottleneck. Use a lower scale (prefer 50 %, which is the fast path), a lower quality, or JPEG instead of WebP.
- `mbps_at_target` is the bandwidth with *every* frame changing. That is the worst case your network must carry.

Reference numbers from a 1920×1200 laptop with dxcam and without OpenCV:

| preset | target | achieved | capture | encode | headroom |
|---|---|---|---|---|---|
| ultra-low-latency (50 %, q55) | 30 | 29.3 | 3.7 ms | 13.2 ms | 49 % |
| ultra-low-latency (50 %, q55) | 60 | 59.2 | 2.3 ms | 11.7 ms | 16 % |

## 2. End-to-end on the same machine

Terminal 1:
```bash
python -m screenlink serve --token bench-token
```
Terminal 2:
```bash
python -m screenlink bench --token bench-token --fps 30 60 --presets ultra-low-latency balanced --seconds 10
```

`bench` switches FPS and preset **live** over the control channel, waits through a warm-up, measures, and prints a table:

- `recv_fps`: frames received per second
- `age_avg_ms / age_p95_ms / age_max_ms`: end-to-end frame age (capture → received and decoded on the client)
- `mbps`, `encode_ms` (server), `rtt_ms` (send → ACK), `decode_ms` (client)
- `dropped`: stale frames skipped by the server, normal and wanted when the client or network is slower than the capture
- `unchanged`: frames skipped by change detection
- `guard_q / guard_scale`: where the lag guard settled

On localhost, frame age should come out at about `capture + encode + decode + ½ frame interval` (waiting for the next tick). That's roughly 15–25 ms at 60 FPS and 25–40 ms at 30 FPS.

## 3. Over LAN

On the host:
```bash
python -m screenlink serve --host 0.0.0.0 --token bench-token
# Windows: allow Python through the firewall for Private networks when prompted.
```
On the client machine (with the package installed):
```bash
python -m screenlink bench --url http://HOST_IP:8765 --token bench-token --fps 30 60 --seconds 15
python -m screenlink bench --url http://HOST_IP:8765 --token bench-token --fps 60 --no-auto-quality --no-change-detect   # worst case
```
Or open `http://HOST_IP:8765/` in a browser, enter the pairing code, and watch the HUD while you switch 30 ↔ 60 in the toolbar.

What to expect:

| link | 30 FPS | 60 FPS |
|---|---|---|
| Gigabit Ethernet | any preset | `balanced`/`ultra-low-latency`; `high-clarity` if the host CPU allows |
| 5 GHz Wi-Fi, good signal | `balanced` | `ultra-low-latency`; keep `max_inflight` 2 |
| 2.4 GHz / congested Wi-Fi | `ultra-low-latency` | often not sustainable. The lag guard will step down. Prefer 30 FPS at better quality |

Wi-Fi adds 2–10 ms RTT with spikes of 50–200 ms (power save, channel scanning). For those spikes, watch `age_p95_ms` and `age_max_ms` rather than the average.

## 4. Capturing a lag spike for analysis

In the UI, press **Record** (or send `{"type":"record.start","seconds":60}`), reproduce the stutter, then press **Stop**. The host writes `~/.screenlink/recordings/rec-*.mjpeg` and `rec-*.jsonl`. Find the spikes with:

```bash
python - <<'EOF'
import json, sys, glob
f = sorted(glob.glob(__import__("os").path.expanduser("~/.screenlink/recordings/*.jsonl")))[-1]
ev = [json.loads(l) for l in open(f)]
frames = [e for e in ev if e["event"] == "frame"]
for e in frames:
    if e["interval_ms"] > 50 or e["capture_ms"] > 20:
        print(e)
print("other events:", [e for e in ev if e["event"] not in ("frame", "telemetry")][:20])
EOF
ffplay -f mjpeg ~/.screenlink/recordings/rec-XXXX.mjpeg         # watch it
```

The log interleaves per-frame timings with input commands, settings changes, lag-guard actions and per-second telemetry. That lets you tell whether a spike came from capture (`capture_ms`), the host being busy (`interval_ms`, `skipped`) or the network (telemetry `rtt_ms`).
