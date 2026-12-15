"""JSON control-command schema and validation.

Every control message is ``{"type": "<command>", "id": <optional request id>, ...fields}``.
``validate()`` checks types, ranges, enums and lengths, fills defaults, and
rejects unknown commands/fields, so the dispatcher only ever sees clean data.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable

from ..config import PRESETS, VALID_FORMATS
from .input_base import BUTTONS
from .layouts import SNAP_LAYOUTS


class CommandError(ValueError):
    pass


_MISSING = object()


@dataclass(frozen=True)
class F:
    kind: str                      # num | int | str | bool | enum | combo | list_int | list_str | list_dict | dict
    required: bool = False
    default: Any = _MISSING
    lo: float | None = None
    hi: float | None = None
    choices: tuple[Any, ...] = ()
    maxlen: int | None = None
    nullable: bool = False

    def check(self, name: str, v: Any) -> Any:
        if v is None:
            if self.nullable:
                return None
            raise CommandError(f"{name}: must not be null")
        k = self.kind
        if k in ("num", "int"):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise CommandError(f"{name}: expected a number")
            if not math.isfinite(v):
                raise CommandError(f"{name}: must be finite")
            if k == "int":
                if float(v) != int(v):
                    raise CommandError(f"{name}: expected an integer")
                v = int(v)
            else:
                v = float(v)
            if (self.lo is not None and v < self.lo) or (self.hi is not None and v > self.hi):
                raise CommandError(f"{name}: must be within {self.lo}..{self.hi}")
            return v
        if k == "bool":
            if not isinstance(v, bool):
                raise CommandError(f"{name}: expected true/false")
            return v
        if k == "str":
            if not isinstance(v, str):
                raise CommandError(f"{name}: expected a string")
            if self.maxlen is not None and len(v) > self.maxlen:
                raise CommandError(f"{name}: longer than {self.maxlen} characters")
            return v
        if k == "enum":
            if v not in self.choices:
                raise CommandError(f"{name}: must be one of {', '.join(map(str, self.choices))}")
            return v
        if k == "combo":
            if isinstance(v, str):
                if not v or len(v) > 64:
                    raise CommandError(f"{name}: 1..64 characters")
                return v
            if isinstance(v, list) and 1 <= len(v) <= 6 and all(isinstance(x, str) and 0 < len(x) <= 32 for x in v):
                return v
            raise CommandError(f"{name}: expected 'ctrl+c' or a list of 1..6 key names")
        if k in ("list_int", "list_str", "list_dict"):
            if not isinstance(v, list):
                raise CommandError(f"{name}: expected a list")
            if self.maxlen is not None and len(v) > self.maxlen:
                raise CommandError(f"{name}: at most {self.maxlen} items")
            want = {"list_int": int, "list_str": str, "list_dict": dict}[k]
            if not all(isinstance(x, want) and not isinstance(x, bool) for x in v):
                raise CommandError(f"{name}: items must be {want.__name__}")
            return v
        if k == "dict":
            if not isinstance(v, dict):
                raise CommandError(f"{name}: expected an object")
            return v
        raise CommandError(f"{name}: bad schema kind {k}")  # pragma: no cover


NORM: dict[str, Any] = dict(kind="num", lo=0.0, hi=1.0)
WINDOW_ACTIONS = ("focus", "minimize", "maximize", "restore", "close", "move", "resize",
                  "set_rect", "snap", "to_monitor", "to_workspace")

SCHEMA: dict[str, dict[str, F]] = {
    "auth": {"token": F("str", True, maxlen=256),
             "role": F("enum", default="controller", choices=("controller", "viewer"))},
    "ping": {"t": F("num", default=0.0)},
    "ack": {"seq": F("int", True, lo=0), "age_ms": F("num", lo=-60000, hi=600000),
            "decode_ms": F("num", lo=0, hi=60000)},
    # ---- stream -------------------------------------------------------
    "stream.settings": {
        "fps": F("num", lo=1, hi=240), "preset": F("enum", choices=tuple(PRESETS)),
        "quality": F("int", lo=1, hi=100), "format": F("enum", choices=VALID_FORMATS),
        "scale": F("num", lo=0.05, hi=1.0), "width": F("int", lo=16, hi=7680, nullable=True),
        "height": F("int", lo=16, hi=4320, nullable=True), "monitor": F("int", lo=0, hi=16),
        "region": F("list_int", maxlen=4, nullable=True), "change_detect": F("bool"),
        "auto_quality": F("bool"), "max_inflight": F("int", lo=1, hi=8),
        "keyframe_interval_s": F("num", lo=0.2, hi=60),
    },
    "stream.pause": {}, "stream.resume": {}, "stream.keyframe": {},
    "monitors.list": {}, "metrics": {},
    # ---- input --------------------------------------------------------
    "input.mouse.move": {"x": F(**NORM, required=True), "y": F(**NORM, required=True)},
    "input.mouse.move_rel": {"dx": F("num", True, lo=-10000, hi=10000), "dy": F("num", True, lo=-10000, hi=10000)},
    "input.mouse.button": {"button": F("enum", default="left", choices=BUTTONS),
                           "action": F("enum", default="click", choices=("click", "down", "up")),
                           "count": F("int", default=1, lo=1, hi=3), "x": F(**NORM), "y": F(**NORM)},
    "input.mouse.drag": {"x1": F(**NORM, required=True), "y1": F(**NORM, required=True),
                         "x2": F(**NORM, required=True), "y2": F(**NORM, required=True),
                         "button": F("enum", default="left", choices=BUTTONS),
                         "duration_ms": F("int", default=300, lo=0, hi=10000)},
    "input.mouse.scroll": {"dx": F("num", default=0.0, lo=-100, hi=100), "dy": F("num", default=0.0, lo=-100, hi=100),
                           "x": F(**NORM), "y": F(**NORM)},
    "input.key": {"key": F("str", True, maxlen=32),
                  "action": F("enum", default="press", choices=("press", "down", "up"))},
    "input.hotkey": {"keys": F("combo", True), "hold_ms": F("int", default=30, lo=0, hi=5000)},
    "input.text": {"text": F("str", True, maxlen=100_000)},
    "input.release_all": {},
    # ---- windows / workspaces -----------------------------------------
    "window.list": {},
    "window.action": {
        "window": F("str", True, maxlen=64), "action": F("enum", True, choices=WINDOW_ACTIONS),
        "x": F("int", lo=-100000, hi=100000), "y": F("int", lo=-100000, hi=100000),
        "width": F("int", lo=1, hi=100000), "height": F("int", lo=1, hi=100000),
        "layout": F("enum", choices=SNAP_LAYOUTS), "monitor": F("int", lo=1, hi=16),
        "cols": F("int", default=2, lo=1, hi=8), "rows": F("int", default=2, lo=1, hi=8),
        "cell": F("int", default=0, lo=0, hi=63), "gap": F("int", default=0, lo=0, hi=200),
        "workspace": F("int", lo=0, hi=64)},
    "window.tile": {"windows": F("list_str", True, maxlen=16), "monitor": F("int", default=1, lo=1, hi=16),
                    "mode": F("enum", default="grid", choices=("grid", "columns", "rows")),
                    "gap": F("int", default=0, lo=0, hi=200)},
    "workspace.list": {},
    "workspace.switch": {"index": F("int", lo=0, hi=64), "direction": F("enum", choices=("left", "right"))},
    # ---- clipboard ----------------------------------------------------
    "clipboard.get": {},
    "clipboard.set": {"text": F("str", True, maxlen=1_048_576)},
    "clipboard.sync": {"enabled": F("bool", True),
                       "direction": F("enum", choices=("both", "host_to_client", "client_to_host"))},
    # ---- files --------------------------------------------------------
    "file.list": {"path": F("str", default="", maxlen=1024)},
    "file.upload.begin": {"name": F("str", True, maxlen=255), "size": F("int", True, lo=0),
                          "path": F("str", default="", maxlen=1024), "overwrite": F("bool", default=False)},
    "file.upload.chunk": {"upload": F("str", True, maxlen=64), "seq": F("int", True, lo=0),
                          "data": F("str", True, maxlen=4 * 1024 * 1024)},
    "file.upload.end": {"upload": F("str", True, maxlen=64), "sha256": F("str", maxlen=64)},
    "file.upload.abort": {"upload": F("str", True, maxlen=64)},
    "file.download": {"path": F("str", True, maxlen=1024)},
    # ---- macros & layouts ---------------------------------------------
    "macro.list": {},
    "macro.save": {"name": F("str", True, maxlen=64), "steps": F("list_dict", True, maxlen=2000),
                   "description": F("str", default="", maxlen=256)},
    "macro.delete": {"name": F("str", True, maxlen=64)},
    "macro.run": {"name": F("str", True, maxlen=64), "speed": F("num", default=1.0, lo=0.1, hi=10)},
    "macro.record.start": {},
    "macro.record.stop": {"name": F("str", maxlen=64)},
    "layout.list": {},
    "layout.save": {"name": F("str", True, maxlen=64), "rules": F("list_dict", maxlen=32),
                    "capture": F("bool", default=False)},
    "layout.apply": {"name": F("str", True, maxlen=64)},
    "layout.delete": {"name": F("str", True, maxlen=64)},
    # ---- recording / safety -------------------------------------------
    "snapshot": {},
    "record.start": {"quality": F("enum", choices=("low", "balanced", "high", "ultra")),
                     "fps": F("num", lo=1, hi=60), "seconds": F("num", lo=1, hi=24 * 3600),
                     "name": F("str", default="", maxlen=80)},
    "record.pause": {}, "record.resume": {}, "record.stop": {}, "record.cancel": {}, "record.status": {},
    "record.list": {"query": F("str", default="", maxlen=80),
                    "sort": F("enum", default="newest", choices=("newest", "oldest", "longest", "largest", "name"))},
    "record.rename": {"recording": F("str", True, maxlen=32), "name": F("str", True, maxlen=80)},
    "record.delete": {"recording": F("str", True, maxlen=32)},
    "record.export": {"recording": F("str", True, maxlen=32)},
    "record.storage": {},
    "safety.panic": {},
    "safety.view_only": {"enabled": F("bool", True)},
    "safety.status": {},
}

# Commands that change state on the host desktop. Blocked in view-only mode / after panic.
CONTROL_COMMANDS = frozenset(
    [t for t in SCHEMA if t.startswith("input.")]
    + ["window.action", "window.tile", "workspace.switch", "macro.run", "layout.apply", "clipboard.set"])

# The only commands a view-only ("viewer") session may send: watch the stream and stop it.
# Everything else (files, clipboard, recordings, macros, settings, window list) needs control.
VIEWER_COMMANDS = frozenset(["auth", "ping", "ack", "metrics", "monitors.list", "stream.keyframe",
                             "safety.status", "safety.panic"])

# Commands allowed as macro steps (plus the pseudo-step "wait").
MACRO_STEP_TYPES = frozenset(
    [t for t in SCHEMA if t.startswith("input.")]
    + ["window.action", "window.tile", "workspace.switch", "layout.apply", "clipboard.set"])

ENVELOPE = ("type", "id")


def validate(msg: Any, allowed: Iterable[str] | None = None) -> tuple[str, dict[str, Any]]:
    if not isinstance(msg, dict):
        raise CommandError("message must be a JSON object")
    t = msg.get("type")
    if not isinstance(t, str) or t not in SCHEMA:
        raise CommandError(f"unknown command type {t!r}")
    if allowed is not None and t not in allowed:
        raise CommandError(f"command {t!r} not allowed here")
    spec = SCHEMA[t]
    extra = [k for k in msg if k not in spec and k not in ENVELOPE]
    if extra:
        raise CommandError(f"{t}: unknown field(s) {', '.join(sorted(extra))}")
    out: dict[str, Any] = {}
    for name, f in spec.items():
        if name in msg:
            out[name] = f.check(name, msg[name])
        elif f.required:
            raise CommandError(f"{t}: missing required field {name!r}")
        elif f.default is not _MISSING:
            out[name] = f.default
    _cross_checks(t, out)
    return t, out


def _cross_checks(t: str, p: dict[str, Any]) -> None:
    if t in ("input.mouse.button", "input.mouse.scroll") and (("x" in p) != ("y" in p)):
        raise CommandError(f"{t}: give both x and y or neither")
    if t == "stream.settings" and p.get("region") is not None:
        r = p["region"]
        if len(r) != 4 or r[2] <= 0 or r[3] <= 0 or r[0] < 0 or r[1] < 0:
            raise CommandError("region must be [left, top, width, height] with positive size")
    if t == "window.action":
        need = {"move": ("x", "y"), "resize": ("width", "height"),
                "set_rect": ("x", "y", "width", "height"), "snap": ("layout",),
                "to_monitor": ("monitor",), "to_workspace": ("workspace",)}.get(p["action"], ())
        missing = [k for k in need if k not in p]
        if missing:
            raise CommandError(f"window.action {p['action']}: missing {', '.join(missing)}")
    if t == "workspace.switch" and ("index" in p) == ("direction" in p):
        raise CommandError("workspace.switch: give exactly one of index or direction")


def validate_macro_steps(steps: list) -> list:
    """Validate every step; returns normalized steps ``[{type, ...params, delay_ms}]``."""
    clean = []
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            raise CommandError(f"step {i}: must be an object")
        step = dict(step)
        delay = step.pop("delay_ms", 0)
        if isinstance(delay, bool) or not isinstance(delay, (int, float)) or not (0 <= delay <= 600_000):
            raise CommandError(f"step {i}: delay_ms must be 0..600000")
        if step.get("type") == "wait":
            ms = step.get("ms")
            if isinstance(ms, bool) or not isinstance(ms, (int, float)) or not (0 <= ms <= 600_000) or len(step) != 2:
                raise CommandError(f"step {i}: wait needs only 'ms' (0..600000)")
            clean.append({"type": "wait", "ms": ms, "delay_ms": delay})
            continue
        try:
            t, params = validate(step, MACRO_STEP_TYPES)
        except CommandError as e:
            raise CommandError(f"step {i}: {e}") from None
        clean.append({"type": t, **params, "delay_ms": delay})
    return clean
