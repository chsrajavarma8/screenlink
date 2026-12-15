"""Small cross-platform helpers (DPI awareness, OS detection)."""
from __future__ import annotations

import logging
import os
import sys

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

_dpi_done = False


def enable_dpi_awareness() -> str:
    """Make Windows report *physical* pixels so capture and input coordinates agree.

    Without this, on a 150% display Windows virtualises coordinates for the
    process and clicks land in the wrong place. Must run before any window or
    capture call. Returns a description of the mode set.
    """
    global _dpi_done
    if not IS_WINDOWS:
        return "n/a"
    if _dpi_done:
        return "already-set"
    import ctypes
    _dpi_done = True
    try:
        # Per-monitor v2 (Win10 1703+)
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "per-monitor-v2"
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "per-monitor"
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return "system"
    except (AttributeError, OSError):
        return "unaware"


def session_type() -> str:
    """'wayland', 'x11', 'windows', 'macos' or 'unknown'."""
    if IS_WINDOWS:
        return "windows"
    if IS_MAC:
        return "macos"
    st = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if st in ("wayland", "x11"):
        return st
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "unknown"


def platform_warnings() -> list[str]:
    out: list[str] = []
    st = session_type()
    if st == "wayland":
        out.append("Wayland session detected: screen capture via mss/X11 and synthetic input are "
                   "restricted. Log in with an 'X11/Xorg' session for full control (see docs/PLATFORMS.md).")
    if IS_MAC:
        out.append("macOS: grant Screen Recording AND Accessibility permission to your terminal/Python "
                   "(System Settings > Privacy & Security), then restart the terminal.")
    return out
