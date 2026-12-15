"""Windows window management via user32/dwmapi (ctypes).

* Geometry uses DWM *extended frame bounds* (the visible window edge), and
  compensates for Windows 10/11's invisible resize borders when moving, so
  snapped windows sit flush against each other and screen edges.
* Windows that are "cloaked" (UWP background windows, windows on other virtual
  desktops) are hidden from the list by default.
* Virtual desktops: Windows has no public API to switch to desktop *N* or move
  a window between desktops; the dispatcher falls back to Ctrl+Win+Left/Right.
"""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

from ..platform_utils import enable_dpi_awareness
from .windows_base import WindowInfo, WindowManager

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi: ctypes.WinDLL | None
try:
    dwmapi = ctypes.WinDLL("dwmapi")
except OSError:  # pragma: no cover
    dwmapi = None

HWND = wintypes.HWND
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, HWND, wintypes.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                     ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
GW_OWNER = 4
SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE, SW_SHOW = 6, 3, 9, 5
WM_CLOSE = 0x0010
SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x0004, 0x0010, 0x0020
DWMWA_EXTENDED_FRAME_BOUNDS, DWMWA_CLOAKED = 9, 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MONITOR_DEFAULTTONEAREST = 2
VK_MENU, KEYEVENTF_KEYUP = 0x12, 0x2


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


_sigs = {
    "EnumWindows": ((WNDENUMPROC, wintypes.LPARAM), wintypes.BOOL),
    "IsWindowVisible": ((HWND,), wintypes.BOOL),
    "IsWindow": ((HWND,), wintypes.BOOL),
    "IsIconic": ((HWND,), wintypes.BOOL),
    "IsZoomed": ((HWND,), wintypes.BOOL),
    "GetWindowTextLengthW": ((HWND,), ctypes.c_int),
    "GetWindowTextW": ((HWND, wintypes.LPWSTR, ctypes.c_int), ctypes.c_int),
    "GetWindowThreadProcessId": ((HWND, ctypes.POINTER(wintypes.DWORD)), wintypes.DWORD),
    "GetWindowRect": ((HWND, ctypes.POINTER(wintypes.RECT)), wintypes.BOOL),
    "GetForegroundWindow": ((), HWND),
    "SetForegroundWindow": ((HWND,), wintypes.BOOL),
    "BringWindowToTop": ((HWND,), wintypes.BOOL),
    "ShowWindow": ((HWND, ctypes.c_int), wintypes.BOOL),
    "PostMessageW": ((HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM), wintypes.BOOL),
    "SetWindowPos": ((HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT),
                     wintypes.BOOL),
    "GetWindow": ((HWND, wintypes.UINT), HWND),
    "GetWindowLongW": ((HWND, ctypes.c_int), ctypes.c_long),
    "EnumDisplayMonitors": ((wintypes.HDC, ctypes.c_void_p, MONITORENUMPROC, wintypes.LPARAM), wintypes.BOOL),
    "GetMonitorInfoW": ((wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)), wintypes.BOOL),
    "MonitorFromWindow": ((HWND, wintypes.DWORD), wintypes.HMONITOR),
    "AttachThreadInput": ((wintypes.DWORD, wintypes.DWORD, wintypes.BOOL), wintypes.BOOL),
    "keybd_event": ((wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t), None),
}
for _n, (_a, _r) in _sigs.items():
    _f = getattr(user32, _n)
    _f.argtypes = _a
    _f.restype = _r
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD))
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
if dwmapi is not None:
    dwmapi.DwmGetWindowAttribute.argtypes = (HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long


def _hwnd(wid) -> int:
    try:
        h = int(str(wid), 0)
    except ValueError:
        raise KeyError(f"bad window id {wid!r}") from None
    if not user32.IsWindow(h):
        raise KeyError(f"window {wid} not found")
    return h


def _rect_tuple(r: wintypes.RECT):
    return r.left, r.top, r.right - r.left, r.bottom - r.top


class Win32WindowManager(WindowManager):
    name = "windows"

    def __init__(self, include_cloaked: bool = False) -> None:
        enable_dpi_awareness()
        self.include_cloaked = include_cloaked
        self._proc_cache: dict[int, str] = {}

    # ---- helpers ------------------------------------------------------
    def _title(self, h: int) -> str:
        n = user32.GetWindowTextLengthW(h)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(h, buf, n + 1)
        return buf.value

    def _pid(self, h: int) -> int:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        return pid.value

    def _process_name(self, pid: int) -> str:
        if pid in self._proc_cache:
            return self._proc_cache[pid]
        name = ""
        hp = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if hp:
            try:
                size = wintypes.DWORD(1024)
                buf = ctypes.create_unicode_buffer(size.value)
                if kernel32.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(size)):
                    name = os.path.basename(buf.value)
            finally:
                kernel32.CloseHandle(hp)
        if len(self._proc_cache) > 512:
            self._proc_cache.clear()
        self._proc_cache[pid] = name
        return name

    def _cloaked(self, h: int) -> bool:
        if dwmapi is None:
            return False
        val = ctypes.c_int(0)
        dwmapi.DwmGetWindowAttribute(h, DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val))
        return val.value != 0

    def _frame(self, h: int) -> wintypes.RECT:
        r = wintypes.RECT()
        if dwmapi is not None and dwmapi.DwmGetWindowAttribute(
                h, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)) == 0:
            return r
        user32.GetWindowRect(h, ctypes.byref(r))
        return r

    def _monitors(self) -> list[tuple]:
        out: list[tuple] = []

        def cb(hmon, hdc, lprect, lparam):
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
            out.append((hmon, _rect_tuple(mi.rcMonitor), _rect_tuple(mi.rcWork)))
            return True

        user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
        return out

    def _is_app_window(self, h: int) -> bool:
        if not user32.IsWindowVisible(h) or user32.GetWindow(h, GW_OWNER):
            return False
        ex = user32.GetWindowLongW(h, GWL_EXSTYLE)
        if ex & WS_EX_TOOLWINDOW or ex & WS_EX_NOACTIVATE:
            return False
        if not self._title(h):
            return False
        return self.include_cloaked or not self._cloaked(h)

    # ---- WindowManager API ---------------------------------------------
    def list_windows(self) -> list[WindowInfo]:
        handles: list[int] = []

        def cb(h, _):
            if self._is_app_window(h):
                handles.append(h)
            return True

        user32.EnumWindows(WNDENUMPROC(cb), 0)
        fg = user32.GetForegroundWindow()
        mons = self._monitors()
        hmon_index = {m[0]: i + 1 for i, m in enumerate(mons)}
        out = []
        for h in handles:
            r = self._frame(h)
            pid = self._pid(h)
            out.append(WindowInfo(
                id=hex(h), title=self._title(h), process=self._process_name(pid), pid=pid,
                x=r.left, y=r.top, width=r.right - r.left, height=r.bottom - r.top,
                minimized=bool(user32.IsIconic(h)), maximized=bool(user32.IsZoomed(h)),
                focused=(h == fg),
                monitor=hmon_index.get(user32.MonitorFromWindow(h, MONITOR_DEFAULTTONEAREST)),
            ))
        return out

    def work_areas(self) -> list[dict[str, int]]:
        return [dict(zip(("left", "top", "width", "height"), m[2], strict=True)) for m in self._monitors()]

    def focus(self, wid: str) -> None:
        h = _hwnd(wid)
        if user32.IsIconic(h):
            user32.ShowWindow(h, SW_RESTORE)
        fg = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = bool(fg_tid and fg_tid != cur_tid and user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            user32.BringWindowToTop(h)
            ok = user32.SetForegroundWindow(h)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        if not ok or user32.GetForegroundWindow() != h:
            # Foreground-lock workaround: a synthetic Alt tap makes us the last
            # input source, which Windows requires to allow SetForegroundWindow.
            user32.keybd_event(VK_MENU, 0, 0, 0)
            user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
            user32.SetForegroundWindow(h)

    def minimize(self, wid: str) -> None:
        user32.ShowWindow(_hwnd(wid), SW_MINIMIZE)

    def maximize(self, wid: str) -> None:
        user32.ShowWindow(_hwnd(wid), SW_MAXIMIZE)

    def restore(self, wid: str) -> None:
        user32.ShowWindow(_hwnd(wid), SW_RESTORE)

    def close(self, wid: str) -> None:
        user32.PostMessageW(_hwnd(wid), WM_CLOSE, 0, 0)

    def set_rect(self, wid: str, x: int, y: int, w: int, h: int) -> None:
        hw = _hwnd(wid)
        if user32.IsZoomed(hw) or user32.IsIconic(hw):
            user32.ShowWindow(hw, SW_RESTORE)
        outer = wintypes.RECT()
        user32.GetWindowRect(hw, ctypes.byref(outer))
        vis = self._frame(hw)
        dl, dt = vis.left - outer.left, vis.top - outer.top
        dr, db = outer.right - vis.right, outer.bottom - vis.bottom
        if not user32.SetWindowPos(hw, None, int(x) - dl, int(y) - dt, int(w) + dl + dr, int(h) + dt + db,
                                   SWP_NOZORDER | SWP_NOACTIVATE):
            raise OSError(f"SetWindowPos failed ({ctypes.get_last_error()}); window may be elevated")
