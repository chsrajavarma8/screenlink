"""Auto-quality ("lag guard").

When the per-frame cost (encode + send) exceeds the frame budget of the target
FPS (33.3 ms at 30 FPS, 16.7 ms at 60 FPS), step quality down first, then
resolution. When there's lots of headroom for a sustained period, step back up
towards the user's chosen baseline. Never exceeds the baseline, so the manual
setting is always the ceiling; disabling the guard restores it immediately.
"""
from __future__ import annotations

from dataclasses import dataclass

# Scale ladder: after 75% every step is an exact integer factor, which the scaler
# handles with a fast box reduce (~3 ms) instead of a full resample.
SCALE_LADDER = (1.0, 0.75, 0.5, 1 / 3, 0.25)


@dataclass
class GuardState:
    quality: int
    scale: float
    level: int = 0          # 0 = baseline, higher = more degraded
    last_action: str = "none"


class LagGuard:
    def __init__(self, fps: float, quality: int, scale: float, min_quality: int = 35,
                 min_scale: float = 0.35, enabled: bool = True, window: int = 15,
                 high: float = 0.85, low: float = 0.45, recover_windows: int = 4) -> None:
        self.enabled = enabled
        self.min_quality = min_quality
        self.min_scale = min_scale
        self.window = window
        self.high = high
        self.low = low
        self.recover_windows = recover_windows
        self._samples: list[float] = []
        self._calm = 0
        self.set_baseline(fps, quality, scale)

    def set_baseline(self, fps: float, quality: int, scale: float) -> None:
        self.budget_ms = 1000.0 / max(1.0, fps)
        self.base_quality = int(quality)
        self.base_scale = float(scale)
        self.state = GuardState(self.base_quality, self.base_scale)
        self._samples.clear()
        self._calm = 0

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if not enabled:
            self.state = GuardState(self.base_quality, self.base_scale, 0, "disabled")

    def effective(self) -> tuple[int, float]:
        if not self.enabled:
            return self.base_quality, self.base_scale
        return self.state.quality, self.state.scale

    def observe(self, cost_ms: float) -> bool:
        """Feed one frame's encode+send cost. Returns True when settings changed."""
        if not self.enabled:
            return False
        self._samples.append(cost_ms)
        if len(self._samples) < self.window:
            return False
        avg = sum(self._samples) / len(self._samples)
        self._samples.clear()
        if avg > self.high * self.budget_ms:
            self._calm = 0
            return self._step_down()
        if avg < self.low * self.budget_ms:
            self._calm += 1
            if self._calm >= self.recover_windows:
                self._calm = 0
                return self._step_up()
        else:
            self._calm = 0
        return False

    def _step_down(self) -> bool:
        s = self.state
        if s.quality - 10 >= self.min_quality:
            s.quality -= 10
        elif any(v < s.scale - 1e-6 and v >= self.min_scale - 1e-6 for v in SCALE_LADDER):
            s.scale = next(v for v in SCALE_LADDER if v < s.scale - 1e-6)
        else:
            s.last_action = "floor"
            return False
        s.level += 1
        s.last_action = "down"
        return True

    def _step_up(self) -> bool:
        s = self.state
        if s.scale < self.base_scale - 1e-6:
            bigger = [v for v in SCALE_LADDER if s.scale + 1e-6 < v <= self.base_scale + 1e-6]
            s.scale = min(bigger) if bigger else self.base_scale
        elif s.quality < self.base_quality:
            s.quality = min(self.base_quality, s.quality + 10)
        else:
            return False
        s.level = max(0, s.level - 1)
        s.last_action = "up"
        return True
