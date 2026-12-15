"""Safety state (view-only / panic) and the host-side panic hotkey.

PANIC (kill switch) -- triggered by the host hotkey, ``POST /api/panic``, the
UI button or the ``safety.panic`` command -- immediately:
  1. blocks every input/window command,
  2. releases all held keys and mouse buttons on the host,
  3. cancels running macros, stops streaming and disconnects every client,
  4. (``panic_action: exit``) terminates the process.
In ``lock`` mode the server keeps running but refuses connections until the
host operator resumes it locally (``POST /api/resume`` from 127.0.0.1 with the
token) or restarts it.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from ..platform_utils import IS_WINDOWS
from .keys import parse_combo

log = logging.getLogger(__name__)


class SafetyState:
    def __init__(self, input_enabled: bool = True, view_only: bool = False) -> None:
        self.input_enabled = input_enabled     # hard config switch
        self.view_only = view_only             # runtime toggle
        self.panicked = False
        self._listeners: list[Callable[[str], None]] = []
        self._lock = threading.Lock()

    @property
    def control_allowed(self) -> bool:
        return self.input_enabled and not self.view_only and not self.panicked

    def reason_blocked(self) -> str:
        if self.panicked:
            return "panic stop is active"
        if not self.input_enabled:
            return "input is disabled in the host configuration"
        if self.view_only:
            return "view-only mode is on"
        return ""

    def on_panic(self, fn: Callable[[str], None]) -> None:
        self._listeners.append(fn)

    def panic(self, source: str) -> bool:
        with self._lock:
            first = not self.panicked
            self.panicked = True
        if first:
            log.warning("PANIC STOP triggered by %s", source)
            for fn in list(self._listeners):
                try:
                    fn(source)
                except Exception:  # never let a listener stop the others
                    log.exception("panic listener failed")
        return first

    def resume(self) -> None:
        with self._lock:
            self.panicked = False
        log.warning("panic state cleared; accepting connections again")

    def status(self) -> dict:
        return {"view_only": self.view_only, "input_enabled": self.input_enabled,
                "panicked": self.panicked, "control_allowed": self.control_allowed}


# ---------------------------------------------------------------------------
# Global hotkey
# ---------------------------------------------------------------------------

_WIN_MODS = {"alt": 0x1, "ctrl": 0x2, "shift": 0x4, "win": 0x8}


class PanicHotkey:
    """System-wide hotkey. Windows: RegisterHotKey on a dedicated message-loop
    thread (no extra deps, works even when our window isn't focused).
    Elsewhere: pynput GlobalHotKeys (X11 / macOS with Accessibility permission)."""

    def __init__(self, combo: str, callback: Callable[[], Any]) -> None:
        self.combo = combo
        self.callback = callback
        self._thread: threading.Thread | None = None
        self._listener: Any = None
        self._tid = 0
        self.active = False
        self.error: str | None = None

    def start(self) -> bool:
        if not self.combo:
            return False
        try:
            keys = parse_combo(self.combo)
        except ValueError as e:
            self.error = str(e)
            return False
        if IS_WINDOWS:
            started = threading.Event()
            self._thread = threading.Thread(target=self._win_loop, args=(keys, started),
                                            name="screenlink-panic-hotkey", daemon=True)
            self._thread.start()
            started.wait(2.0)
        else:
            try:
                from pynput import keyboard
                spec = "+".join(f"<{k}>" if len(k) > 1 else k for k in
                                ("cmd" if k == "win" else k for k in keys))
                self._listener = keyboard.GlobalHotKeys({spec: self.callback})
                self._listener.daemon = True
                self._listener.start()
                self.active = True
            except Exception as e:
                self.error = f"pynput hotkey unavailable: {e}"
        if self.error:
            log.warning("panic hotkey %s not registered: %s", self.combo, self.error)
        return self.active

    def _win_loop(self, keys: list[str], started: threading.Event) -> None:
        import ctypes
        from ctypes import wintypes
        from .input_windows import VK
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32")
        mods = 0x4000  # MOD_NOREPEAT
        vk = 0
        for k in keys:
            base = k.split("_")[0]
            if base in _WIN_MODS:
                mods |= _WIN_MODS[base]
            elif k in VK:
                vk = VK[k]
            elif len(k) == 1:
                vk = user32.VkKeyScanW(ctypes.c_wchar(k)) & 0xFF
        self._tid = kernel32.GetCurrentThreadId()
        if not vk or not user32.RegisterHotKey(None, 0xB00F, mods, vk):
            self.error = f"RegisterHotKey failed (error {ctypes.get_last_error()}); combo in use?"
            started.set()
            return
        self.active = True
        started.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x0312:  # WM_HOTKEY
                    try:
                        self.callback()
                    except Exception:
                        log.exception("panic callback failed")
        finally:
            user32.UnregisterHotKey(None, 0xB00F)
            self.active = False

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
        if IS_WINDOWS and self._tid:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(self._tid, 0x0012, 0, 0)  # WM_QUIT
