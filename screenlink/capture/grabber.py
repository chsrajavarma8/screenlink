"""Screen grabbers.

* ``MSSGrabber``   -- cross-platform (GDI on Windows, XShm on X11, CoreGraphics on macOS).
* ``DXCamGrabber`` -- optional Windows DXGI Desktop Duplication via ``dxcam``
                      (lower CPU at 60 FPS; used automatically if installed and
                      ``backend='auto'``).
* ``SyntheticGrabber`` -- deterministic moving test pattern for tests/benchmarks.

All grabbers must be used from a *single thread* (mss handles are thread-bound).
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Sequence

log = logging.getLogger(__name__)


@dataclass
class Frame:
    data: bytes            # BGRA, row-major, width*height*4 bytes
    width: int
    height: int
    left: int              # absolute virtual-desktop position of the captured area
    top: int
    ts: float              # wall clock (time.time()) at capture -- used for end-to-end age
    mono: float            # perf_counter at capture
    capture_ms: float
    seq: int = 0


Monitor = dict[str, int]


def clamp_region(mon: Monitor, region: Sequence[int] | None) -> Monitor:
    """Region is [left, top, width, height] *relative to the monitor*; clamp to bounds."""
    if not region:
        return {"left": mon["left"], "top": mon["top"], "width": mon["width"], "height": mon["height"]}
    rl, rt, rw, rh = (int(v) for v in region)
    rl = max(0, min(rl, mon["width"] - 1))
    rt = max(0, min(rt, mon["height"] - 1))
    rw = max(1, min(rw, mon["width"] - rl))
    rh = max(1, min(rh, mon["height"] - rt))
    return {"left": mon["left"] + rl, "top": mon["top"] + rt, "width": rw, "height": rh}


class BaseGrabber:
    name = "base"

    def monitors(self) -> list[Monitor]:
        raise NotImplementedError

    def area(self, monitor: int, region: Sequence[int] | None) -> Monitor:
        mons = self.monitors()
        if not (0 <= monitor < len(mons)):
            monitor = 1 if len(mons) > 1 else 0
        return clamp_region(mons[monitor], region)

    def grab(self, monitor: int, region: Sequence[int] | None = None) -> Frame:
        raise NotImplementedError

    def close(self) -> None:
        pass


class MSSGrabber(BaseGrabber):
    name = "mss"

    def __init__(self) -> None:
        import mss
        factory = getattr(mss, "MSS", None) or mss.mss
        self._sct = factory()
        self._mons: list[Monitor] = [
            {k: int(m[k]) for k in ("left", "top", "width", "height")} for m in self._sct.monitors
        ]

    def monitors(self) -> list[Monitor]:
        return self._mons

    def grab(self, monitor: int, region: Sequence[int] | None = None) -> Frame:
        area = self.area(monitor, region)
        t0 = time.perf_counter()
        ts = time.time()
        shot = self._sct.grab(area)
        data = bytes(shot.bgra) if not isinstance(shot.bgra, bytes) else shot.bgra
        cap_ms = (time.perf_counter() - t0) * 1000.0
        return Frame(data, shot.width, shot.height, area["left"], area["top"], ts, t0, cap_ms)

    def close(self) -> None:
        try:
            self._sct.close()
        except Exception:  # pragma: no cover
            pass


class DXCamGrabber(BaseGrabber):
    """DXGI Desktop Duplication (Windows 8+). Returns the previous frame when the
    screen has not changed, which is what we want (change detection skips it)."""
    name = "dxcam"

    def __init__(self) -> None:
        import dxcam  # optional dependency
        self._dxcam = dxcam
        self._cams: dict[int, Any] = {}
        self._mss = MSSGrabber()   # for monitor geometry (same coordinate space)
        self._last: dict[tuple, Frame] = {}
        self._retry_at = 0.0       # after a DXGI failure, use mss until then
        self.fallbacks = 0

    def monitors(self) -> list[Monitor]:
        return self._mss.monitors()

    def grab(self, monitor: int, region: Sequence[int] | None = None) -> Frame:
        if monitor == 0:   # dxcam is per-output; fall back for the "all monitors" view
            return self._mss.grab(monitor, region)
        mons = self.monitors()
        mon = mons[monitor]
        area = self.area(monitor, region)
        if time.monotonic() < self._retry_at:
            return self._mss.grab(monitor, region)
        rel = (area["left"] - mon["left"], area["top"] - mon["top"],
               area["left"] - mon["left"] + area["width"], area["top"] - mon["top"] + area["height"])
        t0 = time.perf_counter()
        ts = time.time()
        try:
            cam = self._cams.get(monitor)
            if cam is None:
                cam = self._dxcam.create(output_idx=monitor - 1, output_color="BGRA")
                self._cams[monitor] = cam
            arr = cam.grab(region=rel)
        except Exception as e:
            # DXGI refuses while a secure desktop (UAC, lock screen) or protected/exclusive content
            # is up, and after display mode changes. Keep the picture flowing with mss (GDI) and
            # try DXGI again shortly; it is ~10x faster once it works again.
            self.fallbacks += 1
            if self.fallbacks <= 3 or self.fallbacks % 100 == 0:
                log.warning("DXGI capture unavailable (%s); using GDI for now, retrying in 2 s", e)
            self._release(monitor)
            self._retry_at = time.monotonic() + 2.0
            return self._mss.grab(monitor, region)
        cap_ms = (time.perf_counter() - t0) * 1000.0
        key = (monitor, rel)
        if arr is None:
            prev = self._last.get(key)
            if prev is not None:
                return Frame(prev.data, prev.width, prev.height, prev.left, prev.top, ts, t0, cap_ms)
            return self._mss.grab(monitor, region)
        h, w = arr.shape[:2]
        f = Frame(arr.tobytes(), w, h, area["left"], area["top"], ts, t0, cap_ms)
        self._last = {key: f}
        return f

    def _release(self, monitor: int) -> None:
        cam = self._cams.pop(monitor, None)
        if cam is not None:
            try:
                cam.release()
            except Exception:
                pass

    def close(self) -> None:
        for cam in self._cams.values():
            try:
                cam.release()
            except Exception:  # pragma: no cover
                pass
        self._mss.close()


class SyntheticGrabber(BaseGrabber):
    """Moving gradient + box; cheap and deterministic. Used for tests and
    ``screenlink bench --synthetic`` when no display is available."""
    name = "synthetic"

    def __init__(self, width: int = 1280, height: int = 720, static: bool = False) -> None:
        self.w, self.h = width, height
        self.static = static
        self._n = 0
        import numpy as np
        self._np = np
        y = np.linspace(0, 255, height, dtype=np.uint8)[:, None]
        x = np.linspace(0, 255, width, dtype=np.uint8)[None, :]
        base = np.zeros((height, width, 4), dtype=np.uint8)
        base[..., 0] = x
        base[..., 1] = y
        base[..., 2] = 128
        base[..., 3] = 255
        self._base = base

    def monitors(self) -> list[Monitor]:
        m = {"left": 0, "top": 0, "width": self.w, "height": self.h}
        return [dict(m), dict(m)]

    def grab(self, monitor: int, region: Sequence[int] | None = None) -> Frame:
        t0 = time.perf_counter()
        ts = time.time()
        area = self.area(monitor, region)
        img = self._base.copy()
        if not self.static:
            self._n += 1
            bx = (self._n * 8) % max(1, self.w - 64)
            img[100:164, bx:bx + 64, :3] = 255
        img = img[area["top"]:area["top"] + area["height"], area["left"]:area["left"] + area["width"]]
        data = self._np.ascontiguousarray(img).tobytes()
        return Frame(data, area["width"], area["height"], area["left"], area["top"], ts, t0,
                     (time.perf_counter() - t0) * 1000.0)


def create_grabber(backend: str = "auto") -> BaseGrabber:
    backend = (backend or "auto").lower()
    if backend == "synthetic":
        return SyntheticGrabber()
    if backend in ("auto", "dxcam"):
        try:
            g = DXCamGrabber()
            log.info("capture backend: dxcam (DXGI desktop duplication)")
            return g
        except Exception as e:  # not installed / not Windows
            if backend == "dxcam":
                raise
            log.debug("dxcam unavailable (%s); using mss", e)
    g2 = MSSGrabber()
    log.info("capture backend: mss")
    return g2
