"""Window-manager abstraction shared by the OS backends.

Monitor indices match mss: ``1..N`` for physical monitors (0 is unused here).
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from typing import Any

from .layouts import Rect, area_containing, relocate_rect, snap_rect, tile_rects

log = logging.getLogger(__name__)


class NotSupported(RuntimeError):
    """Raised when the OS/backend can't do an operation (e.g. Wayland)."""


@dataclass
class WindowInfo:
    id: str
    title: str
    process: str = ""
    pid: int = 0
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    minimized: bool = False
    maximized: bool = False
    focused: bool = False
    monitor: int | None = None
    workspace: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class WindowManager:
    name = "base"

    # ---- backend primitives -------------------------------------------
    def list_windows(self) -> list[WindowInfo]:
        raise NotImplementedError

    def work_areas(self) -> list[dict[str, int]]:
        """Usable area (minus taskbar/dock) of each monitor, index 0 == monitor 1."""
        raise NotImplementedError

    def focus(self, wid: str) -> None:
        raise NotImplementedError

    def minimize(self, wid: str) -> None:
        raise NotImplementedError

    def maximize(self, wid: str) -> None:
        raise NotImplementedError

    def restore(self, wid: str) -> None:
        raise NotImplementedError

    def close(self, wid: str) -> None:
        raise NotImplementedError

    def set_rect(self, wid: str, x: int, y: int, w: int, h: int) -> None:
        raise NotImplementedError

    def list_workspaces(self) -> list[dict[str, Any]]:
        raise NotSupported("workspaces are not exposed by this backend")

    def switch_workspace(self, index: int) -> None:
        raise NotSupported("workspace switching by index is not supported by this backend")

    def move_to_workspace(self, wid: str, index: int) -> None:
        raise NotSupported("moving windows between workspaces is not supported by this backend")

    # ---- generic operations built on the primitives -------------------
    def get(self, wid: str) -> WindowInfo:
        for w in self.list_windows():
            if w.id == str(wid):
                return w
        raise KeyError(f"window {wid} not found")

    def move(self, wid: str, x: int, y: int) -> None:
        w = self.get(wid)
        self.set_rect(wid, x, y, w.width, w.height)

    def resize(self, wid: str, width: int, height: int) -> None:
        w = self.get(wid)
        self.set_rect(wid, w.x, w.y, width, height)

    def _area_for(self, w: WindowInfo, monitor: int | None) -> dict[str, int]:
        areas = self.work_areas()
        if not areas:
            raise NotSupported("no monitor information")
        if monitor is not None:
            if not (1 <= monitor <= len(areas)):
                raise ValueError(f"monitor must be 1..{len(areas)}")
            return areas[monitor - 1]
        idx = area_containing(areas, w.x + w.width // 2, w.y + w.height // 2)
        return areas[idx if idx is not None else 0]

    def snap(self, wid: str, layout: str, monitor: int | None = None, cols: int = 2,
             rows: int = 2, cell: int = 0, gap: int = 0) -> Rect:
        w = self.get(wid)
        area = self._area_for(w, monitor)
        rect = snap_rect(area, layout, cols, rows, cell, gap)
        if w.minimized or w.maximized:
            self.restore(wid)
        if layout == "full":
            self.maximize(wid) if monitor is None else self.set_rect(wid, *rect)
        else:
            self.set_rect(wid, *rect)
        return rect

    def move_to_monitor(self, wid: str, monitor: int) -> Rect:
        w = self.get(wid)
        areas = self.work_areas()
        if not (1 <= monitor <= len(areas)):
            raise ValueError(f"monitor must be 1..{len(areas)}")
        src = self._area_for(w, None)
        was_max = w.maximized
        if w.maximized or w.minimized:
            self.restore(wid)
            w = self.get(wid)
        rect = relocate_rect((w.x, w.y, w.width, w.height), src, areas[monitor - 1])
        self.set_rect(wid, *rect)
        if was_max:
            self.maximize(wid)
        return rect

    def tile(self, wids: list[str], monitor: int = 1, mode: str = "grid", gap: int = 0) -> list[Rect]:
        areas = self.work_areas()
        area = areas[max(0, min(len(areas) - 1, monitor - 1))]
        rects = tile_rects(area, len(wids), mode, gap)
        for wid, r in zip(wids, rects, strict=False):
            w = self.get(wid)
            if w.minimized or w.maximized:
                self.restore(wid)
            self.set_rect(wid, *r)
        return rects

    def find(self, title: str | None = None, process: str | None = None) -> list[WindowInfo]:
        out = []
        for w in self.list_windows():
            if title and title.lower() not in w.title.lower():
                continue
            if process and process.lower() not in w.process.lower():
                continue
            out.append(w)
        return out


class NullWindowManager(WindowManager):
    """In-memory fake used by tests and on unsupported platforms."""
    name = "null"

    def __init__(self, windows: list[WindowInfo] | None = None,
                 areas: list[dict[str, int]] | None = None) -> None:
        self._w: dict[str, WindowInfo] = {w.id: w for w in (windows or [])}
        self._areas = areas or [{"left": 0, "top": 0, "width": 1920, "height": 1040}]
        self.calls: list[tuple] = []
        self.workspace = 0

    def list_windows(self):
        return [WindowInfo(**{**w.to_dict()}) for w in self._w.values()]

    def work_areas(self):
        return [dict(a) for a in self._areas]

    def _req(self, wid):
        if str(wid) not in self._w:
            raise KeyError(f"window {wid} not found")
        return self._w[str(wid)]

    def focus(self, wid):
        self._req(wid)
        for w in self._w.values():
            w.focused = w.id == str(wid)
        self.calls.append(("focus", wid))

    def minimize(self, wid):
        self._req(wid).minimized = True
        self.calls.append(("minimize", wid))

    def maximize(self, wid):
        w = self._req(wid)
        w.maximized, w.minimized = True, False
        self.calls.append(("maximize", wid))

    def restore(self, wid):
        w = self._req(wid)
        w.maximized = w.minimized = False
        self.calls.append(("restore", wid))

    def close(self, wid):
        self._req(wid)
        del self._w[str(wid)]
        self.calls.append(("close", wid))

    def set_rect(self, wid, x, y, w, h):
        win = self._req(wid)
        win.x, win.y, win.width, win.height = int(x), int(y), int(w), int(h)
        self.calls.append(("set_rect", wid, x, y, w, h))

    def list_workspaces(self):
        return [{"index": i, "name": f"Desktop {i + 1}", "current": i == self.workspace} for i in range(4)]

    def switch_workspace(self, index):
        self.workspace = int(index)
        self.calls.append(("switch_workspace", index))


def create_window_manager(name: str = "auto") -> WindowManager:
    from ..platform_utils import IS_LINUX, IS_MAC, IS_WINDOWS
    name = (name or "auto").lower()
    try:
        if name == "null":
            return NullWindowManager()
        if name == "windows" or (name == "auto" and IS_WINDOWS):
            from .windows_win32 import Win32WindowManager
            return Win32WindowManager()
        if name == "macos" or (name == "auto" and IS_MAC):
            from .windows_macos import MacWindowManager
            return MacWindowManager()
        if name == "linux" or (name == "auto" and IS_LINUX):
            from .windows_linux import LinuxWindowManager
            return LinuxWindowManager()
    except Exception as e:
        if name != "auto":
            raise
        log.warning("window manager backend unavailable (%s); window control disabled", e)
    return NullWindowManager()
