"""macOS window management via AppleScript / System Events (``osascript``).

Requires **Accessibility** permission for the app running Python (Terminal,
iTerm, VS Code...). Window ids are ``"<pid>:<index>"`` (System Events has no
stable window ids); they're valid until windows of that app are reordered, so
always act on a fresh ``window.list``.

Spaces (virtual desktops) have no public API; the dispatcher switches them
with Ctrl+Left/Right (enable "Mission Control" shortcuts in Keyboard settings).
"""
from __future__ import annotations

import json
import subprocess

from .windows_base import WindowInfo, WindowManager

_LIST_SCRIPT = r'''
set out to ""
tell application "System Events"
  set frontPid to unix id of first application process whose frontmost is true
  repeat with p in (application processes whose background only is false)
    set pid to unix id of p
    set pname to name of p
    set i to 0
    repeat with w in windows of p
      set i to i + 1
      try
        set {x, y} to position of w
        set {ww, hh} to size of w
        set mini to false
        try
          set mini to value of attribute "AXMinimized" of w
        end try
        set t to name of w
        if t is missing value then set t to ""
        set out to out & pid & tab & i & tab & pname & tab & x & tab & y & tab & ww & tab & hh & tab & mini & tab & (pid = frontPid and i = 1) & tab & t & linefeed
      end try
    end repeat
  end repeat
end tell
return out
'''


def _osa(script: str) -> str:
    p = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10)
    if p.returncode != 0:
        msg = p.stderr.strip()
        if "not allowed assistive access" in msg or "-1719" in msg or "-25211" in msg:
            msg += " -- grant Accessibility permission (System Settings > Privacy & Security)"
        raise RuntimeError(msg)
    return p.stdout


def _split(wid: str) -> tuple[int, int]:
    try:
        pid, idx = str(wid).split(":")
        return int(pid), int(idx)
    except ValueError:
        raise KeyError(f"bad window id {wid!r}") from None


def _win(wid: str) -> str:
    pid, idx = _split(wid)
    return f'window {idx} of (first application process whose unix id is {pid})'


class MacWindowManager(WindowManager):
    name = "macos"

    def list_windows(self) -> list[WindowInfo]:
        areas = self.work_areas()
        out = []
        for line in _osa(_LIST_SCRIPT).splitlines():
            f = line.split("\t")
            if len(f) < 10:
                continue
            pid, idx, pname = int(f[0]), int(f[1]), f[2]
            x, y, w, h = (int(float(v)) for v in f[3:7])
            mon = None
            for i, a in enumerate(areas):
                if a["left"] <= x + w // 2 < a["left"] + a["width"] and a["top"] <= y + h // 2 < a["top"] + a["height"]:
                    mon = i + 1
            maxed = any(abs(w - a["width"]) < 8 and abs(h - a["height"]) < 8 for a in areas)
            out.append(WindowInfo(id=f"{pid}:{idx}", title=f[9] or pname, process=pname, pid=pid,
                                  x=x, y=y, width=w, height=h, minimized=f[7] == "true",
                                  maximized=maxed, focused=f[8] == "true", monitor=mon))
        return out

    def work_areas(self) -> list[dict[str, int]]:
        # AppKit gives the true visibleFrame (minus menu bar & dock) if pyobjc is present.
        try:
            from AppKit import NSScreen  # type: ignore
            screens = NSScreen.screens()
            main_h = screens[0].frame().size.height
            out = []
            for s in screens:
                v = s.visibleFrame()
                out.append({"left": int(v.origin.x), "top": int(main_h - v.origin.y - v.size.height),
                            "width": int(v.size.width), "height": int(v.size.height)})
            return out
        except Exception:
            import mss
            factory = getattr(mss, "MSS", None) or mss.mss
            with factory() as s:
                mons = [{k: int(m[k]) for k in ("left", "top", "width", "height")} for m in s.monitors[1:]]
            for m in mons:  # approximate menu-bar inset
                m["top"] += 25
                m["height"] -= 25
            return mons

    def focus(self, wid: str) -> None:
        pid, idx = _split(wid)
        _osa(f'tell application "System Events"\n'
             f'set p to first application process whose unix id is {pid}\n'
             f'set frontmost of p to true\n'
             f'try\nset value of attribute "AXMinimized" of window {idx} of p to false\nend try\n'
             f'perform action "AXRaise" of window {idx} of p\nend tell')

    def minimize(self, wid: str) -> None:
        _osa(f'tell application "System Events" to set value of attribute "AXMinimized" of {_win(wid)} to true')

    def maximize(self, wid: str) -> None:
        w = self.get(wid)
        a = self._area_for(w, None)
        self.set_rect(wid, a["left"], a["top"], a["width"], a["height"])

    def restore(self, wid: str) -> None:
        _osa(f'tell application "System Events" to set value of attribute "AXMinimized" of {_win(wid)} to false')

    def close(self, wid: str) -> None:
        _osa(f'tell application "System Events" to perform action "AXPress" of '
             f'(first button of {_win(wid)} whose subrole is "AXCloseButton")')

    def set_rect(self, wid: str, x: int, y: int, w: int, h: int) -> None:
        _osa(f'tell application "System Events"\nset position of {_win(wid)} to {{{int(x)}, {int(y)}}}\n'
             f'set size of {_win(wid)} to {{{int(w)}, {int(h)}}}\nend tell')

    def to_json(self) -> str:  # debugging helper
        return json.dumps([w.to_dict() for w in self.list_windows()], indent=2)
