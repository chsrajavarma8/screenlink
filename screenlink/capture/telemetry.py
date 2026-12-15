"""Rolling telemetry: per-stage timings, FPS, drops and bandwidth."""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable

from .pacer import RateMeter


class RollingStat:
    """Fixed-size window of samples with avg / p95 / max."""

    def __init__(self, size: int = 120) -> None:
        self._d: deque[float] = deque(maxlen=size)

    def add(self, v: float) -> None:
        self._d.append(float(v))

    def __len__(self) -> int:
        return len(self._d)

    @property
    def last(self) -> float:
        return self._d[-1] if self._d else 0.0

    def avg(self) -> float:
        return sum(self._d) / len(self._d) if self._d else 0.0

    def pct(self, p: float) -> float:
        if not self._d:
            return 0.0
        s = sorted(self._d)
        k = min(len(s) - 1, max(0, round(p / 100.0 * (len(s) - 1))))
        return s[k]

    def max(self) -> float:
        return max(self._d) if self._d else 0.0

    def summary(self) -> dict[str, float]:
        return {"avg": round(self.avg(), 2), "p95": round(self.pct(95), 2), "max": round(self.max(), 2)}


class Telemetry:
    STAGES = ("capture_ms", "encode_ms", "send_ms", "rtt_ms", "frame_age_ms")

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self.stats = {k: RollingStat() for k in self.STAGES}
        self.fps = RateMeter(1.0, clock)
        self.bytes = RateMeter(1.0, clock)
        self.frames_sent = 0
        self.frames_dropped = 0       # stale frames replaced before they were sent
        self.frames_unchanged = 0     # skipped by change detection
        self.partial_frames = 0
        self.bytes_total = 0
        self.target_fps = 0.0
        self.started = clock()

    def record_frame(self, nbytes: int, partial: bool = False, **timings: float) -> None:
        with self._lock:
            self.frames_sent += 1
            self.bytes_total += nbytes
            if partial:
                self.partial_frames += 1
            self.fps.add(1)
            self.bytes.add(nbytes)
            for k, v in timings.items():
                if k in self.stats and v is not None:
                    self.stats[k].add(v)

    def record(self, stage: str, value: float) -> None:
        with self._lock:
            self.stats[stage].add(value)

    def drop(self, n: int = 1) -> None:
        with self._lock:
            self.frames_dropped += n

    def unchanged(self) -> None:
        with self._lock:
            self.frames_unchanged += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            bps = self.bytes.rate()
            out: dict[str, Any] = {
                "target_fps": round(self.target_fps, 1),
                "actual_fps": round(self.fps.rate(), 1),
                "frames_sent": self.frames_sent,
                "frames_dropped": self.frames_dropped,
                "frames_unchanged": self.frames_unchanged,
                "partial_frames": self.partial_frames,
                "kbps": round(bps / 1024.0, 1),            # KiB/s
                "mbps": round(bps * 8 / 1_000_000.0, 2),   # megabits/s
                "bytes_total": self.bytes_total,
                "uptime_s": round(self._clock() - self.started, 1),
            }
            for k, st in self.stats.items():
                out[k] = st.summary()
            return out
