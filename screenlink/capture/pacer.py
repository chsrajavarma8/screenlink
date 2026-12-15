"""Monotonic-clock frame pacing.

The pacer schedules frames on a fixed grid (``t0 + n * interval``) so jitter in
one frame does not shift all later frames. If the loop falls more than one
interval behind (e.g. a slow capture), it *skips* the missed ticks instead of
bursting to catch up -- bursting is exactly what builds latency.
"""
from __future__ import annotations

import threading
import time
from typing import Callable


class FramePacer:
    def __init__(self, fps: float, clock: Callable[[], float] = time.perf_counter,
                 sleep: Callable[[float], None] | None = None) -> None:
        self._clock = clock
        self._sleep = sleep or time.sleep
        self._lock = threading.Lock()
        self.missed_ticks = 0
        self._interval = 1.0
        self.set_fps(fps)
        self._next = self._clock()

    @property
    def fps(self) -> float:
        return 1.0 / self._interval

    @property
    def interval(self) -> float:
        return self._interval

    def set_fps(self, fps: float) -> None:
        if fps <= 0:
            raise ValueError("fps must be > 0")
        with self._lock:
            self._interval = 1.0 / float(fps)
            # Re-anchor so a 60->30 switch takes effect immediately.
            self._next = self._clock() + self._interval

    def reset(self) -> None:
        with self._lock:
            self._next = self._clock()

    def next_delay(self) -> float:
        """Seconds until the next tick (<= 0 means due now). Advances the schedule."""
        with self._lock:
            now = self._clock()
            delay = self._next - now
            if delay < -self._interval:
                # Fell behind by >= 1 full frame: drop the missed ticks.
                behind = int(-delay / self._interval)
                self.missed_ticks += behind
                self._next += behind * self._interval
                delay = self._next - now
            self._next += self._interval
            return delay

    def wait(self, stop: threading.Event | None = None) -> bool:
        """Block until the next tick. Returns False if ``stop`` was set."""
        delay = self.next_delay()
        if delay > 0:
            target = self._clock() + delay
            if stop is not None:
                # Coarse wait on the event, then yield-spin the last ~1.5 ms for
                # precision (Windows sleep granularity can be 1-15 ms).
                coarse = delay - 0.0015
                if coarse > 0 and stop.wait(coarse):
                    return False
                while self._clock() < target:
                    if stop.is_set():
                        return False
                    self._sleep(0)
            else:
                self._sleep(delay)
        return not (stop is not None and stop.is_set())


class RateMeter:
    """Counts events and reports the rate over a sliding window."""

    def __init__(self, window_s: float = 1.0, clock: Callable[[], float] = time.perf_counter) -> None:
        self.window_s = window_s
        self._clock = clock
        self._events: list[tuple[float, float]] = []

    def add(self, amount: float = 1.0) -> None:
        now = self._clock()
        self._events.append((now, amount))
        self._trim(now)

    def _trim(self, now: float) -> None:
        cutoff = now - self.window_s
        i = 0
        while i < len(self._events) and self._events[i][0] < cutoff:
            i += 1
        if i:
            del self._events[:i]

    def rate(self) -> float:
        now = self._clock()
        self._trim(now)
        return sum(a for _, a in self._events) / self.window_s
