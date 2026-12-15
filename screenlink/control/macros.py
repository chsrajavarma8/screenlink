"""Input macros (record / save / replay) and window-layout presets.

Macro file: ``<data dir>/macros.json``  -> ``{name: {"description": str, "steps": [...]}}``
Layout file: ``<data dir>/layouts.json`` -> ``{name: {"rules": [...]}}``

A macro step is any control command allowed in ``MACRO_STEP_TYPES`` plus an
optional ``delay_ms`` (pause *before* the step), or ``{"type": "wait", "ms": N}``.

A layout rule::

    {"process": "code|pycharm", "title": "", "layout": "left-two-thirds", "monitor": 1}
    {"process": "chrome|msedge|firefox", "layout": "right-third"}
    {"process": "*", "state": "minimize", "all": true}
    {"title": "Slides", "state": "maximize", "focus": true}
    {"process": "notepad", "rect": [100, 100, 800, 600]}

``process``/``title`` are case-insensitive substrings; ``|`` separates
alternatives; ``*`` matches everything. Each rule takes the first matching
window not already placed by an earlier rule (or every match with ``all``).
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .commands import CommandError, validate_macro_steps
from .layouts import SNAP_LAYOUTS
from .windows_base import WindowInfo, WindowManager

BUILTIN_LAYOUTS: dict[str, dict[str, Any]] = {
    "Coding Layout": {"builtin": True, "rules": [
        {"process": "code|pycharm|idea|sublime|devenv|cursor|zed", "layout": "left-two-thirds"},
        {"process": "windowsterminal|terminal|iterm|konsole|gnome-terminal|alacritty|wezterm|cmd|powershell",
         "layout": "right-third"},
        {"process": "chrome|msedge|firefox|safari|brave", "layout": "right-third", "monitor": 2},
    ]},
    "Presentation Mode": {"builtin": True, "rules": [
        {"process": "*", "state": "minimize", "all": True,
         "except": "powerpnt|keynote|impress|chrome|msedge|firefox|safari"},
        {"process": "powerpnt|keynote|impress|chrome|msedge|firefox|safari", "state": "maximize", "focus": True},
    ]},
    "Side by Side": {"builtin": True, "rules": [
        {"process": "*", "layout": "left", "focused": True},
        {"process": "*", "layout": "right"},
    ]},
}

BUILTIN_MACROS: dict[str, dict[str, Any]] = {
    "Copy": {"builtin": True, "description": "Ctrl/Cmd+C", "steps": [{"type": "input.hotkey", "keys": "ctrl+c"}]},
    "Paste": {"builtin": True, "description": "Ctrl/Cmd+V", "steps": [{"type": "input.hotkey", "keys": "ctrl+v"}]},
    "Switch App": {"builtin": True, "description": "Alt+Tab", "steps": [{"type": "input.hotkey", "keys": "alt+tab"}]},
    "Show Desktop": {"builtin": True, "description": "Win+D", "steps": [{"type": "input.hotkey", "keys": "win+d"}]},
    "Task Manager": {"builtin": True, "description": "Ctrl+Shift+Esc",
                     "steps": [{"type": "input.hotkey", "keys": "ctrl+shift+escape"}]},
}


def _atomic_write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


class JsonStore:
    def __init__(self, path: Path, builtins: dict[str, dict[str, Any]]) -> None:
        self.path = path
        self.builtins = builtins
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def all(self) -> dict[str, Any]:
        with self._lock:
            return {**self.builtins, **self._load()}

    def get(self, name: str) -> dict[str, Any]:
        items = self.all()
        if name not in items:
            raise KeyError(f"{name!r} not found")
        return items[name]

    def save(self, name: str, value: dict[str, Any]) -> None:
        name = name.strip()
        if not name:
            raise CommandError("name must not be empty")
        with self._lock:
            data = self._load()
            data[name] = value
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_json(self.path, data)

    def delete(self, name: str) -> None:
        with self._lock:
            data = self._load()
            if name not in data:
                raise KeyError(f"{name!r} not found (built-ins can't be deleted)")
            del data[name]
            _atomic_write_json(self.path, data)


class MacroRecorder:
    """Records executed control commands with their timing."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.active = False
        self.steps: list[dict[str, Any]] = []
        self._last = 0.0

    def start(self) -> None:
        self.active = True
        self.steps = []
        self._last = self._clock()

    def record(self, ctype: str, params: dict[str, Any]) -> None:
        if not self.active or ctype in ("input.release_all",):
            return
        now = self._clock()
        delay = round((now - self._last) * 1000)
        self._last = now
        step = {"type": ctype, **params, "delay_ms": min(delay, 600_000)}
        # Coalesce mouse-move floods (keep the path shape at ~60 Hz).
        if (ctype == "input.mouse.move" and self.steps and self.steps[-1]["type"] == "input.mouse.move"
                and delay < 16):
            step["delay_ms"] += self.steps[-1]["delay_ms"]
            self.steps[-1] = step
            return
        self.steps.append(step)

    def stop(self) -> list[dict[str, Any]]:
        self.active = False
        steps, self.steps = self.steps, []
        if steps:
            steps[0]["delay_ms"] = 0
        return steps


def _matches(pattern: str | None, value: str) -> bool:
    if not pattern:
        return True
    if pattern.strip() == "*":
        return True
    v = value.lower()
    return any(p.strip() and p.strip().lower() in v for p in pattern.split("|"))


def validate_layout_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    allowed = {"process", "title", "layout", "monitor", "state", "focus", "all", "except", "rect",
               "focused", "cols", "rows", "cell"}
    for i, r in enumerate(rules):
        extra = set(r) - allowed
        if extra:
            raise CommandError(f"rule {i}: unknown keys {sorted(extra)}")
        if not any(k in r for k in ("layout", "state", "rect", "focus")):
            raise CommandError(f"rule {i}: needs one of layout/state/rect/focus")
        if "layout" in r and r["layout"] not in SNAP_LAYOUTS:
            raise CommandError(f"rule {i}: unknown layout {r['layout']!r}")
        if "state" in r and r["state"] not in ("minimize", "maximize", "restore"):
            raise CommandError(f"rule {i}: state must be minimize/maximize/restore")
        if "rect" in r and (not isinstance(r["rect"], list) or len(r["rect"]) != 4
                            or not all(isinstance(v, int) for v in r["rect"])):
            raise CommandError(f"rule {i}: rect must be [x, y, w, h] integers")
        if "monitor" in r and (not isinstance(r["monitor"], int) or r["monitor"] < 1):
            raise CommandError(f"rule {i}: monitor must be >= 1")
    return rules


def apply_layout(wm: WindowManager, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply layout rules; returns a report of what happened to which window."""
    windows: list[WindowInfo] = wm.list_windows()
    n_mon = len(wm.work_areas())
    used: set = set()
    report: list[dict[str, Any]] = []
    for rule in rules:
        cands = [w for w in windows
                 if w.id not in used
                 and _matches(rule.get("process"), w.process) and _matches(rule.get("title"), w.title)
                 and not (rule.get("except") and (_matches(rule["except"], w.process)
                                                   or _matches(rule["except"], w.title)))
                 and (not rule.get("focused") or w.focused)]
        if not rule.get("all"):
            cands = cands[:1]
        for w in cands:
            try:
                monitor = rule.get("monitor")
                if monitor is not None and monitor > n_mon:
                    monitor = None   # fall back to the window's current monitor
                if "rect" in rule:
                    wm.set_rect(w.id, *rule["rect"])
                elif "layout" in rule:
                    wm.snap(w.id, rule["layout"], monitor, rule.get("cols", 2), rule.get("rows", 2),
                            rule.get("cell", 0))
                state = rule.get("state")
                if state == "minimize":
                    wm.minimize(w.id)
                elif state == "maximize":
                    if monitor is not None:
                        wm.move_to_monitor(w.id, monitor)
                    wm.maximize(w.id)
                elif state == "restore":
                    wm.restore(w.id)
                if rule.get("focus"):
                    wm.focus(w.id)
                if not rule.get("all"):
                    used.add(w.id)
                report.append({"window": w.title, "id": w.id, "ok": True})
            except Exception as e:  # keep going: one stubborn window shouldn't abort the layout
                report.append({"window": w.title, "id": w.id, "ok": False, "error": str(e)})
    return report


def capture_layout(wm: WindowManager) -> list[dict[str, Any]]:
    """Snapshot current (non-minimized) window rects as layout rules."""
    rules = []
    for w in wm.list_windows():
        if w.minimized:
            continue
        rule: dict[str, Any] = {"process": w.process or "*", "title": w.title[:60]}
        if w.maximized:
            rule["state"] = "maximize"
            if w.monitor:
                rule["monitor"] = w.monitor
        else:
            rule["rect"] = [w.x, w.y, w.width, w.height]
        rules.append(rule)
    return rules


def prepare_macro(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return validate_macro_steps(steps)
