"""The Host: owns capture, input, windows, safety, files, macros -- and dispatches
validated control commands from client sessions.

Executors (so heavy work never delays input):
  * capture thread          -- CaptureLoop (paced grab -> FrameSlot)
  * ``encode`` pool (2-4)   -- per-client JPEG/WebP encoding
  * ``input`` (1 thread)    -- all mouse/keyboard injection, strictly ordered
  * ``window`` pool (2)     -- window enumeration / moves (can take 10-200 ms)
  * default loop executor   -- file I/O, clipboard, snapshots
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Awaitable, Callable

from . import __version__
from .capture.grabber import create_grabber, SyntheticGrabber
from .capture.pipeline import CaptureLoop
from .capture.recorder import (RecordingError, RecordingStore, SessionRecorder, export_capabilities,
                               export_video, snapshot_png)
from .config import PRESETS, Config, apply_preset, validate as validate_config
from .control import coords
from .control.clipboard import Clipboard, ClipboardWatcher, create_clipboard
from .control.commands import CONTROL_COMMANDS, VIEWER_COMMANDS, CommandError
from .control.files import FileTransfers, TransferError
from .control.input_base import InputBackend, NullInput, create_input_backend
from .control.macros import (BUILTIN_LAYOUTS, BUILTIN_MACROS, JsonStore, MacroRecorder, apply_layout,
                             capture_layout, prepare_macro, validate_layout_rules)
from .control.safety import PanicHotkey, SafetyState
from .control.windows_base import NotSupported, WindowManager, create_window_manager
from .platform_utils import IS_MAC, IS_WINDOWS, enable_dpi_awareness

def _is_loopback(remote: str | None) -> bool:
    import ipaddress
    try:
        return ipaddress.ip_address((remote or "").split("%")[0]).is_loopback
    except ValueError:
        return False


log = logging.getLogger(__name__)


class Host:
    def __init__(self, cfg: Config, grabber_factory: Callable | None = None,
                 input_backend: InputBackend | None = None, window_manager: WindowManager | None = None,
                 clipboard: Clipboard | None = None, enable_hotkey: bool = True,
                 approver: Callable[[str, str], Awaitable[str]] | None = None, enable_ui: bool = True) -> None:
        enable_dpi_awareness()
        self.cfg = cfg
        self.settings = cfg.stream
        backend = cfg.stream.capture_backend
        self.capture = CaptureLoop(cfg.stream, grabber_factory or (lambda: create_grabber(backend)))
        self.encode_exec = ThreadPoolExecutor(max(2, min(4, (os.cpu_count() or 2) // 2)),
                                              thread_name_prefix="screenlink-encode")
        self.input_exec = ThreadPoolExecutor(1, thread_name_prefix="screenlink-input")
        self.window_exec = ThreadPoolExecutor(2, thread_name_prefix="screenlink-window")
        self.safety = SafetyState(cfg.control.input_enabled, cfg.control.view_only)
        self.input = input_backend or self._make_input()
        self.wm = window_manager or create_window_manager(cfg.control.window_backend)
        self._clipboard = clipboard
        self.clip_sync = cfg.control.clipboard_sync
        self.clip_direction = cfg.control.clipboard_direction
        self._clip_watcher: ClipboardWatcher | None = None
        self.files = FileTransfers(cfg.files_root, cfg.files.max_file_bytes, cfg.files.chunk_bytes,
                                   cfg.files.max_concurrent_uploads, cfg.files.max_uploads_per_session) \
            if cfg.files.enabled else None
        self.macros = JsonStore(cfg.data_dir / "macros.json", BUILTIN_MACROS)
        self.layouts = JsonStore(cfg.data_dir / "layouts.json", BUILTIN_LAYOUTS)
        self.macro_recorder = MacroRecorder()
        self.recordings = RecordingStore(cfg.recordings_dir)
        self.recorder = SessionRecorder(self.recordings, cfg.recording.min_free_mb)
        self.recorder.on_change = self._on_recording_change
        self._exports: dict[str, float] = {}       # recording id -> progress 0..1
        self.panic_hooks: list[Callable[[], None]] = []   # e.g. the server revokes tokens
        self.resume_hooks: list[Callable[[], None]] = []  # e.g. a fresh pairing code is issued
        self.snap_dir = cfg.data_dir / "snapshots"
        self.sessions: set[Any] = set()
        self.loop: asyncio.AbstractEventLoop | None = None
        self._tasks: set[asyncio.Task] = set()
        self._macro_tasks: set[asyncio.Task] = set()
        self._pending_move: tuple | None = None
        self._hotkey = PanicHotkey(cfg.control.panic_hotkey, lambda: self.panic("host hotkey")) \
            if enable_hotkey and cfg.control.panic_hotkey else None
        self.safety.on_panic(self._on_panic)
        self.started = time.time()
        self.paused = False
        self.approver = approver          # tests / embedding: async (remote, role) -> allow|view|deny
        self._enable_ui = enable_ui
        self.ui: Any = None               # HostUI (Allow/Deny popup, banner, recording sign, share window)
        self.share_info: dict[str, Any] | None = None  # {"url", "code", "ttl_s"} for the share window

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def _make_input(self) -> InputBackend:
        if not self.cfg.control.input_enabled:
            return NullInput()
        try:
            return create_input_backend(self.cfg.control.input_backend)
        except Exception as e:
            log.warning("input backend unavailable (%s) -- running VIEW-ONLY", e)
            self.safety.input_enabled = False
            return NullInput()

    @property
    def clipboard(self) -> Clipboard:
        if self._clipboard is None:
            self._clipboard = create_clipboard()
        return self._clipboard

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.capture.start()
        if self._hotkey:
            self._hotkey.start()
        if self.clip_sync:
            self._start_clip_watch()
        self._spawn(self._cursor_loop())
        if self.cfg.recording.enabled:
            self._spawn(self._recordings_housekeeping())
        c = self.cfg.control
        wants_ui = (c.require_approval or c.host_banner or self.share_info is not None
                    or (self.cfg.recording.enabled and self.cfg.recording.indicator))
        if self._enable_ui and self.approver is None and wants_ui:
            from .host_ui import HostUI
            self.ui = HostUI(on_stop=lambda: self.panic("host banner 'Stop sharing'"),
                             on_view_only=self._ui_view_only, timeout_s=c.approval_timeout_s,
                             on_stop_recording=self._ui_stop_recording,
                             on_resume=lambda: self.resume("host popup 'Resume sharing'"),
                             banner=c.host_banner)
            if not self.ui.start():
                log.warning("host UI unavailable (%s): %s", self.ui.error,
                            "ALL remote connections will be denied (use --no-approval to override)"
                            if c.require_approval else "no sharing banner")
            elif self.share_info is not None:
                self.ui.set_share(**self.share_info)

    async def stop(self) -> None:
        if self.ui is not None:
            self.ui.stop()
        for t in list(self._tasks) + list(self._macro_tasks):
            t.cancel()
        await self.recorder.stop()
        if self._clip_watcher:
            self._clip_watcher.stop()
        if self._hotkey:
            self._hotkey.stop()
        try:
            self.input.release_all()
        except Exception:
            pass
        self.capture.stop()
        if self.files:
            self.files.abort_all()
        for ex in (self.encode_exec, self.input_exec, self.window_exec):
            ex.shutdown(wait=False, cancel_futures=True)

    def _spawn(self, coro) -> asyncio.Task:
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    # ------------------------------------------------------------------
    # sessions / broadcast
    # ------------------------------------------------------------------
    def register(self, session) -> None:
        self.sessions.add(session)
        self._refresh_banner()

    def unregister(self, session) -> None:
        self.sessions.discard(session)
        if not any(s.controller for s in self.sessions):
            # Last controller gone: never leave keys or buttons stuck down.
            try:
                self.input_exec.submit(self.input.release_all)
            except RuntimeError:        # host already shutting down: release right here
                try:
                    self.input.release_all()
                except Exception:
                    log.exception("release_all on disconnect failed")
        self._refresh_banner()

    # ------------------------------------------------------------------
    # connection approval + sharing banner
    # ------------------------------------------------------------------
    def needs_approval(self, remote: str | None, *, proxied: bool = False) -> bool:
        c = self.cfg.control
        return c.require_approval and not (c.approve_local and not proxied and _is_loopback(remote))

    async def approve(self, remote: str, role: str, *, proxied: bool = False) -> str:
        """Ask the person at the host whether ``remote`` may connect.
        Returns 'allow', 'view' (downgrade to viewer) or 'deny'."""
        c = self.cfg.control
        if not self.needs_approval(remote, proxied=proxied):
            return "allow"
        display = f"{remote} (via proxy)" if proxied and _is_loopback(remote) else remote
        if self.approver is not None:
            return await self.approver(display, role)
        if self.ui is None or not self.ui.available:
            log.warning("denied %s: no host UI to ask for approval", display)
            return "deny"
        log.warning("waiting for the host to allow %s (%s)...", display, role)
        try:
            decision = await asyncio.wait_for(asyncio.wrap_future(self.ui.ask(display, role)),
                                              c.approval_timeout_s + 5)
        except asyncio.TimeoutError:
            decision = "deny"
        log.warning("host %s %s", {"allow": "ALLOWED", "view": "allowed VIEW-ONLY for", "deny": "DENIED"}[decision],
                    display)
        return decision

    def set_share_info(self, **info: Any) -> None:
        """What the host home window shows: one-click ``url``, pairing ``code``, ``ip``, ``port``,
        plain ``base`` address, ``network`` name/profile and ``others`` (other LAN addresses).
        Later calls update only the keys they pass."""
        self.share_info = {**(self.share_info or {}), **info}
        if self.ui is not None:
            self.ui.set_share(**self.share_info)

    def _refresh_banner(self) -> None:
        if self.ui is not None:
            self.ui.update([{"remote": s.remote, "role": "controller" if s.controller else "viewer"}
                            for s in self.sessions], self.safety.view_only)

    def _ui_view_only(self, enabled: bool) -> None:  # called on the Tk thread
        loop = self.loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(lambda: loop.create_task(self.set_view_only(enabled)))

    async def set_view_only(self, enabled: bool) -> dict[str, Any]:
        self.safety.view_only = enabled
        if enabled:
            await self._in(self.input_exec, self.input.release_all)
        st = self.safety.status()
        self.broadcast({"type": "safety", **st})
        self._refresh_banner()
        return st

    # ------------------------------------------------------------------
    # recordings
    # ------------------------------------------------------------------
    async def _recordings_housekeeping(self) -> None:
        """Recover recordings interrupted by a crash, then apply retention/size limits hourly."""
        r = self.cfg.recording
        while True:
            try:
                await self._in(None, self.recordings.recover, self.recorder.meta.get("id"))
                await self._in(None, self.recordings.cleanup, r.retention_days, r.max_total_mb * 1024 * 1024,
                               self.recorder.meta.get("id") if self.recorder.active else None)
            except Exception:
                log.exception("recording housekeeping failed")
            await asyncio.sleep(3600)

    def _ui_stop_recording(self) -> None:  # called on the Tk thread
        loop = self.loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(lambda: loop.create_task(self.recorder.stop()))

    def _on_recording_change(self, status: dict[str, Any]) -> None:
        self.broadcast({"type": "recording", **status})
        if self.ui is not None and self.cfg.recording.indicator:
            self.ui.set_recording(status)

    def broadcast(self, msg: dict[str, Any]) -> None:
        for s in list(self.sessions):
            s.send_json_soon(msg)

    def event(self, kind: str, **data: Any) -> None:
        self.recorder.log_event(kind, **data)

    # ------------------------------------------------------------------
    # safety
    # ------------------------------------------------------------------
    def panic(self, source: str) -> bool:
        return self.safety.panic(source)

    def _on_panic(self, source: str) -> None:
        # May run on the hotkey thread: release input immediately, synchronously.
        try:
            self.input.release_all()
        except Exception:
            log.exception("release_all during panic failed")
        self.capture.paused = True
        loop = self.loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(lambda: loop.create_task(self._panic_async(source)))

    async def _panic_async(self, source: str) -> None:
        for hook in self.panic_hooks:
            try:
                hook()
            except Exception:
                log.exception("panic hook failed")
        for t in list(self._macro_tasks):
            t.cancel()
        self.macro_recorder.stop()
        await self.recorder.stop()
        for s in list(self.sessions):
            await s.close(code=4001, reason=f"panic stop ({source})")
        if self.ui is not None and self.cfg.control.panic_action != "exit":
            self.ui.show_stopped(source)
        if self.cfg.control.panic_action == "exit":
            log.warning("panic_action=exit: terminating")
            await asyncio.sleep(0.2)
            os._exit(3)

    def resume(self, source: str = "host") -> None:
        if not self.safety.panicked:
            return
        self.safety.resume()
        self.capture.paused = self.paused
        log.warning("sharing resumed by %s", source)
        if self.ui is not None:
            self.ui.hide_stopped()
        for hook in list(self.resume_hooks):
            try:
                hook()
            except Exception:
                log.exception("resume hook failed")

    # ------------------------------------------------------------------
    # clipboard sync
    # ------------------------------------------------------------------
    def _start_clip_watch(self) -> None:
        if self._clip_watcher is None:
            self._clip_watcher = ClipboardWatcher(self.clipboard, self._on_host_clipboard,
                                                  self.cfg.control.clipboard_poll_s,
                                                  self.cfg.control.clipboard_max_bytes)
        self._clip_watcher.start()

    def _on_host_clipboard(self, text: str) -> None:
        if self.clip_sync and self.clip_direction in ("both", "host_to_client") and self.loop:
            self.loop.call_soon_threadsafe(self.broadcast, {"type": "clipboard", "text": text, "source": "host"})

    # ------------------------------------------------------------------
    # cursor sharing (mss doesn't capture the pointer)
    # ------------------------------------------------------------------
    async def _cursor_loop(self) -> None:
        loop = asyncio.get_running_loop()
        last = None
        while True:
            await asyncio.sleep(1 / 30)
            if not self.sessions or self.capture.area is None:
                continue
            try:
                x, y = await loop.run_in_executor(self.window_exec, self.input.position)
            except Exception:
                await asyncio.sleep(1.0)
                continue
            area = self.capture.area
            if (x, y) != last:
                last = (x, y)
                nx, ny = coords.abs_to_norm(x, y, area)
                self.broadcast({"type": "cursor", "x": round(nx, 5), "y": round(ny, 5),
                                "inside": coords.inside(x, y, area)})

    # ------------------------------------------------------------------
    # stream settings
    # ------------------------------------------------------------------
    def update_stream(self, params: dict[str, Any]) -> dict[str, Any]:
        s = self.settings
        backup = {k: getattr(s, k) for k in vars(s)}
        try:
            if "preset" in params:
                apply_preset(s, params["preset"])
            for k, v in params.items():
                if k != "preset":
                    setattr(s, k, v)
            if any(k in params for k in ("quality", "scale", "format", "width", "height")) and "preset" not in params:
                s.preset = None  # custom
            validate_config(self.cfg)
        except ValueError as e:
            for k, v in backup.items():
                setattr(s, k, v)
            raise CommandError(str(e)) from None
        if "fps" in params or "preset" in params:
            self.capture.set_fps(s.fps)
        for sess in list(self.sessions):
            sess.on_settings_changed()
        self.event("settings", **params)
        return self.stream_state()

    def stream_state(self) -> dict[str, Any]:
        s = self.settings
        return {"fps": s.fps, "preset": s.preset, "quality": s.quality, "format": s.format, "scale": s.scale,
                "width": s.width, "height": s.height, "monitor": s.monitor, "region": s.region,
                "change_detect": s.change_detect, "auto_quality": s.auto_quality,
                "max_inflight": s.max_inflight, "keyframe_interval_s": s.keyframe_interval_s,
                "paused": self.paused, "area": self.capture.area, "presets": list(PRESETS)}

    async def fresh_frame(self, timeout: float = 3.0):
        """Return a frame captured *now* (subscribing briefly if the loop is idle)."""
        slot = self.capture.slot
        v0, f = slot.latest()
        if f is not None and time.time() - f.ts < 0.2:
            return f
        ev = asyncio.Event()
        slot.register(asyncio.get_running_loop(), ev)
        self.capture.subscribe()
        was_paused = self.capture.paused
        self.capture.paused = False
        try:
            _, f = await asyncio.wait_for(slot.wait_newer(v0, ev), timeout)
            return f
        finally:
            self.capture.paused = was_paused
            self.capture.unsubscribe()
            slot.unregister(ev)

    # ------------------------------------------------------------------
    # metrics
    # ------------------------------------------------------------------
    def host_metrics(self) -> dict[str, Any]:
        return {"version": __version__, "uptime_s": round(time.time() - self.started, 1),
                "clients": len(self.sessions), "capture_backend": self.cfg.stream.capture_backend,
                "frames_captured": self.capture.frames_captured, "capture_errors": self.capture.errors,
                "last_capture_error": self.capture.last_error, "pacer_missed_ticks": self.capture.pacer.missed_ticks,
                "input_backend": self.input.name, "window_backend": self.wm.name,
                "held": self.input.held, "safety": self.safety.status(),
                "recording": self.recorder.status(), "macro_recording": self.macro_recorder.active,
                "clipboard_sync": {"enabled": self.clip_sync, "direction": self.clip_direction}}

    # ------------------------------------------------------------------
    # command dispatch
    # ------------------------------------------------------------------
    async def _in(self, executor, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(executor, fn, *args)

    def _abs(self, nx: float, ny: float):
        area = self.capture.area
        if area is None:
            raise CommandError("capture area unknown (capture not running)")
        return coords.norm_to_abs(nx, ny, area)

    def submit_input(self, ctype: str, p: dict[str, Any], session=None) -> asyncio.Future:
        """Queue an input command on the ordered input thread without awaiting it.
        Consecutive absolute mouse moves are coalesced so a fast mouse never
        builds a backlog."""
        if ctype == "input.mouse.move":
            target = self._abs(p["x"], p["y"])
            if self._pending_move is not None:
                self._pending_move = target
                fut = asyncio.get_running_loop().create_future()
                fut.set_result(None)
                return fut
            self._pending_move = target

            def do_move():
                tgt, self._pending_move = self._pending_move, None
                if tgt is not None:
                    self.input.move(*tgt)
            return asyncio.wrap_future(self.input_exec.submit(do_move))
        fn = self._input_fn(ctype, p, session)
        return asyncio.wrap_future(self.input_exec.submit(fn))

    def _input_fn(self, ctype: str, p: dict[str, Any], session=None) -> Callable[[], Any]:
        inp = self.input
        if ctype == "input.mouse.move":
            pos = self._abs(p["x"], p["y"])
            return lambda: inp.move(*pos)
        if ctype == "input.mouse.move_rel":
            area = self.capture.area or {"width": 1, "height": 1}
            sw = getattr(session, "stream_w", 0) or area["width"]
            sh = getattr(session, "stream_h", 0) or area["height"]
            dx, dy = coords.rel_to_abs_delta(p["dx"], p["dy"], area, sw, sh)
            return lambda: inp.move_rel(dx, dy)
        if ctype == "input.mouse.button":
            pos = self._abs(p["x"], p["y"]) if "x" in p else None
            return lambda: inp.button(p["button"], p["action"], p["count"], pos)
        if ctype == "input.mouse.drag":
            a, b = self._abs(p["x1"], p["y1"]), self._abs(p["x2"], p["y2"])
            return lambda: inp.drag(a, b, p["button"], p["duration_ms"])
        if ctype == "input.mouse.scroll":
            pos = self._abs(p["x"], p["y"]) if "x" in p else None
            return lambda: inp.scroll(p["dx"], p["dy"], pos)
        if ctype == "input.key":
            return lambda: inp.key(p["key"], p["action"])
        if ctype == "input.hotkey":
            keys = p["keys"]
            if IS_MAC:  # 'ctrl+c' from a Windows/Linux controller means Cmd+C on a Mac host
                keys = keys.replace("ctrl+", "win+") if isinstance(keys, str) else \
                    ["win" if k.lower() in ("ctrl", "control") else k for k in keys]
            return lambda: inp.hotkey(keys, p["hold_ms"])
        if ctype == "input.text":
            if len(p["text"]) > self.cfg.control.max_text_len:
                raise CommandError(f"text longer than {self.cfg.control.max_text_len} characters")
            return lambda: inp.type_text(p["text"])
        if ctype == "input.release_all":
            return inp.release_all
        raise CommandError(f"unhandled input command {ctype}")  # pragma: no cover

    async def execute(self, ctype: str, p: dict[str, Any], session=None, from_macro: bool = False) -> Any:
        """Run one validated command; returns result data (JSON-able) or raises."""
        if session is not None and not session.controller and ctype not in VIEWER_COMMANDS:
            raise CommandError("this session is view-only")
        if ctype in CONTROL_COMMANDS and not self.safety.control_allowed:
            raise CommandError(f"blocked: {self.safety.reason_blocked()}")
        if ctype in CONTROL_COMMANDS and self.macro_recorder.active and not from_macro:
            self.macro_recorder.record(ctype, p)
        if ctype.startswith("input."):
            self.event("input", cmd=ctype)
            return await self.submit_input(ctype, p, session)
        handler = getattr(self, "_cmd_" + ctype.replace(".", "_"), None)
        if handler is None:
            raise CommandError(f"command {ctype} is not handled by the host")
        return await handler(p, session)

    # ---- stream ---------------------------------------------------------
    async def _cmd_stream_settings(self, p, session):
        state = self.update_stream(p)
        self.broadcast({"type": "settings", "settings": state})
        return state

    async def _cmd_stream_pause(self, p, session):
        self.paused = self.capture.paused = True
        self.broadcast({"type": "settings", "settings": self.stream_state()})
        return {"paused": True}

    async def _cmd_stream_resume(self, p, session):
        if self.safety.panicked:
            raise CommandError("panic stop is active")
        self.paused = self.capture.paused = False
        self.broadcast({"type": "settings", "settings": self.stream_state()})
        return {"paused": False}

    async def _cmd_stream_keyframe(self, p, session):
        if session is not None:
            session.encoder.force_key = True
        return {}

    async def _cmd_monitors_list(self, p, session):
        mons = self.capture.monitors()
        return {"monitors": [{"index": i, **m, "label": "All monitors" if i == 0 else f"Monitor {i}"}
                             for i, m in enumerate(mons)], "current": self.settings.monitor}

    async def _cmd_metrics(self, p, session):
        out = {"host": self.host_metrics()}
        if session is not None:
            out["session"] = session.metrics()
        return out

    # ---- windows / workspaces ----------------------------------------
    async def _cmd_window_list(self, p, session):
        wins = await self._in(self.window_exec, self.wm.list_windows)
        return {"windows": [w.to_dict() for w in wins], "backend": self.wm.name,
                "monitors": await self._in(self.window_exec, self.wm.work_areas)}

    async def _cmd_window_action(self, p, session):
        wm, wid, a = self.wm, p["window"], p["action"]
        self.event("window", action=a, id=wid)
        try:
            if a in ("focus", "minimize", "maximize", "restore", "close"):
                await self._in(self.window_exec, getattr(wm, a), wid)
                return {"id": wid, "action": a}
            if a == "move":
                await self._in(self.window_exec, wm.move, wid, p["x"], p["y"])
            elif a == "resize":
                await self._in(self.window_exec, wm.resize, wid, p["width"], p["height"])
            elif a == "set_rect":
                await self._in(self.window_exec, wm.set_rect, wid, p["x"], p["y"], p["width"], p["height"])
            elif a == "snap":
                rect = await self._in(self.window_exec, lambda: wm.snap(
                    wid, p["layout"], p.get("monitor"), p["cols"], p["rows"], p["cell"], p["gap"]))
                return {"id": wid, "action": a, "rect": rect}
            elif a == "to_monitor":
                rect = await self._in(self.window_exec, wm.move_to_monitor, wid, p["monitor"])
                return {"id": wid, "action": a, "rect": rect}
            elif a == "to_workspace":
                await self._in(self.window_exec, wm.move_to_workspace, wid, p["workspace"])
        except KeyError as e:
            raise CommandError(str(e).strip("'\"")) from None
        except NotSupported as e:
            raise CommandError(f"not supported on this host: {e}") from None
        return {"id": wid, "action": a}

    async def _cmd_window_tile(self, p, session):
        try:
            rects = await self._in(self.window_exec, self.wm.tile, p["windows"], p["monitor"], p["mode"], p["gap"])
        except KeyError as e:
            raise CommandError(str(e).strip("'\"")) from None
        return {"rects": rects}

    async def _cmd_workspace_list(self, p, session):
        try:
            return {"workspaces": await self._in(self.window_exec, self.wm.list_workspaces)}
        except NotSupported as e:
            return {"workspaces": [], "note": str(e)}

    async def _cmd_workspace_switch(self, p, session):
        if "index" in p:
            try:
                await self._in(self.window_exec, self.wm.switch_workspace, p["index"])
                return {"index": p["index"]}
            except NotSupported as e:
                raise CommandError(f"{e}; use direction left/right instead") from None
        d = p["direction"]
        try:  # EWMH (Linux) can go relative by index
            spaces = await self._in(self.window_exec, self.wm.list_workspaces)
            cur = next(w["index"] for w in spaces if w.get("current"))
            target = max(0, min(len(spaces) - 1, cur + (1 if d == "right" else -1)))
            await self._in(self.window_exec, self.wm.switch_workspace, target)
            return {"index": target}
        except (NotSupported, StopIteration):
            pass
        combo = (f"ctrl+win+{d}" if IS_WINDOWS else f"ctrl+{d}" if IS_MAC else f"ctrl+alt+{d}")
        await self._in(self.input_exec, self.input.hotkey, combo, 30)
        return {"direction": d, "via": combo}

    # ---- clipboard ------------------------------------------------------
    async def _cmd_clipboard_get(self, p, session):
        if self.clip_direction == "client_to_host":
            raise CommandError("clipboard direction is client_to_host only")
        text = await self._in(None, self.clipboard.get)
        if len(text.encode("utf-8")) > self.cfg.control.clipboard_max_bytes:
            raise CommandError("host clipboard exceeds the size limit")
        return {"text": text}

    async def _cmd_clipboard_set(self, p, session):
        if self.clip_direction == "host_to_client":
            raise CommandError("clipboard direction is host_to_client only")
        text = p["text"]
        if len(text.encode("utf-8")) > self.cfg.control.clipboard_max_bytes:
            raise CommandError(f"clipboard text exceeds {self.cfg.control.clipboard_max_bytes} bytes")
        if self._clip_watcher:
            self._clip_watcher.mark(text)  # don't echo it back
        await self._in(None, self.clipboard.set, text)
        return {"bytes": len(text.encode("utf-8"))}

    async def _cmd_clipboard_sync(self, p, session):
        self.clip_sync = p["enabled"]
        if "direction" in p:
            self.clip_direction = p["direction"]
        if self.clip_sync:
            self._start_clip_watch()
        elif self._clip_watcher:
            self._clip_watcher.stop()
        state = {"enabled": self.clip_sync, "direction": self.clip_direction}
        self.broadcast({"type": "clipboard.state", **state})
        return state

    # ---- files ----------------------------------------------------------
    def _files(self) -> FileTransfers:
        if self.files is None:
            raise CommandError("file transfer is disabled on this host")
        return self.files

    async def _cmd_file_list(self, p, session):
        try:
            return {"path": p["path"], "entries": await self._in(None, self._files().list, p["path"]),
                    "root": str(self._files().root)}
        except TransferError as e:
            raise CommandError(str(e)) from None

    async def _cmd_file_upload_begin(self, p, session):
        try:
            r = await self._in(None, self._files().begin_upload, p["name"], p["size"], p["path"], p["overwrite"],
                               session)
        except TransferError as e:
            raise CommandError(str(e)) from None
        return r

    async def _cmd_file_upload_chunk(self, p, session):
        try:
            return await self._in(None, self._files().chunk, p["upload"], p["seq"], p["data"])
        except TransferError as e:
            raise CommandError(str(e)) from None

    async def _cmd_file_upload_end(self, p, session):
        try:
            r = await self._in(None, self._files().end_upload, p["upload"], p.get("sha256"))
        except TransferError as e:
            raise CommandError(str(e)) from None
        self.event("file.upload", **r)
        return r

    async def _cmd_file_upload_abort(self, p, session):
        self._files().abort(p["upload"])
        return {}

    async def _cmd_file_download(self, p, session):
        files = self._files()
        try:
            path = await self._in(None, files.stat_download, p["path"])
        except TransferError as e:
            raise CommandError(str(e)) from None
        did = secrets.token_hex(6)
        size = path.stat().st_size
        if session is not None:
            session.spawn(self._stream_download(session, did, path, size))
        return {"download": did, "name": path.name, "size": size}

    async def _stream_download(self, session, did: str, path, size: int) -> None:
        loop = asyncio.get_running_loop()
        sha = hashlib.sha256()
        sent = 0
        if self.files is None:
            raise CommandError("file transfer disabled")
        it = self.files.iter_chunks(path)
        seq = 0
        while True:
            chunk = await loop.run_in_executor(None, next, it, None)
            if chunk is None:
                break
            sha.update(chunk)
            sent += len(chunk)
            await session.send_json({"type": "file.chunk", "download": did, "seq": seq,
                                     "data": base64.b64encode(chunk).decode("ascii"),
                                     "progress": round(sent / size, 4) if size else 1.0})
            seq += 1
        await session.send_json({"type": "file.done", "download": did, "bytes": sent, "sha256": sha.hexdigest()})

    # ---- macros & layouts ---------------------------------------------
    async def _cmd_macro_list(self, p, session):
        return {"macros": [{"name": k, "description": v.get("description", ""), "steps": len(v.get("steps", [])),
                            "builtin": bool(v.get("builtin"))} for k, v in self.macros.all().items()],
                "recording": self.macro_recorder.active}

    async def _cmd_macro_save(self, p, session):
        steps = prepare_macro(p["steps"])
        self.macros.save(p["name"], {"description": p["description"], "steps": steps})
        return {"name": p["name"], "steps": len(steps)}

    async def _cmd_macro_delete(self, p, session):
        try:
            self.macros.delete(p["name"])
        except KeyError as e:
            raise CommandError(str(e).strip("'\"")) from None
        return {"name": p["name"]}

    async def _cmd_macro_run(self, p, session):
        try:
            steps = prepare_macro(self.macros.get(p["name"])["steps"])
        except KeyError as e:
            raise CommandError(str(e).strip("'\"")) from None
        task = asyncio.get_running_loop().create_task(self._run_macro(steps, p["speed"], session))
        self._macro_tasks.add(task)
        task.add_done_callback(self._macro_tasks.discard)
        return {"name": p["name"], "steps": len(steps), "started": True}

    async def _run_macro(self, steps: list[dict[str, Any]], speed: float, session) -> None:
        for step in steps:
            step = dict(step)
            delay = step.pop("delay_ms", 0) / 1000.0 / speed
            if delay:
                await asyncio.sleep(delay)
            if not self.safety.control_allowed:
                return
            t = step.pop("type")
            if t == "wait":
                await asyncio.sleep(step["ms"] / 1000.0 / speed)
                continue
            try:
                r = await self.execute(t, step, None, from_macro=True)
                if asyncio.isfuture(r):
                    await r
            except Exception as e:
                if session is not None:
                    session.send_json_soon({"type": "macro.error", "step": t, "error": str(e)})
                return

    async def _cmd_macro_record_start(self, p, session):
        self.macro_recorder.start()
        return {"recording": True}

    async def _cmd_macro_record_stop(self, p, session):
        steps = self.macro_recorder.stop()
        if p.get("name") and steps:
            steps = prepare_macro(steps)
            self.macros.save(p["name"], {"description": f"recorded {time.strftime('%Y-%m-%d %H:%M')}",
                                         "steps": steps})
        return {"recording": False, "steps": steps if not p.get("name") else len(steps), "name": p.get("name")}

    async def _cmd_layout_list(self, p, session):
        return {"layouts": [{"name": k, "rules": v.get("rules", []), "builtin": bool(v.get("builtin"))}
                            for k, v in self.layouts.all().items()]}

    async def _cmd_layout_save(self, p, session):
        if p["capture"]:
            rules = await self._in(self.window_exec, capture_layout, self.wm)
        elif p.get("rules") is not None:
            rules = p["rules"]
        else:
            raise CommandError("give rules or capture=true")
        try:
            validate_layout_rules(rules)
        except CommandError:
            raise
        self.layouts.save(p["name"], {"rules": rules})
        return {"name": p["name"], "rules": len(rules)}

    async def _cmd_layout_apply(self, p, session):
        try:
            rules = self.layouts.get(p["name"])["rules"]
        except KeyError as e:
            raise CommandError(str(e).strip("'\"")) from None
        report = await self._in(self.window_exec, apply_layout, self.wm, rules)
        self.event("layout", name=p["name"])
        return {"name": p["name"], "report": report}

    async def _cmd_layout_delete(self, p, session):
        try:
            self.layouts.delete(p["name"])
        except KeyError as e:
            raise CommandError(str(e).strip("'\"")) from None
        return {"name": p["name"]}

    # ---- snapshot / recording ----------------------------------------
    async def _cmd_snapshot(self, p, session):
        try:
            frame = await self.fresh_frame()
        except asyncio.TimeoutError:
            raise CommandError("no frame captured (capture error?)") from None
        path = await self._in(None, snapshot_png, frame, self.snap_dir)
        return {"name": path.name, "path": str(path), "url": f"/api/snapshots/{path.name}",
                "width": frame.width, "height": frame.height}

    def _recording_enabled(self) -> None:
        if not self.cfg.recording.enabled:
            raise CommandError("recording is disabled on this computer")

    async def _cmd_record_start(self, p, session):
        self._recording_enabled()
        r = self.cfg.recording
        try:
            st = self.recorder.start(self.capture, self.encode_exec, p.get("quality") or r.default_quality,
                                     p.get("fps"), min(float(p.get("seconds") or r.max_seconds), r.max_seconds),
                                     p.get("name", ""))
        except RecordingError as e:
            raise CommandError(str(e)) from None
        log.warning("recording started by %s", getattr(session, "remote", "host"))
        return st

    async def _cmd_record_pause(self, p, session):
        try:
            return self.recorder.pause()
        except RecordingError as e:
            raise CommandError(str(e)) from None

    async def _cmd_record_resume(self, p, session):
        try:
            return self.recorder.resume()
        except RecordingError as e:
            raise CommandError(str(e)) from None

    async def _cmd_record_stop(self, p, session):
        meta = await self.recorder.stop()
        if meta is None:
            raise CommandError("not recording")
        return {"recording": False, "saved": meta}

    async def _cmd_record_cancel(self, p, session):
        if not self.recorder.active:
            raise CommandError("not recording")
        await self.recorder.cancel()
        return {"recording": False, "cancelled": True}

    async def _cmd_record_status(self, p, session):
        return {**self.recorder.status(), "exports": self._exports, "export_formats": export_capabilities(),
                "enabled": self.cfg.recording.enabled}

    def _rec_call(self, fn, *args):
        try:
            return fn(*args)
        except RecordingError as e:
            raise CommandError(str(e)) from None

    async def _cmd_record_list(self, p, session):
        self._recording_enabled()
        items = await self._in(None, self._rec_call, self.recordings.list, p["query"], p["sort"])
        return {"recordings": items, "active": self.recorder.meta.get("id") if self.recorder.active else None}

    async def _cmd_record_rename(self, p, session):
        return await self._in(None, self._rec_call, self.recordings.rename, p["recording"], p["name"])

    async def _cmd_record_delete(self, p, session):
        if self.recorder.active and self.recorder.meta.get("id") == p["recording"]:
            raise CommandError("stop the recording before deleting it")
        if p["recording"] in self._exports:
            raise CommandError("wait for the export to finish")
        await self._in(None, self._rec_call, self.recordings.delete, p["recording"])
        log.warning("recording %s deleted by %s", p["recording"], getattr(session, "remote", "host"))
        return {"deleted": p["recording"]}

    async def _cmd_record_storage(self, p, session):
        u = await self._in(None, self.recordings.usage)
        r = self.cfg.recording
        return {**u, "max_total_bytes": r.max_total_mb * 1024 * 1024, "retention_days": r.retention_days,
                "min_free_bytes": r.min_free_mb * 1024 * 1024}

    async def _cmd_record_export(self, p, session):
        rid = p["recording"]
        d = self._rec_call(self.recordings.dir_for, rid)
        if self.recorder.active and self.recorder.meta.get("id") == rid:
            raise CommandError("stop the recording before exporting it")
        caps = export_capabilities()
        if not (caps["mp4"] or caps["webm"]):
            raise CommandError("video export needs ffmpeg or OpenCV (pip install opencv-python-headless)")
        if rid in self._exports:
            return {"exporting": True, "progress": self._exports[rid]}
        self._exports[rid] = 0.0
        loop = asyncio.get_running_loop()

        def progress(f: float) -> None:
            loop.call_soon_threadsafe(self._export_progress, rid, f)

        async def run() -> None:
            try:
                out = await self._in(None, export_video, d, progress)
                self.broadcast({"type": "record.export", "recording": rid, "done": True, "progress": 1.0,
                                "file": out.name, "url": f"/api/recordings/{rid}/{out.name}"})
            except Exception as e:  # report every failure to the user
                log.exception("export of %s failed", rid)
                self.broadcast({"type": "record.export", "recording": rid, "done": True, "error": str(e)})
            finally:
                self._exports.pop(rid, None)
        self._spawn(run())
        return {"exporting": True, "progress": 0.0}

    def _export_progress(self, rid: str, f: float) -> None:
        if rid in self._exports:
            self._exports[rid] = round(f, 3)
            self.broadcast({"type": "record.export", "recording": rid, "done": False, "progress": round(f, 3)})

    # ---- safety -----------------------------------------------------------
    async def _cmd_safety_panic(self, p, session):
        self.panic(f"client {getattr(session, 'remote', '?')}")
        return {"panicked": True}

    async def _cmd_safety_view_only(self, p, session):
        return await self.set_view_only(p["enabled"])

    async def _cmd_safety_status(self, p, session):
        return self.safety.status()


def make_synthetic_host(cfg: Config, **kw) -> Host:
    """Host with a synthetic screen and recording input/window backends (tests, demos)."""
    from .control.windows_base import NullWindowManager, WindowInfo
    from .control.clipboard import MemoryClipboard
    wm = kw.pop("window_manager", None) or NullWindowManager([
        WindowInfo("0x1", "Editor - main.py", "code.exe", 100, 10, 10, 800, 600),
        WindowInfo("0x2", "Terminal", "WindowsTerminal.exe", 101, 900, 10, 600, 400),
        WindowInfo("0x3", "Browser", "chrome.exe", 102, 200, 200, 1000, 700, focused=True),
    ])
    return Host(cfg, grabber_factory=kw.pop("grabber_factory", lambda: SyntheticGrabber()),
                input_backend=kw.pop("input_backend", None) or NullInput(), window_manager=wm,
                clipboard=kw.pop("clipboard", None) or MemoryClipboard(), enable_hotkey=False,
                enable_ui=False, **kw)


__all__ = ["Host", "make_synthetic_host"]
