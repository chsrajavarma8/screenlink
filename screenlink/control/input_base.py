"""Input injection abstraction.

Backends implement a handful of primitives; this base class builds clicks,
multi-clicks, smooth drags, hotkeys and the "release everything" safety net on
top of them and tracks held keys/buttons so nothing is left stuck down when a
client disconnects or the panic switch fires.

Scroll convention: ``dy > 0`` scrolls content *down* (browser ``deltaY``
convention), ``dx > 0`` scrolls right; units are wheel notches (fractional ok).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from .keys import normalize_key, parse_combo

log = logging.getLogger(__name__)

BUTTONS = ("left", "right", "middle", "x1", "x2")


class InputBackend:
    name = "base"

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._held_keys: list[str] = []
        self._held_buttons: set[str] = set()
        self._lock = threading.RLock()
        self._sleep = sleep

    # ---- primitives (backend specific) --------------------------------
    def _move_abs(self, x: int, y: int) -> None:
        raise NotImplementedError

    def _move_rel(self, dx: int, dy: int) -> None:
        raise NotImplementedError

    def _button(self, button: str, down: bool) -> None:
        raise NotImplementedError

    def _scroll(self, dx: float, dy: float) -> None:
        raise NotImplementedError

    def _key(self, key: str, down: bool) -> None:
        raise NotImplementedError

    def _type_text(self, text: str) -> None:
        raise NotImplementedError

    def position(self) -> tuple[int, int]:
        raise NotImplementedError

    # ---- public API ----------------------------------------------------
    def move(self, x: int, y: int) -> None:
        self._move_abs(int(x), int(y))

    def move_rel(self, dx: int, dy: int) -> None:
        if dx or dy:
            self._move_rel(int(dx), int(dy))

    def button(self, button: str, action: str = "click", count: int = 1,
               pos: tuple[int, int] | None = None, interval: float = 0.03) -> None:
        if button not in BUTTONS:
            raise ValueError(f"unknown button {button!r}")
        with self._lock:
            if pos is not None:
                self._move_abs(*pos)
            if action == "down":
                self._button(button, True)
                self._held_buttons.add(button)
            elif action == "up":
                self._button(button, False)
                self._held_buttons.discard(button)
            elif action == "click":
                for i in range(max(1, min(3, int(count)))):
                    if i:
                        self._sleep(interval)
                    self._button(button, True)
                    self._button(button, False)
            else:
                raise ValueError(f"unknown button action {action!r}")

    def drag(self, start: tuple[int, int], end: tuple[int, int], button: str = "left",
             duration_ms: int = 300, steps: int | None = None) -> None:
        """Smooth drag: ease-in-out interpolation at ~120 Hz."""
        duration = max(0.0, duration_ms / 1000.0)
        n = steps or max(2, int(duration * 120))
        with self._lock:
            self._move_abs(*start)
            self._sleep(0.02)
            self._button(button, True)
            self._held_buttons.add(button)
            try:
                for i in range(1, n + 1):
                    t = i / n
                    e = t * t * (3 - 2 * t)  # smoothstep
                    x = round(start[0] + (end[0] - start[0]) * e)
                    y = round(start[1] + (end[1] - start[1]) * e)
                    self._move_abs(x, y)
                    if duration:
                        self._sleep(duration / n)
                self._sleep(0.02)
            finally:
                self._button(button, False)
                self._held_buttons.discard(button)

    def scroll(self, dx: float = 0.0, dy: float = 0.0, pos: tuple[int, int] | None = None) -> None:
        if pos is not None:
            self._move_abs(*pos)
        if dx or dy:
            self._scroll(float(dx), float(dy))

    def key(self, key: str, action: str = "press") -> None:
        k = normalize_key(key)
        with self._lock:
            if action in ("down", "press"):
                self._key(k, True)
                if action == "down" and k not in self._held_keys:
                    self._held_keys.append(k)
            if action in ("up", "press"):
                self._key(k, False)
                if k in self._held_keys:
                    self._held_keys.remove(k)
            if action not in ("down", "up", "press"):
                raise ValueError(f"unknown key action {action!r}")

    def hotkey(self, combo, hold_ms: int = 30) -> None:
        keys = parse_combo(combo)
        with self._lock:
            pressed: list[str] = []
            try:
                for k in keys:
                    self._key(k, True)
                    pressed.append(k)
                    self._sleep(0.008)
                if hold_ms:
                    self._sleep(hold_ms / 1000.0)
            finally:
                for k in reversed(pressed):
                    self._key(k, False)

    def type_text(self, text: str) -> None:
        if text:
            with self._lock:
                self._type_text(text)

    def release_all(self) -> list[str]:
        """Release every key/button we believe is held. Safe to call any time."""
        released: list[str] = []
        with self._lock:
            for k in reversed(list(self._held_keys)):
                try:
                    self._key(k, False)
                    released.append(k)
                except Exception as e:  # pragma: no cover
                    log.debug("release %s failed: %s", k, e)
            self._held_keys.clear()
            for b in list(self._held_buttons):
                try:
                    self._button(b, False)
                    released.append(f"mouse:{b}")
                except Exception as e:  # pragma: no cover
                    log.debug("release %s failed: %s", b, e)
            self._held_buttons.clear()
        return released

    @property
    def held(self) -> dict:
        return {"keys": list(self._held_keys), "buttons": sorted(self._held_buttons)}


class NullInput(InputBackend):
    """Records events instead of injecting them (tests, headless, dry-run)."""
    name = "null"

    def __init__(self, sleep: Callable[[float], None] = lambda s: None) -> None:
        super().__init__(sleep)
        self.events: list[tuple] = []
        self._pos = (0, 0)

    def _move_abs(self, x, y):
        self._pos = (x, y)
        self.events.append(("move", x, y))

    def _move_rel(self, dx, dy):
        self._pos = (self._pos[0] + dx, self._pos[1] + dy)
        self.events.append(("move_rel", dx, dy))

    def _button(self, button, down):
        self.events.append(("button", button, down))

    def _scroll(self, dx, dy):
        self.events.append(("scroll", dx, dy))

    def _key(self, key, down):
        self.events.append(("key", key, down))

    def _type_text(self, text):
        self.events.append(("text", text))

    def position(self):
        return self._pos


def create_input_backend(name: str = "auto") -> InputBackend:
    from ..platform_utils import IS_WINDOWS
    name = (name or "auto").lower()
    if name == "null":
        return NullInput()
    if name == "windows" or (name == "auto" and IS_WINDOWS):
        from .input_windows import WindowsInput
        return WindowsInput()
    from .input_pynput import PynputInput
    return PynputInput()
