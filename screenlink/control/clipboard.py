"""Text clipboard access + change watcher.

* Windows: Win32 clipboard API through ctypes (CF_UNICODETEXT).
* macOS:   pbcopy / pbpaste.
* Linux:   wl-copy / wl-paste (Wayland) or xclip / xsel (X11).
"""
from __future__ import annotations

import ctypes
import hashlib
import shutil
import subprocess
import threading
from typing import Callable

from ..platform_utils import IS_MAC, IS_WINDOWS, session_type


class ClipboardError(RuntimeError):
    pass


class Clipboard:
    def get(self) -> str:
        raise NotImplementedError

    def set(self, text: str) -> None:
        raise NotImplementedError


class MemoryClipboard(Clipboard):
    def __init__(self) -> None:
        self.text = ""

    def get(self) -> str:
        return self.text

    def set(self, text: str) -> None:
        self.text = text


class WindowsClipboard(Clipboard):
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    def __init__(self) -> None:
        from ctypes import wintypes
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.u.OpenClipboard.argtypes = (wintypes.HWND,)
        self.u.OpenClipboard.restype = wintypes.BOOL
        self.u.GetClipboardData.argtypes = (wintypes.UINT,)
        self.u.GetClipboardData.restype = wintypes.HANDLE
        self.u.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
        self.u.SetClipboardData.restype = wintypes.HANDLE
        self.u.EmptyClipboard.restype = wintypes.BOOL
        self.u.CloseClipboard.restype = wintypes.BOOL
        self.k.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
        self.k.GlobalAlloc.restype = wintypes.HGLOBAL
        self.k.GlobalLock.argtypes = (wintypes.HGLOBAL,)
        self.k.GlobalLock.restype = ctypes.c_void_p
        self.k.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
        self.k.GlobalFree.argtypes = (wintypes.HGLOBAL,)

    def _open(self) -> None:
        import time
        for _ in range(20):  # another app may hold the clipboard briefly
            if self.u.OpenClipboard(None):
                return
            time.sleep(0.01)
        raise ClipboardError("clipboard busy")

    def get(self) -> str:
        self._open()
        try:
            h = self.u.GetClipboardData(self.CF_UNICODETEXT)
            if not h:
                return ""
            p = self.k.GlobalLock(h)
            if not p:
                return ""
            try:
                return ctypes.wstring_at(p)
            finally:
                self.k.GlobalUnlock(h)
        finally:
            self.u.CloseClipboard()

    def set(self, text: str) -> None:
        data = text.encode("utf-16-le") + b"\x00\x00"
        h = self.k.GlobalAlloc(self.GMEM_MOVEABLE, len(data))
        if not h:
            raise ClipboardError("GlobalAlloc failed")
        p = self.k.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        self.k.GlobalUnlock(h)
        self._open()
        try:
            self.u.EmptyClipboard()
            if not self.u.SetClipboardData(self.CF_UNICODETEXT, h):
                self.k.GlobalFree(h)
                raise ClipboardError("SetClipboardData failed")
            # on success the system owns ``h``
        finally:
            self.u.CloseClipboard()


class CommandClipboard(Clipboard):
    def __init__(self, get_cmd: list, set_cmd: list) -> None:
        self.get_cmd, self.set_cmd = get_cmd, set_cmd

    def get(self) -> str:
        p = subprocess.run(self.get_cmd, capture_output=True, timeout=3)
        return p.stdout.decode("utf-8", "replace") if p.returncode == 0 else ""

    def set(self, text: str) -> None:
        p = subprocess.run(self.set_cmd, input=text.encode("utf-8"), capture_output=True, timeout=3)
        if p.returncode != 0:
            raise ClipboardError(p.stderr.decode("utf-8", "replace").strip() or "clipboard set failed")


def create_clipboard() -> Clipboard:
    if IS_WINDOWS:
        return WindowsClipboard()
    if IS_MAC:
        return CommandClipboard(["pbpaste"], ["pbcopy"])
    if session_type() == "wayland" and shutil.which("wl-paste"):
        return CommandClipboard(["wl-paste", "--no-newline"], ["wl-copy"])
    if shutil.which("xclip"):
        return CommandClipboard(["xclip", "-selection", "clipboard", "-o"],
                                ["xclip", "-selection", "clipboard", "-i"])
    if shutil.which("xsel"):
        return CommandClipboard(["xsel", "-b", "-o"], ["xsel", "-b", "-i"])
    return MemoryClipboard()


class ClipboardWatcher:
    """Polls the host clipboard and calls ``on_change(text)`` when it changes.
    Changes we made ourselves (from a client) are not echoed back."""

    def __init__(self, clip: Clipboard, on_change: Callable[[str], None], interval: float = 0.5,
                 max_bytes: int = 256 * 1024) -> None:
        self.clip = clip
        self.on_change = on_change
        self.interval = interval
        self.max_bytes = max_bytes
        self._stop = threading.Event()
        self._last: str | None = None
        self._thread: threading.Thread | None = None

    @staticmethod
    def _digest(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()

    def mark(self, text: str) -> None:
        self._last = self._digest(text)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        try:
            self.mark(self.clip.get())  # don't push whatever was there at startup
        except Exception:
            self._last = None
        self._thread = threading.Thread(target=self._run, name="screenlink-clipboard", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                text = self.clip.get()
            except Exception:
                continue
            d = self._digest(text)
            if d != self._last:
                self._last = d
                if text and len(text.encode("utf-8")) <= self.max_bytes:
                    self.on_change(text)
