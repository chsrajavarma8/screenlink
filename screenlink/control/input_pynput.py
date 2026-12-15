"""Cross-platform input via ``pynput`` (Linux X11, macOS; also works on Windows).

* Linux: requires an X11 session (Xorg). Under Wayland, synthetic input is
  blocked for security; use an X11 login or XWayland-only apps (see docs).
* macOS: the Python/terminal app needs *Accessibility* permission, otherwise
  events are silently dropped. Coordinates are logical points (mss on macOS
  also returns points for monitor geometry, so mapping matches).
"""
from __future__ import annotations


from .input_base import InputBackend

_KEYMAP = {
    "ctrl": "ctrl", "ctrl_r": "ctrl_r", "shift": "shift", "shift_r": "shift_r", "alt": "alt",
    "alt_r": "alt_r", "win": "cmd", "win_r": "cmd_r", "enter": "enter", "escape": "esc",
    "tab": "tab", "backspace": "backspace", "delete": "delete", "insert": "insert",
    "home": "home", "end": "end", "pageup": "page_up", "pagedown": "page_down", "left": "left",
    "right": "right", "up": "up", "down": "down", "space": "space", "capslock": "caps_lock",
    "printscreen": "print_screen", "pause": "pause", "apps": "menu", "numlock": "num_lock",
    "scrolllock": "scroll_lock", "volumeup": "media_volume_up", "volumedown": "media_volume_down",
    "volumemute": "media_volume_mute", "mediaplay": "media_play_pause", "medianext": "media_next",
    "mediaprev": "media_previous",
    **{f"f{i}": f"f{i}" for i in range(1, 25)},
}


class PynputInput(InputBackend):
    name = "pynput"

    def __init__(self) -> None:
        super().__init__()
        from pynput import keyboard, mouse
        self._kb_mod = keyboard
        self._ms_mod = mouse
        self._kb = keyboard.Controller()
        self._ms = mouse.Controller()
        self._acc = [0.0, 0.0]  # fractional scroll accumulator

    def _resolve_key(self, key: str):
        if key in _KEYMAP:
            k = getattr(self._kb_mod.Key, _KEYMAP[key], None)
            if k is None:
                raise ValueError(f"key {key!r} not available on this platform")
            return k
        return key  # single character

    def _resolve_button(self, button: str):
        b = getattr(self._ms_mod.Button, button, None)
        if b is None:
            raise ValueError(f"mouse button {button!r} not available on this platform")
        return b

    def _move_abs(self, x: int, y: int) -> None:
        self._ms.position = (int(x), int(y))

    def _move_rel(self, dx: int, dy: int) -> None:
        self._ms.move(int(dx), int(dy))

    def _button(self, button: str, down: bool) -> None:
        b = self._resolve_button(button)
        (self._ms.press if down else self._ms.release)(b)

    def _scroll(self, dx: float, dy: float) -> None:
        self._acc[0] += dx
        self._acc[1] += -dy  # pynput: positive dy scrolls up
        ix, iy = int(self._acc[0]), int(self._acc[1])
        self._acc[0] -= ix
        self._acc[1] -= iy
        if ix or iy:
            self._ms.scroll(ix, iy)

    def _key(self, key: str, down: bool) -> None:
        k = self._resolve_key(key)
        (self._kb.press if down else self._kb.release)(k)

    def _type_text(self, text: str) -> None:
        self._kb.type(text)

    def position(self) -> tuple[int, int]:
        x, y = self._ms.position
        return int(x), int(y)
