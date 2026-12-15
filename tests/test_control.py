import pytest

from screenlink.control import coords
from screenlink.control.commands import CONTROL_COMMANDS, CommandError, validate, validate_macro_steps
from screenlink.control.input_base import NullInput
from screenlink.control.keys import normalize_key, parse_combo
from screenlink.control.layouts import relocate_rect, snap_rect, tile_rects
from screenlink.control.macros import JsonStore, MacroRecorder, apply_layout, capture_layout, validate_layout_rules
from screenlink.control.safety import SafetyState
from screenlink.control.windows_base import NullWindowManager, WindowInfo

AREA = {"left": 1920, "top": 0, "width": 2560, "height": 1440}  # second monitor


# ---------------------------------------------------------------- coordinates
def test_norm_to_abs_maps_into_monitor_and_clamps():
    assert coords.norm_to_abs(0, 0, AREA) == (1920, 0)
    assert coords.norm_to_abs(0.5, 0.5, AREA) == (1920 + 1280, 720)
    assert coords.norm_to_abs(1, 1, AREA) == (1920 + 2559, 1439)  # last pixel, not outside
    assert coords.norm_to_abs(-3, 7, AREA) == (1920, 1439)


def test_abs_norm_roundtrip():
    for x, y in [(1920, 0), (2000, 333), (4479, 1439)]:
        nx, ny = coords.abs_to_norm(x, y, AREA)
        assert coords.norm_to_abs(nx, ny, AREA) == (x, y)


def test_relative_delta_scaled_by_stream_size():
    # stream shown at 50 % -> 10 stream px == 20 desktop px
    assert coords.rel_to_abs_delta(10, -5, AREA, 1280, 720) == (20, -10)
    assert coords.inside(1920, 0, AREA) and not coords.inside(1919, 0, AREA)


# ---------------------------------------------------------------- keys
def test_normalize_keys():
    assert normalize_key("Control") == "ctrl"
    assert normalize_key("cmd") == "win"
    assert normalize_key("ArrowLeft") == "left"
    assert normalize_key("A") == "a"
    assert normalize_key("F12") == "f12"
    assert normalize_key("!") == "!"
    with pytest.raises(ValueError):
        normalize_key("hyperkey")


def test_parse_combo():
    assert parse_combo("Ctrl+C") == ["ctrl", "c"]
    assert parse_combo("shift+ctrl+Esc") == ["shift", "ctrl", "escape"]
    assert parse_combo("c+ctrl") == ["ctrl", "c"]  # modifiers first
    assert parse_combo(["alt", "tab"]) == ["alt", "tab"]
    assert parse_combo("ctrl++") == ["ctrl", "+"]
    with pytest.raises(ValueError):
        parse_combo("")


# ---------------------------------------------------------------- command validation
def test_validate_ok_and_defaults():
    t, p = validate({"type": "input.mouse.button", "button": "right"})
    assert t == "input.mouse.button" and p == {"button": "right", "action": "click", "count": 1}
    t, p = validate({"type": "stream.settings", "fps": 60, "id": 7})
    assert p == {"fps": 60.0}


@pytest.mark.parametrize("msg,err", [
    ({"type": "nope"}, "unknown command"),
    ("x", "JSON object"),
    ({"type": "input.mouse.move", "x": 0.5}, "missing required"),
    ({"type": "input.mouse.move", "x": 1.5, "y": 0}, "within"),
    ({"type": "input.mouse.move", "x": "1", "y": 0}, "number"),
    ({"type": "input.mouse.move", "x": True, "y": 0}, "number"),
    ({"type": "input.mouse.move", "x": float("nan"), "y": 0}, "finite"),
    ({"type": "input.mouse.move", "x": 0, "y": 0, "evil": 1}, "unknown field"),
    ({"type": "input.mouse.button", "button": "left", "x": 0.5}, "both x and y"),
    ({"type": "input.mouse.button", "count": 4}, "within"),
    ({"type": "stream.settings", "fps": 500}, "within"),
    ({"type": "stream.settings", "format": "gif"}, "one of"),
    ({"type": "stream.settings", "region": [0, 0, 0, 10]}, "region"),
    ({"type": "window.action", "window": "1", "action": "move"}, "missing x, y"),
    ({"type": "window.action", "window": "1", "action": "snap", "layout": "diagonal"}, "one of"),
    ({"type": "workspace.switch"}, "exactly one"),
    ({"type": "input.hotkey", "keys": ["a"] * 7}, "1..6"),
    ({"type": "input.text", "text": "x" * 100_001}, "longer"),
])
def test_validate_rejects(msg, err):
    with pytest.raises(CommandError, match=err):
        validate(msg)


def test_control_commands_cover_input_and_window_mutations():
    assert "input.key" in CONTROL_COMMANDS and "window.action" in CONTROL_COMMANDS
    assert "window.list" not in CONTROL_COMMANDS and "stream.settings" not in CONTROL_COMMANDS


def test_macro_step_validation():
    steps = validate_macro_steps([{"type": "input.hotkey", "keys": "ctrl+s", "delay_ms": 10},
                                  {"type": "wait", "ms": 100}])
    assert steps[0] == {"type": "input.hotkey", "keys": "ctrl+s", "hold_ms": 30, "delay_ms": 10}
    with pytest.raises(CommandError, match="step 0"):
        validate_macro_steps([{"type": "safety.panic"}])  # not allowed as a step
    with pytest.raises(CommandError):
        validate_macro_steps([{"type": "wait", "ms": -1}])


# ---------------------------------------------------------------- input base
def test_null_input_click_double_drag_scroll():
    i = NullInput()
    i.button("left", "click", 2, pos=(10, 20))
    assert i.events[0] == ("move", 10, 20)
    assert [e for e in i.events if e[0] == "button"] == [("button", "left", True), ("button", "left", False)] * 2
    i.events.clear()
    i.drag((0, 0), (100, 50), duration_ms=100)
    moves = [e for e in i.events if e[0] == "move"]
    assert moves[0] == ("move", 0, 0) and moves[-1] == ("move", 100, 50) and len(moves) > 5
    assert i.events[-1] == ("button", "left", False)
    i.scroll(0, 2.5, pos=(5, 5))
    assert i.events[-1] == ("scroll", 0.0, 2.5)
    with pytest.raises(ValueError):
        i.button("thumb")


def test_hotkey_releases_in_reverse_and_release_all():
    i = NullInput()
    i.hotkey("ctrl+shift+t")
    keys = [e for e in i.events if e[0] == "key"]
    assert keys == [("key", "ctrl", True), ("key", "shift", True), ("key", "t", True),
                    ("key", "t", False), ("key", "shift", False), ("key", "ctrl", False)]
    i.events.clear()
    i.key("shift", "down")
    i.button("left", "down")
    assert i.held == {"keys": ["shift"], "buttons": ["left"]}
    released = i.release_all()
    assert "shift" in released and "mouse:left" in released
    assert i.held == {"keys": [], "buttons": []}
    assert ("key", "shift", False) in i.events and ("button", "left", False) in i.events


# ---------------------------------------------------------------- layouts
WORK = {"left": 0, "top": 0, "width": 1920, "height": 1040}


@pytest.mark.parametrize("layout,expected", [
    ("left", (0, 0, 960, 1040)), ("right", (960, 0, 960, 1040)), ("top", (0, 0, 1920, 520)),
    ("bottom-right", (960, 520, 960, 520)), ("left-third", (0, 0, 640, 1040)),
    ("right-two-thirds", (640, 0, 1280, 1040)), ("full", (0, 0, 1920, 1040)),
])
def test_snap_rect(layout, expected):
    assert snap_rect(WORK, layout) == expected


def test_snap_grid_cells_tile_without_gaps():
    work = {"left": 100, "top": 50, "width": 1001, "height": 701}
    rects = [snap_rect(work, "grid", 3, 2, i) for i in range(6)]
    assert rects[0][0] == 100 and rects[2][0] + rects[2][2] == 1101  # right edge exact
    assert rects[0][0] + rects[0][2] == rects[1][0]                  # no gap/overlap
    assert rects[3][1] == rects[0][1] + rects[0][3]
    with pytest.raises(ValueError):
        snap_rect(work, "diagonal")


def test_tile_and_relocate():
    assert len(tile_rects(WORK, 5)) == 5
    assert tile_rects(WORK, 3, "columns")[1] == (640, 0, 640, 1040)
    src = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    dst = {"left": 1920, "top": 0, "width": 1280, "height": 720}
    assert relocate_rect((960, 540, 800, 600), src, dst) == (2400, 120, 800, 600)  # clamped inside


def _wm():
    return NullWindowManager([
        WindowInfo("1", "main.py - VS Code", "Code.exe", 1, 10, 10, 800, 600),
        WindowInfo("2", "PowerShell", "WindowsTerminal.exe", 2, 50, 50, 600, 400),
        WindowInfo("3", "Docs - Chrome", "chrome.exe", 3, 100, 100, 900, 700, focused=True),
    ], [WORK, {"left": 1920, "top": 0, "width": 1280, "height": 1000}])


def test_window_manager_generic_ops():
    wm = _wm()
    assert wm.snap("1", "left") == (0, 0, 960, 1040)
    assert (wm.get("1").x, wm.get("1").width) == (0, 960)
    wm.maximize("2")
    wm.snap("2", "right")  # restores first
    assert ("restore", "2") in wm.calls and not wm.get("2").maximized
    r = wm.move_to_monitor("3", 2)
    assert r[0] >= 1920
    wm.tile(["1", "2"], monitor=1, mode="columns")
    assert wm.get("2").x == 960
    with pytest.raises(KeyError):
        wm.focus("999")
    assert [w.id for w in wm.find(process="chrome")] == ["3"]


def test_apply_and_capture_layout():
    wm = _wm()
    rules = validate_layout_rules([
        {"process": "code", "layout": "left-two-thirds"},
        {"process": "terminal|iterm", "layout": "right-third"},
        {"title": "chrome", "state": "minimize"},
    ])
    report = apply_layout(wm, rules)
    assert all(r["ok"] for r in report) and len(report) == 3
    assert wm.get("1").width == 1280 and wm.get("2").x == 1280 and wm.get("3").minimized
    captured = capture_layout(wm)
    assert {r["process"] for r in captured} == {"Code.exe", "WindowsTerminal.exe"}  # minimized skipped
    with pytest.raises(Exception):
        validate_layout_rules([{"process": "x"}])


def test_layout_monitor_out_of_range_falls_back():
    wm = NullWindowManager([WindowInfo("1", "a", "b.exe", 1, 0, 0, 100, 100)], [WORK])
    report = apply_layout(wm, [{"process": "*", "layout": "right", "monitor": 3}])
    assert report[0]["ok"] and wm.get("1").x == 960


# ---------------------------------------------------------------- macros store / recorder
def test_macro_recorder_coalesces_moves(clock):
    r = MacroRecorder(clock)
    r.start()
    for i in range(10):
        clock.advance(0.004)
        r.record("input.mouse.move", {"x": i / 10, "y": 0.5})
    clock.advance(0.5)
    r.record("input.mouse.button", {"button": "left", "action": "click", "count": 1})
    steps = r.stop()
    assert len(steps) == 2  # 10 fast moves collapsed into the last position
    assert steps[0]["x"] == 0.9 and steps[0]["delay_ms"] == 0 and steps[1]["delay_ms"] == 500


def test_json_store(tmp_path):
    s = JsonStore(tmp_path / "m.json", {"Builtin": {"builtin": True, "steps": []}})
    s.save("Mine", {"steps": [1]})
    assert set(s.all()) == {"Builtin", "Mine"}
    s.delete("Mine")
    with pytest.raises(KeyError):
        s.delete("Builtin")
    with pytest.raises(KeyError):
        s.get("Mine")


# ---------------------------------------------------------------- safety
def test_safety_state_panic_runs_listeners_once():
    st = SafetyState()
    calls = []
    st.on_panic(calls.append)
    assert st.control_allowed
    assert st.panic("test") is True and st.panic("again") is False
    assert calls == ["test"] and not st.control_allowed and "panic" in st.reason_blocked()
    st.resume()
    st.view_only = True
    assert not st.control_allowed and "view-only" in st.reason_blocked()
