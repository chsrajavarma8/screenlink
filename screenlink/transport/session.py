"""One connected client: frame sender (with ACK-based flow control), control
message handling, and per-second telemetry push."""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from typing import Any

from aiohttp import WSMsgType, web

from ..capture.lag_guard import LagGuard
from ..capture.pipeline import ClientEncoder
from ..capture.telemetry import Telemetry
from ..control.commands import CommandError, validate
from .protocol import FrameHeader, pack_frame

log = logging.getLogger(__name__)

INFLIGHT_TIMEOUT_S = 1.0  # an un-ACKed frame older than this is considered lost


class Session:
    def __init__(self, host, ws: web.WebSocketResponse, remote: str, controller: bool = True) -> None:
        self.host = host
        self.ws = ws
        self.remote = remote
        self.controller = controller
        self.id = secrets.token_hex(4)
        self.encoder = ClientEncoder()
        self.telemetry = Telemetry()
        s = host.settings
        self.guard = LagGuard(s.fps, s.quality, s.scale, s.min_quality, s.min_scale, s.auto_quality)
        self.telemetry.target_fps = s.fps
        self.inflight: dict[int, float] = {}
        self.lost_acks = 0
        self._ack_event = asyncio.Event()
        self.stream_w = 0
        self.stream_h = 0
        self._tasks: set[asyncio.Task] = set()
        self._send_lock = asyncio.Lock()
        self._last_err: dict[str, float] = {}
        self.closed = False
        self._close_done: asyncio.Event | None = None  # set while a server-side close runs
        self.connected_at = time.time()

    # ---- sending ------------------------------------------------------
    async def send_json(self, msg: dict[str, Any]) -> None:
        if self.closed or self.ws.closed:
            return
        try:
            async with self._send_lock:
                await self.ws.send_str(json.dumps(msg, default=str))
        except (ConnectionError, RuntimeError):
            self.closed = True

    def send_json_soon(self, msg: dict[str, Any]) -> None:
        if not self.closed:
            self.spawn(self.send_json(msg))

    def spawn(self, coro) -> asyncio.Task:
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._task_done)
        return t

    def _task_done(self, t: asyncio.Task) -> None:
        self._tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.debug("session task failed: %r", t.exception())

    async def close(self, code: int = 1000, reason: str = "") -> None:
        # Stop the sender loops first, then write the close frame under the send lock: a close
        # from another task (logout, panic, shutdown) must not interleave with a frame being
        # written, or the client sees a broken stream (1006) instead of our close code.
        self.closed = True
        if self.ws.closed:
            return
        done = self._close_done = asyncio.Event()
        try:
            try:
                await asyncio.wait_for(self._send_lock.acquire(), 2.0)
            except asyncio.TimeoutError:
                await self.ws.close(code=code, message=reason.encode()[:120])
                return
            try:
                await self.ws.close(code=code, message=reason.encode()[:120])
            finally:
                self._send_lock.release()
        finally:
            done.set()

    # ---- settings -------------------------------------------------------
    def on_settings_changed(self) -> None:
        s = self.host.settings
        self.guard.set_baseline(s.fps, s.quality, s.scale)
        self.guard.min_quality, self.guard.min_scale = s.min_quality, s.min_scale
        self.guard.set_enabled(s.auto_quality)
        self.telemetry.target_fps = s.fps
        self.encoder.reset()

    # ---- main loop ------------------------------------------------------
    async def run(self) -> None:
        host = self.host
        host.register(self)
        role = "controller" if self.controller else "viewer"
        await self.send_json({"type": "hello", "session": self.id, "role": role,
                              "settings": host.stream_state(), "safety": host.safety.status(),
                              "server_time": time.time(), "host": host.host_metrics(),
                              "clipboard": {"enabled": host.clip_sync, "direction": host.clip_direction},
                              "files": host.files is not None})
        self.spawn(self._sender())
        self.spawn(self._metrics_loop())
        try:
            async for msg in self.ws:
                if msg.type == WSMsgType.TEXT:
                    await self._on_text(msg.data)
                elif msg.type == WSMsgType.BINARY:
                    await self.send_json({"type": "error", "error": "binary client messages are not supported"})
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self.closed = True
            for t in list(self._tasks):
                t.cancel()
            if host.files:
                for uid in host.files.owned_by(self):
                    host.files.abort(uid)
            host.unregister(self)
            # Closed from another task (logout, panic): the read loop ends as soon as closing
            # starts. Don't let the handler return -- and aiohttp drop the connection -- before
            # the close handshake is done, or the client sees 1006 instead of our close code.
            if self._close_done is not None:
                try:
                    await asyncio.wait_for(self._close_done.wait(), 5.0)
                except asyncio.TimeoutError:
                    pass

    async def _on_text(self, text: str) -> None:
        try:
            msg = json.loads(text)
        except ValueError:
            await self.send_json({"type": "error", "error": "invalid JSON"})
            return
        rid = msg.get("id") if isinstance(msg, dict) else None
        try:
            ctype, params = validate(msg)
        except CommandError as e:
            cmd = msg.get("type") if isinstance(msg, dict) else None
            await self.send_json({"type": "result", "id": rid, "cmd": cmd,
                                  "ok": False, "error": str(e)})
            return
        if ctype == "ack":
            self._ack(params["seq"], params.get("age_ms"), params.get("decode_ms"))
        elif ctype == "ping":
            await self.send_json({"type": "pong", "t": params["t"], "server": time.time()})
        elif ctype == "auth":
            pass  # already authenticated
        else:
            # Each command runs as its own task so a slow window/file operation never
            # blocks reading the next mouse event. Input commands are submitted to the
            # single input thread synchronously at task start, so their order is kept.
            self.spawn(self._exec(ctype, params, rid))

    async def _exec(self, ctype: str, params: dict[str, Any], rid: Any) -> None:
        try:
            data = await self.host.execute(ctype, params, self)
        except (CommandError, ValueError, KeyError, OSError, RuntimeError) as e:
            now = time.monotonic()
            if rid is not None or now - self._last_err.get(ctype, 0) > 0.5:  # throttle error floods
                self._last_err[ctype] = now
                await self.send_json({"type": "result", "id": rid, "cmd": ctype, "ok": False,
                                      "error": str(e).strip("'\"")})
            return
        except Exception as e:  # unexpected: log it, tell the client
            log.exception("command %s failed", ctype)
            await self.send_json({"type": "result", "id": rid, "cmd": ctype, "ok": False,
                                  "error": f"internal error: {type(e).__name__}"})
            return
        if rid is not None or not ctype.startswith("input."):
            await self.send_json({"type": "result", "id": rid, "cmd": ctype, "ok": True, "data": data})

    # ---- flow control ---------------------------------------------------
    def _ack(self, seq: int, age_ms: float | None, decode_ms: float | None) -> None:
        now = time.perf_counter()
        sent = self.inflight.pop(seq, None)
        for s in [s for s in self.inflight if s < seq]:  # cumulative ACK
            self.inflight.pop(s, None)
        if sent is not None:
            self.telemetry.record("rtt_ms", (now - sent) * 1000.0)
        if age_ms is not None:
            self.telemetry.record("frame_age_ms", age_ms)
        self._ack_event.set()

    async def _wait_inflight(self) -> float:
        t0 = time.perf_counter()
        while not self.closed:
            now = time.perf_counter()
            for seq, t in list(self.inflight.items()):
                if now - t > INFLIGHT_TIMEOUT_S:
                    del self.inflight[seq]
                    self.lost_acks += 1
            if len(self.inflight) < self.host.settings.max_inflight:
                break
            self._ack_event.clear()
            try:
                await asyncio.wait_for(self._ack_event.wait(), 0.25)
            except asyncio.TimeoutError:
                pass
        return (time.perf_counter() - t0) * 1000.0

    # ---- frame sender ---------------------------------------------------
    async def _sender(self) -> None:
        host = self.host
        capture = host.capture
        loop = asyncio.get_running_loop()
        ev = asyncio.Event()
        capture.slot.register(loop, ev)
        capture.subscribe()
        last_v = capture.slot.version
        try:
            while not self.closed:
                wait_ms = await self._wait_inflight()
                v, frame = await capture.slot.wait_newer(last_v, ev)
                if last_v and v - last_v > 1:
                    self.telemetry.drop(v - last_v - 1)  # stale frames we never even looked at
                last_v = v
                q, sc = self.guard.effective()
                ef = await loop.run_in_executor(host.encode_exec, self.encoder.encode, frame, host.settings, q, sc)
                if ef is None:
                    self.telemetry.unchanged()
                    continue
                data = pack_frame(FrameHeader(ef.fmt, ef.flags, ef.seq, ef.ts, ef.capture_ms, ef.encode_ms,
                                              ef.x, ef.y, ef.w, ef.h, ef.full_w, ef.full_h), ef.payload)
                t0 = time.perf_counter()
                try:
                    async with self._send_lock:
                        await self.ws.send_bytes(data)
                except (ConnectionError, RuntimeError):
                    break
                t1 = time.perf_counter()
                send_ms = (t1 - t0) * 1000.0
                self.inflight[ef.seq] = t1
                self.stream_w, self.stream_h = ef.full_w, ef.full_h
                self.telemetry.record_frame(len(data), ef.partial, capture_ms=ef.capture_ms,
                                            encode_ms=ef.encode_ms, send_ms=send_ms)
                if self.guard.observe(ef.encode_ms + send_ms + wait_ms):
                    st = self.guard.state
                    self.encoder.force_key = True
                    host.event("lag_guard", session=self.id, quality=st.quality, scale=st.scale, action=st.last_action)
                    self.send_json_soon({"type": "lag_guard", "quality": st.quality, "scale": st.scale,
                                         "level": st.level, "action": st.last_action})
        finally:
            capture.unsubscribe()
            capture.slot.unregister(ev)

    async def _metrics_loop(self) -> None:
        while not self.closed:
            await asyncio.sleep(1.0)
            m = self.metrics()
            self.host.event("telemetry", session=self.id, fps=m["actual_fps"], kbps=m["kbps"],
                            encode_ms=m["encode_ms"]["avg"], rtt_ms=m["rtt_ms"]["avg"])
            await self.send_json({"type": "metrics", "session": m,
                                  "host": {"frames_captured": self.host.capture.frames_captured,
                                           "capture_errors": self.host.capture.errors,
                                           "pacer_missed_ticks": self.host.capture.pacer.missed_ticks,
                                           "clients": len(self.host.sessions),
                                           "safety": self.host.safety.status(),
                                           "recording": self.host.recorder.status()}})

    def metrics(self) -> dict[str, Any]:
        m = self.telemetry.snapshot()
        st = self.guard.state
        q, sc = self.guard.effective()
        m.update({"inflight": len(self.inflight), "lost_acks": self.lost_acks,
                  "stream_size": [self.stream_w, self.stream_h], "budget_ms": round(self.guard.budget_ms, 2),
                  "lag_guard": {"enabled": self.guard.enabled, "quality": q, "scale": sc, "level": st.level,
                                "last_action": st.last_action}})
        return m
