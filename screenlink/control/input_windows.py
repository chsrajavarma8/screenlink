"""Windows input injection via ``SendInput`` (ctypes, no extra dependencies).

Notes
-----
* The process is made per-monitor DPI aware (platform_utils) so the absolute
  coordinates computed from mss captures are *physical* pixels and match
  ``SetCursorPos`` exactly on scaled (125%/150%) displays.
* UIPI: a non-elevated process cannot inject input into elevated windows
  (Task Manager, UAC-prompted apps). Run ScreenLink as Administrator if you
  need to control those. The secure desktop (UAC prompt, Ctrl+Alt+Del, lock
  screen) can never receive injected input.
* Keys are sent with both the virtual-key and hardware scan code so games and
  remote-desktop apps that read scan codes also work.
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from ..platform_utils import enable_dpi_awareness
from .input_base import InputBackend

user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, KEYEVENTF_SCANCODE = 0x1, 0x2, 0x4, 0x8
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
WHEEL_DELTA = 120

BUTTON_FLAGS = {
    "left": (0x0002, 0x0004, 0), "right": (0x0008, 0x0010, 0), "middle": (0x0020, 0x0040, 0),
    "x1": (0x0080, 0x0100, 1), "x2": (0x0080, 0x0100, 2),
}

VK = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "shift": 0x10, "ctrl": 0x11, "alt": 0x12,
    "pause": 0x13, "capslock": 0x14, "escape": 0x1B, "space": 0x20, "pageup": 0x21,
    "pagedown": 0x22, "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27,
    "down": 0x28, "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E, "win": 0x5B,
    "win_r": 0x5C, "apps": 0x5D, "numlock": 0x90, "scrolllock": 0x91, "shift_r": 0xA1,
    "ctrl_r": 0xA3, "alt_r": 0xA5, "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "medianext": 0xB0, "mediaprev": 0xB1, "mediaplay": 0xB3,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
}
EXTENDED = {"insert", "delete", "home", "end", "pageup", "pagedown", "left", "right", "up", "down",
            "numlock", "printscreen", "apps", "win", "win_r", "ctrl_r", "alt_r",
            "volumemute", "volumedown", "volumeup", "medianext", "mediaprev", "mediaplay"}

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.VkKeyScanW.argtypes = (wintypes.WCHAR,)
user32.VkKeyScanW.restype = ctypes.c_short


def _send(inputs: list[INPUT]) -> None:
    if not inputs:
        return
    arr = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        err = ctypes.get_last_error()
        raise OSError(f"SendInput injected {sent}/{len(inputs)} events (error {err}); "
                      "target may be elevated (UIPI) or on the secure desktop")


def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    i = INPUT(type=INPUT_MOUSE)
    i.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    return i


def _kbd(vk: int, scan: int, flags: int) -> INPUT:
    i = INPUT(type=INPUT_KEYBOARD)
    i.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


class WindowsInput(InputBackend):
    name = "windows"

    def __init__(self) -> None:
        super().__init__()
        enable_dpi_awareness()

    def _move_abs(self, x: int, y: int) -> None:
        if not user32.SetCursorPos(int(x), int(y)):
            raise OSError(f"SetCursorPos failed ({ctypes.get_last_error()})")

    def _move_rel(self, dx: int, dy: int) -> None:
        _send([_mouse(MOUSEEVENTF_MOVE, dx, dy)])

    def _button(self, button: str, down: bool) -> None:
        dn, up, data = BUTTON_FLAGS[button]
        _send([_mouse(dn if down else up, data=data)])

    def _scroll(self, dx: float, dy: float) -> None:
        ev = []
        if dy:
            ev.append(_mouse(MOUSEEVENTF_WHEEL, data=round(-dy * WHEEL_DELTA)))
        if dx:
            ev.append(_mouse(MOUSEEVENTF_HWHEEL, data=round(dx * WHEEL_DELTA)))
        _send(ev)

    def _key_input(self, key: str, down: bool) -> list[INPUT]:
        flags = 0 if down else KEYEVENTF_KEYUP
        if key in VK:
            vk = VK[key]
            if key in EXTENDED:
                flags |= KEYEVENTF_EXTENDEDKEY
            return [_kbd(vk, user32.MapVirtualKeyW(vk, 0) & 0xFF, flags)]
        # Single character: map via current keyboard layout, else send as Unicode.
        res = user32.VkKeyScanW(key)
        if res != -1 and (res & 0xFF) != 0xFF:
            vk = res & 0xFF
            return [_kbd(vk, user32.MapVirtualKeyW(vk, 0) & 0xFF, flags)]
        return [_kbd(0, ord(key), flags | KEYEVENTF_UNICODE)]

    def _key(self, key: str, down: bool) -> None:
        _send(self._key_input(key, down))

    def _type_text(self, text: str) -> None:
        events: list[INPUT] = []
        for ch in text.replace("\r\n", "\n"):
            if ch == "\n":
                events += self._key_input("enter", True) + self._key_input("enter", False)
                continue
            if ch == "\t":
                events += self._key_input("tab", True) + self._key_input("tab", False)
                continue
            data = ch.encode("utf-16-le")
            for j in range(0, len(data), 2):  # surrogate pairs -> two code units
                unit = int.from_bytes(data[j:j + 2], "little")
                events.append(_kbd(0, unit, KEYEVENTF_UNICODE))
                events.append(_kbd(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        # Some apps (e.g. Windows 11 Notepad) drop or repeat characters when a long burst of
        # injected Unicode keys arrives at once, so send small batches with a short gap.
        batch = 16  # 8 characters (down + up each)
        for j in range(0, len(events), batch):
            _send(events[j:j + batch])
            if j + batch < len(events):
                time.sleep(0.004)

    def position(self) -> tuple[int, int]:
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y
