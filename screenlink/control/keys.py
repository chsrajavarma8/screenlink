"""Key names, aliases and hotkey-combo parsing (shared by all input backends)."""
from __future__ import annotations


MODIFIERS = ("ctrl", "shift", "alt", "win")

ALIASES: dict[str, str] = {
    "control": "ctrl", "ctl": "ctrl", "lctrl": "ctrl", "rctrl": "ctrl_r",
    "option": "alt", "opt": "alt", "menu": "alt", "altgr": "alt_r",
    "cmd": "win", "command": "win", "super": "win", "meta": "win", "os": "win", "windows": "win",
    "return": "enter", "esc": "escape", "del": "delete", "ins": "insert",
    "bksp": "backspace", "back": "backspace", "pgup": "pageup", "pgdn": "pagedown",
    "page_up": "pageup", "page_down": "pagedown", "arrowleft": "left", "arrowright": "right",
    "arrowup": "up", "arrowdown": "down", " ": "space", "spacebar": "space",
    "caps": "capslock", "caps_lock": "capslock", "prtsc": "printscreen", "print": "printscreen",
    "print_screen": "printscreen", "contextmenu": "apps", "num_lock": "numlock",
    "scroll_lock": "scrolllock", "plus": "+", "minus": "-",
}

# Canonical named keys every backend must support.
NAMED_KEYS = {
    "ctrl", "ctrl_r", "shift", "shift_r", "alt", "alt_r", "win", "win_r",
    "enter", "escape", "tab", "backspace", "delete", "insert", "home", "end",
    "pageup", "pagedown", "left", "right", "up", "down", "space", "capslock",
    "printscreen", "pause", "apps", "numlock", "scrolllock",
    "volumeup", "volumedown", "volumemute", "mediaplay", "medianext", "mediaprev",
    *(f"f{i}" for i in range(1, 25)),
}

# Browser KeyboardEvent.key values -> canonical names (client helper does the same).
BROWSER_KEYS: dict[str, str] = {
    "Control": "ctrl", "Shift": "shift", "Alt": "alt", "Meta": "win", "OS": "win",
    "Enter": "enter", "Escape": "escape", "Tab": "tab", "Backspace": "backspace",
    "Delete": "delete", "Insert": "insert", "Home": "home", "End": "end",
    "PageUp": "pageup", "PageDown": "pagedown", "ArrowLeft": "left", "ArrowRight": "right",
    "ArrowUp": "up", "ArrowDown": "down", " ": "space", "CapsLock": "capslock",
    "PrintScreen": "printscreen", "Pause": "pause", "ContextMenu": "apps",
    "AudioVolumeUp": "volumeup", "AudioVolumeDown": "volumedown", "AudioVolumeMute": "volumemute",
    "MediaPlayPause": "mediaplay", "MediaTrackNext": "medianext", "MediaTrackPrevious": "mediaprev",
}


def normalize_key(name: str) -> str:
    """Canonical key name, or raises ValueError. Single printable characters pass through."""
    if not isinstance(name, str) or not name:
        raise ValueError("key must be a non-empty string")
    if name in BROWSER_KEYS:
        return BROWSER_KEYS[name]
    if len(name) == 1:
        return name.lower() if name.isalpha() else name
    k = name.strip().lower()
    k = ALIASES.get(k, k)
    if len(k) == 1 or k in NAMED_KEYS:
        return k
    raise ValueError(f"unknown key {name!r}")


def parse_combo(combo: str | list[str]) -> list[str]:
    """'Ctrl+Shift+Esc' / ['ctrl','c'] -> ['ctrl','shift','escape'] (modifiers first, de-duplicated)."""
    if isinstance(combo, str):
        s = combo.strip()
        if not s:
            raise ValueError("empty hotkey")
        # allow a literal '+' key: "ctrl++" -> ctrl, +
        parts = []
        buf = ""
        for ch in s:
            if ch == "+" and buf:
                parts.append(buf)
                buf = ""
            else:
                buf += ch
        if buf:
            parts.append(buf)
    else:
        parts = list(combo)
    if not parts or len(parts) > 6:
        raise ValueError("hotkey must have 1..6 keys")
    keys = [normalize_key(p if len(p) == 1 else p.strip()) for p in parts]
    mods = [k for k in keys if k.split("_")[0] in MODIFIERS]
    rest = [k for k in keys if k not in mods]
    out: list[str] = []
    for k in mods + rest:
        if k not in out:
            out.append(k)
    return out
