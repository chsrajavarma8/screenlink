"""Linux (X11/EWMH) window management via ``wmctrl`` + ``xdotool`` + ``xprop``.

Install:  sudo apt install wmctrl xdotool x11-utils     (Debian/Ubuntu)
          sudo dnf install wmctrl xdotool xprop         (Fedora)

Works with any EWMH-compliant window manager on X11 (GNOME/Xorg, KDE/X11,
XFCE, Cinnamon, i3 partially). Under Wayland these tools only see XWayland
windows; native Wayland windows can't be enumerated or moved by third-party
apps by design (compositor-specific tools like ``swaymsg``/``hyprctl`` are
needed instead).
"""
from __future__ import annotations

import shutil
import subprocess
from typing import Any

from .windows_base import NotSupported, WindowInfo, WindowManager


def _run(*args: str, check: bool = True) -> str:
    p = subprocess.run(args, capture_output=True, text=True, timeout=5)
    if check and p.returncode != 0:
        raise RuntimeError(f"{args[0]} failed: {p.stderr.strip() or p.returncode}")
    return p.stdout


class LinuxWindowManager(WindowManager):
    name = "linux"

    def __init__(self) -> None:
        if not shutil.which("wmctrl"):
            raise NotSupported("wmctrl not found (apt install wmctrl xdotool x11-utils)")
        self.has_xdotool = bool(shutil.which("xdotool"))
        self.has_xprop = bool(shutil.which("xprop"))

    def _active(self) -> int:
        if not self.has_xdotool:
            return 0
        try:
            return int(_run("xdotool", "getactivewindow", check=False).strip() or 0)
        except ValueError:
            return 0

    def _state(self, wid: str) -> str:
        if not self.has_xprop:
            return ""
        return _run("xprop", "-id", wid, "_NET_WM_STATE", check=False)

    def list_windows(self) -> list[WindowInfo]:
        active = self._active()
        areas = self.work_areas()
        out = []
        for line in _run("wmctrl", "-lpG").splitlines():
            parts = line.split(None, 8)
            if len(parts) < 8:
                continue
            wid, desk, pid, x, y, w, h = parts[0], int(parts[1]), int(parts[2]), *map(int, parts[3:7])
            title = parts[8] if len(parts) > 8 else ""
            if desk < 0:  # sticky panels/docks
                continue
            proc = ""
            try:
                with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
                    proc = f.read().strip()
            except OSError:
                pass
            st = self._state(wid)
            mon = None
            cx, cy = x + w // 2, y + h // 2
            for i, a in enumerate(areas):
                if a["left"] <= cx < a["left"] + a["width"] and a["top"] <= cy < a["top"] + a["height"]:
                    mon = i + 1
            out.append(WindowInfo(
                id=wid, title=title, process=proc, pid=pid, x=x, y=y, width=w, height=h,
                minimized="_NET_WM_STATE_HIDDEN" in st,
                maximized="_NET_WM_STATE_MAXIMIZED_VERT" in st and "_NET_WM_STATE_MAXIMIZED_HORZ" in st,
                focused=(int(wid, 16) == active), monitor=mon, workspace=desk))
        return out

    def work_areas(self) -> list[dict[str, int]]:
        import mss
        factory = getattr(mss, "MSS", None) or mss.mss
        with factory() as s:
            mons = [{k: int(m[k]) for k in ("left", "top", "width", "height")} for m in s.monitors[1:]]
        # Subtract the global _NET_WORKAREA insets (panels) where it applies.
        try:
            wa = _run("xprop", "-root", "_NET_WORKAREA", check=False).split("=")[-1].split(",")[:4]
            wx, wy, ww, wh = (int(v) for v in wa)
            clipped = []
            for m in mons:
                lft, t = max(m["left"], wx), max(m["top"], wy)
                r = min(m["left"] + m["width"], wx + ww)
                b = min(m["top"] + m["height"], wy + wh)
                clipped.append({"left": lft, "top": t, "width": max(1, r - lft), "height": max(1, b - t)}
                               if r > lft and b > t else m)
            return clipped
        except Exception:
            return mons

    def focus(self, wid: str) -> None:
        _run("wmctrl", "-ia", wid)

    def minimize(self, wid: str) -> None:
        if not self.has_xdotool:
            raise NotSupported("minimize needs xdotool")
        _run("xdotool", "windowminimize", str(int(wid, 16)))

    def maximize(self, wid: str) -> None:
        _run("wmctrl", "-ir", wid, "-b", "add,maximized_vert,maximized_horz")

    def restore(self, wid: str) -> None:
        _run("wmctrl", "-ir", wid, "-b", "remove,maximized_vert,maximized_horz")
        _run("wmctrl", "-ia", wid)  # activating un-minimizes

    def close(self, wid: str) -> None:
        _run("wmctrl", "-ic", wid)

    def set_rect(self, wid: str, x: int, y: int, w: int, h: int) -> None:
        _run("wmctrl", "-ir", wid, "-b", "remove,maximized_vert,maximized_horz")
        _run("wmctrl", "-ir", wid, "-e", f"0,{int(x)},{int(y)},{int(w)},{int(h)}")

    def list_workspaces(self) -> list[dict[str, Any]]:
        out = []
        for line in _run("wmctrl", "-d").splitlines():
            parts = line.split()
            if len(parts) >= 2:
                out.append({"index": int(parts[0]), "current": parts[1] == "*",
                            "name": line.split("  ")[-1].strip()})
        return out

    def switch_workspace(self, index: int) -> None:
        _run("wmctrl", "-s", str(int(index)))

    def move_to_workspace(self, wid: str, index: int) -> None:
        _run("wmctrl", "-ir", wid, "-t", str(int(index)))
