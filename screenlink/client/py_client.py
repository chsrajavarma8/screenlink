"""Python reference/test client and end-to-end benchmark.

    python -m screenlink client --url http://127.0.0.1:8765 --token TOKEN --seconds 5 --save last.jpg
    python -m screenlink client --url ... --token ... --cmd '{"type":"window.list"}'
    python -m screenlink bench  --url http://192.168.1.20:8765 --token TOKEN --fps 30 60 --seconds 10

Frame age = (client receive/decode time, mapped to the host clock via ping-based
offset estimation) - (host capture time). It includes capture, encode, network,
queueing and client decode -- i.e. true glass-to-glass minus display scan-out.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import itertools
import json
import statistics
import time
from typing import Any

import aiohttp

from ..transport.protocol import FLAG_PATCH, unpack_frame


def ws_url(url: str) -> str:
    url = url.rstrip("/")
    if url.startswith("https://"):
        url = "wss://" + url[8:]
    elif url.startswith("http://"):
        url = "ws://" + url[7:]
    elif not url.startswith(("ws://", "wss://")):
        url = "ws://" + url
    return url if url.endswith("/ws") else url + "/ws"


class ScreenLinkClient:
    def __init__(self, url: str, token: str, role: str = "controller", decode: bool = True,
                 insecure: bool = False) -> None:
        self.url = ws_url(url)
        self.token = token
        self.role = role
        self.decode = decode
        self.ssl: Any = not insecure
        self._session: aiohttp.ClientSession | None = None
        self.ws: Any = None          # aiohttp.ClientWebSocketResponse once connected
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self.offset = 0.0           # host_clock - local_clock (seconds)
        self.rtt_ms = 0.0
        self.hello: dict[str, Any] = {}
        self.last_metrics: dict[str, Any] = {}
        self.events: list[dict[str, Any]] = []
        self.ages: list[float] = []
        self.decode_ms: list[float] = []
        self.frames = 0
        self.patches = 0
        self.bytes = 0
        self.last_frame: bytes | None = None
        self.last_header: Any = None
        self._image: Any = None     # composed PIL image (applies patches)
        self._reader: asyncio.Task | None = None
        self._hello_ev = asyncio.Event()

    async def connect(self) -> ScreenLinkClient:
        self._session = aiohttp.ClientSession()
        self.ws = await self._session.ws_connect(self.url, max_msg_size=0, ssl=self.ssl, compress=0)
        await self.ws.send_json({"type": "auth", "token": self.token, "role": self.role})
        self._reader = asyncio.get_running_loop().create_task(self._read())
        await asyncio.wait_for(self._hello_ev.wait(), 60)  # may wait for the host's Allow click
        await self.sync_clock()
        return self

    async def close(self) -> None:
        if self._reader:
            self._reader.cancel()
        if self.ws is not None:
            await self.ws.close()
        if self._session is not None:
            await self._session.close()

    async def __aenter__(self):
        return await self.connect()

    async def __aexit__(self, *exc):
        await self.close()

    # ---- clock sync -----------------------------------------------------
    async def sync_clock(self, samples: int = 7) -> None:
        best = None
        for _ in range(samples):
            fut = asyncio.get_running_loop().create_future()
            self._pending[-1] = fut
            t0 = time.time()
            await self.ws.send_json({"type": "ping", "t": t0})
            server_t = await asyncio.wait_for(fut, 3)
            t1 = time.time()
            rtt = t1 - t0
            if best is None or rtt < best[0]:  # minimum-RTT sample has the least asymmetry error
                best = (rtt, server_t - (t0 + t1) / 2)
        if best is None:
            raise RuntimeError("clock sync failed")
        self.rtt_ms = best[0] * 1000
        self.offset = best[1]

    # ---- requests -------------------------------------------------------
    async def request(self, ctype: str, timeout: float = 10.0, **fields) -> Any:
        rid = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self.ws.send_json({"type": ctype, "id": rid, **fields})
        msg = await asyncio.wait_for(fut, timeout)
        if not msg.get("ok"):
            raise RuntimeError(f"{ctype} failed: {msg.get('error')}")
        return msg.get("data")

    async def send(self, ctype: str, **fields) -> None:
        """Fire-and-forget (like the web UI does for mouse moves)."""
        await self.ws.send_json({"type": ctype, **fields})

    # ---- reader ---------------------------------------------------------
    async def _read(self) -> None:
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.BINARY:
                await self._on_frame(msg.data)
            elif msg.type == aiohttp.WSMsgType.TEXT:
                self._on_json(json.loads(msg.data))
            else:
                break

    async def _on_frame(self, buf: bytes) -> None:
        hdr, payload = unpack_frame(buf)
        t0 = time.perf_counter()
        if self.decode:
            from PIL import Image
            img = Image.open(io.BytesIO(payload))
            img.load()
            if hdr.flags & FLAG_PATCH and self._image is not None and self._image.size == (hdr.full_w, hdr.full_h):
                self._image.paste(img, (hdr.x, hdr.y))
            elif not hdr.flags & FLAG_PATCH:
                self._image = img.convert("RGB")
        dec = (time.perf_counter() - t0) * 1000
        age = (time.time() + self.offset - hdr.ts) * 1000
        self.frames += 1
        self.patches += bool(hdr.flags & FLAG_PATCH)
        self.bytes += len(buf)
        self.ages.append(age)
        self.decode_ms.append(dec)
        self.last_frame, self.last_header = payload, hdr
        await self.ws.send_json({"type": "ack", "seq": hdr.seq, "age_ms": round(age, 2), "decode_ms": round(dec, 2)})

    def _on_json(self, m: dict[str, Any]) -> None:
        t = m.get("type")
        if t == "hello":
            self.hello = m
            self._hello_ev.set()
        elif t == "pong":
            fut = self._pending.pop(-1, None)
            if fut and not fut.done():
                fut.set_result(m["server"])
        elif t == "result" and m.get("id") in self._pending:
            fut = self._pending.pop(m["id"])
            if not fut.done():
                fut.set_result(m)
        elif t == "metrics":
            self.last_metrics = m
        else:
            self.events.append(m)

    def reset_stats(self) -> None:
        self.ages.clear()
        self.decode_ms.clear()
        self.frames = self.patches = self.bytes = 0

    def save_image(self, path: str) -> None:
        if self._image is not None:
            self._image.save(path)
        elif self.last_frame:
            with open(path, "wb") as f:
                f.write(self.last_frame)


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, round(p / 100 * (len(s) - 1)))]


async def run_client(a: argparse.Namespace) -> int:
    async with ScreenLinkClient(a.url, a.token, a.role, insecure=a.insecure) as c:
        print(f"connected: session {c.hello.get('session')}  rtt {c.rtt_ms:.1f} ms  "
              f"clock offset {c.offset * 1000:+.1f} ms")
        if a.cmd:
            msg = json.loads(a.cmd)
            ctype = msg.pop("type")
            print(json.dumps(await c.request(ctype, **msg), indent=2, default=str))
        if a.seconds:
            await asyncio.sleep(a.seconds)
            print(f"frames {c.frames} ({c.frames / a.seconds:.1f} fps, {c.patches} patches)  "
                  f"{c.bytes * 8 / a.seconds / 1e6:.2f} Mbps  age avg {statistics.fmean(c.ages or [0]):.1f} ms "
                  f"p95 {_pct(c.ages, 95):.1f} ms")
        if a.save:
            c.save_image(a.save)
            print(f"saved {a.save}")
    return 0


async def run_bench(a: argparse.Namespace) -> int:
    rows = []
    async with ScreenLinkClient(a.url, a.token, "controller", decode=not a.no_decode, insecure=a.insecure) as c:
        print(f"connected; rtt {c.rtt_ms:.1f} ms. Tip: keep something moving on the host screen "
              f"(a video) -- a static screen sends almost nothing thanks to change detection.")
        for preset in a.presets:
            for fps in a.fps:
                await c.request("stream.settings", fps=fps, preset=preset, auto_quality=not a.no_auto_quality,
                                **({"change_detect": False} if a.no_change_detect else {}))
                await asyncio.sleep(a.warmup)
                c.reset_stats()
                t0 = time.perf_counter()
                await asyncio.sleep(a.seconds)
                dur = time.perf_counter() - t0
                m = (await c.request("metrics"))["session"]
                rows.append({
                    "preset": preset, "target_fps": fps, "recv_fps": round(c.frames / dur, 1),
                    "age_avg_ms": round(statistics.fmean(c.ages), 1) if c.ages else None,
                    "age_p95_ms": round(_pct(c.ages, 95), 1), "age_max_ms": round(max(c.ages or [0]), 1),
                    "mbps": round(c.bytes * 8 / dur / 1e6, 2), "encode_ms": m["encode_ms"]["avg"],
                    "rtt_ms": m["rtt_ms"]["avg"], "decode_ms": round(statistics.fmean(c.decode_ms or [0]), 2),
                    "dropped": m["frames_dropped"], "unchanged": m["frames_unchanged"],
                    "guard_q": m["lag_guard"]["quality"], "guard_scale": m["lag_guard"]["scale"],
                })
                print(f"  {preset:>18} @ {fps:>4g} fps -> {rows[-1]['recv_fps']:>5} fps, "
                      f"age {rows[-1]['age_avg_ms']} ms (p95 {rows[-1]['age_p95_ms']}), {rows[-1]['mbps']} Mbps")
    if a.json:
        print(json.dumps(rows, indent=2))
    else:
        hdr = list(rows[0].keys()) if rows else []
        print("\n" + "  ".join(f"{h:>11}" for h in hdr))
        for r in rows:
            print("  ".join(f"{r[h]!s:>11}" for h in hdr))
    return 0


def add_client_parsers(sub) -> None:
    def common(p):
        p.add_argument("--url", default="http://127.0.0.1:8765")
        p.add_argument("--token", required=True)
        p.add_argument("--insecure", action="store_true", help="skip TLS verification (self-signed cert)")

    c = sub.add_parser("client", help="minimal Python client (stats, commands, save frame)")
    common(c)
    c.add_argument("--role", choices=["controller", "viewer"], default="controller")
    c.add_argument("--seconds", type=float, default=5)
    c.add_argument("--cmd", help='JSON command, e.g. \'{"type":"window.list"}\'')
    c.add_argument("--save", help="save the last composed frame to this file")
    c.set_defaults(func=lambda a: asyncio.run(run_client(a)))

    b = sub.add_parser("bench", help="end-to-end 30 vs 60 FPS benchmark against a running host")
    common(b)
    b.add_argument("--fps", type=float, nargs="+", default=[30, 60])
    b.add_argument("--presets", nargs="+", default=["balanced"])
    b.add_argument("--seconds", type=float, default=10)
    b.add_argument("--warmup", type=float, default=2)
    b.add_argument("--no-decode", action="store_true", help="don't decode frames (measure network only)")
    b.add_argument("--no-auto-quality", action="store_true")
    b.add_argument("--no-change-detect", action="store_true", help="send every frame (worst-case bandwidth)")
    b.add_argument("--json", action="store_true")
    b.set_defaults(func=lambda a: asyncio.run(run_bench(a)))
