"""Capture pipeline.

Threading model (why it's low-lag):

    [capture thread] --paced by FramePacer--> FrameSlot (holds ONLY the latest frame)
                                                 |
           +-------------------------------------+------------------------------+
           v                                                                    v
    client sender task (asyncio)                                     client sender task ...
      waits for (a) a newer frame and (b) a free in-flight slot (client ACKs),
      takes the *latest* frame (older ones are counted as dropped, never queued),
      encodes it in a thread-pool executor, sends it.

There is never a queue of frames anywhere, so a slow network or a slow client
causes dropped frames (lower FPS) instead of growing latency.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from ..config import StreamConfig
from .change_detect import dirty_rect_raw, scale_rect, should_send_full
from .encoder import FORMAT_IDS, encode
from .grabber import BaseGrabber, Frame, Monitor
from .pacer import FramePacer
from .scaler import output_size, render_region

log = logging.getLogger(__name__)


class FrameSlot:
    """Single-slot, overwrite-on-put mailbox shared by one producer thread and
    many asyncio consumers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._frame: Frame | None = None
        self._version = 0
        self._waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    @property
    def version(self) -> int:
        return self._version

    def put(self, frame: Frame) -> int:
        with self._lock:
            self._version += 1
            frame.seq = self._version
            self._frame = frame
            waiters = list(self._waiters)
        for loop, ev in waiters:
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:  # loop closed
                pass
        return self._version

    def latest(self) -> tuple[int, Frame | None]:
        with self._lock:
            return self._version, self._frame

    def register(self, loop: asyncio.AbstractEventLoop, ev: asyncio.Event) -> None:
        with self._lock:
            self._waiters.append((loop, ev))

    def unregister(self, ev: asyncio.Event) -> None:
        with self._lock:
            self._waiters = [(lp, e) for lp, e in self._waiters if e is not ev]

    async def wait_newer(self, after: int, ev: asyncio.Event) -> tuple[int, Frame]:
        while True:
            v, f = self.latest()
            if v > after and f is not None:
                return v, f
            ev.clear()
            v, f = self.latest()           # re-check after clear (no lost wakeup)
            if v > after and f is not None:
                return v, f
            await ev.wait()


class CaptureLoop:
    """Dedicated capture thread. Runs only while there are subscribers."""

    def __init__(self, settings: StreamConfig, grabber_factory: Callable[[], BaseGrabber]) -> None:
        self.settings = settings
        self._factory = grabber_factory
        self.slot = FrameSlot()
        self.pacer = FramePacer(settings.fps)
        self._stop = threading.Event()
        self._active = threading.Event()
        self._subscribers = 0
        self._sub_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._monitors: list[Monitor] = []
        self._area: Monitor | None = None
        self.paused = False
        self.errors = 0
        self.last_error: str | None = None
        self.frames_captured = 0
        self._ready = threading.Event()

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="screenlink-capture", daemon=True)
        self._thread.start()
        self._ready.wait(5.0)

    def stop(self) -> None:
        self._stop.set()
        self._active.set()
        if self._thread:
            self._thread.join(timeout=3.0)

    def subscribe(self) -> None:
        with self._sub_lock:
            self._subscribers += 1
            self._active.set()

    def unsubscribe(self) -> None:
        with self._sub_lock:
            self._subscribers = max(0, self._subscribers - 1)
            if self._subscribers == 0:
                self._active.clear()

    @property
    def subscribers(self) -> int:
        return self._subscribers

    def set_fps(self, fps: float) -> None:
        self.settings.fps = float(fps)
        self.pacer.set_fps(fps)

    def monitors(self) -> list[Monitor]:
        return list(self._monitors)

    @property
    def area(self) -> Monitor | None:
        """Absolute desktop rectangle currently being streamed."""
        return self._area

    # -- thread body -----------------------------------------------------
    def _run(self) -> None:
        grabber: BaseGrabber | None = None
        try:
            while not self._stop.is_set():
                if grabber is None:
                    try:
                        grabber = self._factory()
                        self._monitors = grabber.monitors()
                        s = self.settings
                        self._area = grabber.area(s.monitor, s.region)
                    except Exception as e:
                        self._record_error(e)
                        self._ready.set()
                        if self._stop.wait(1.0):
                            break
                        continue
                    finally:
                        self._ready.set()
                if not self._active.is_set() or self.paused:
                    self._active.wait(0.25)
                    self.pacer.reset()
                    continue
                if not self.pacer.wait(self._stop):
                    break
                s = self.settings
                try:
                    self._area = grabber.area(s.monitor, s.region)
                    frame = grabber.grab(s.monitor, s.region)
                except Exception as e:
                    # Typical: secure desktop (UAC / lock screen), display mode change.
                    self._record_error(e)
                    try:
                        grabber.close()
                    except Exception:
                        pass
                    grabber = None
                    self._stop.wait(0.5)
                    continue
                self.frames_captured += 1
                self.slot.put(frame)
        finally:
            if grabber is not None:
                grabber.close()

    def _record_error(self, e: Exception) -> None:
        self.errors += 1
        self.last_error = f"{type(e).__name__}: {e}"
        if self.errors <= 5 or self.errors % 100 == 0:
            log.warning("capture error #%d: %s", self.errors, self.last_error)


@dataclass
class EncodedFrame:
    payload: bytes
    fmt: int
    flags: int
    seq: int
    ts: float
    capture_ms: float
    encode_ms: float
    x: int
    y: int
    w: int
    h: int
    full_w: int
    full_h: int

    @property
    def partial(self) -> bool:
        return bool(self.flags & 2)


class ClientEncoder:
    """Per-client encoder state.

    Keeps the raw BGRA buffer of the last frame *this client* was sent, so the
    dirty rectangle is always relative to what the client actually displays
    (frames skipped for this client are folded into the next diff).
    """

    def __init__(self) -> None:
        self._prev_raw: bytes | None = None
        self._prev_dims: tuple | None = None
        self._last_key = 0.0
        self.force_key = True

    def reset(self) -> None:
        self._prev_raw = None
        self._prev_dims = None
        self.force_key = True

    def encode(self, frame: Frame, s: StreamConfig, quality: int, scale: float) -> EncodedFrame | None:
        t0 = time.perf_counter()
        now = time.monotonic()
        sw, sh = frame.width, frame.height
        fw, fh = output_size(sw, sh, scale, s.width, s.height)
        dims = (sw, sh, fw, fh)
        key = (self.force_key or not s.change_detect or dims != self._prev_dims
               or (now - self._last_key) >= s.keyframe_interval_s)
        rect = None
        if not key:
            src_rect = dirty_rect_raw(self._prev_raw, frame.data, sw, sh)
            if src_rect is None:
                return None  # nothing changed since the last frame this client got
            rect = scale_rect(src_rect, sw, sh, fw, fh)
            if should_send_full(rect, fw, fh):
                rect = None
        img = render_region(frame.data, sw, sh, fw, fh, rect)
        payload = encode(img, s.format, quality)
        self._prev_raw = frame.data
        self._prev_dims = dims
        if rect is None:
            self._last_key = now
            self.force_key = False
            x, y, w, h, flags = 0, 0, fw, fh, 1
        else:
            (x, y, w, h), flags = rect, 2
        return EncodedFrame(payload, FORMAT_IDS[s.format], flags, frame.seq, frame.ts, frame.capture_ms,
                            (time.perf_counter() - t0) * 1000.0, x, y, w, h, fw, fh)
