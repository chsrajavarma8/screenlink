"""Host-side UI: the Allow / Deny connection popup, the optional
"your screen is being shared" banner, and the share window (one-click link,
QR code, Copy link) that hides itself while someone is connected.

Everything Tk runs on ONE dedicated thread (Tk is not thread-safe); other
threads talk to it through a queue. If no GUI is available (headless Linux,
no tkinter), ``available`` is False and the caller decides what to do.

Security notes
--------------
* The popup defaults to **Deny**: Enter/Escape/closing the window/timeout all deny.
* Each request is shown for at most ``timeout_s`` seconds, then auto-denied.
* The banner stays on top while anyone is connected, shows who and with what
  rights, and offers *View only* and *Stop sharing* (= panic) buttons.
* On Windows the banner is a no-activate tool window: it never steals keyboard
  focus from the app being remote-controlled and is hidden from the window list.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from concurrent.futures import Future
from typing import Any, Callable

from .platform_utils import IS_WINDOWS

log = logging.getLogger(__name__)

ALLOW, VIEW, DENY = "allow", "view", "deny"

BG = "#14161c"
FG = "#e8eaf0"
MUTED = "#9aa3b5"
RED = "#e5484d"
GREEN = "#2f9e63"
BLUE = "#3b6fd8"
BTN = "#2a2f3a"


class HostUI:
    def __init__(self, on_stop: Callable[[], Any], on_view_only: Callable[[bool], None],
                 timeout_s: int = 30, on_stop_recording: Callable[[], None] | None = None,
                 on_resume: Callable[[], None] | None = None, banner: bool = True) -> None:
        self.banner = banner
        self._share: Any = None            # share window
        self._share_widgets: dict[str, Any] = {}
        self._share_hidden_by_user = False
        self._share_url = ""
        self._share_info: dict[str, Any] = {}
        self._connected = False
        self._was_connected = False
        self._sessions: list[dict[str, str]] = []
        self._is_stopped = False
        self.on_stop = on_stop
        self.on_resume = on_resume
        self._stopped: Any = None          # "sharing stopped -- Resume?" window
        self.on_stop_recording = on_stop_recording
        self.on_view_only = on_view_only
        self.timeout_s = timeout_s
        self.available = False
        self.error: str | None = None
        self._q: queue.Queue[tuple] = queue.Queue()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._tk: Any = None
        self._root: Any = None
        self._banner: Any = None
        self._banner_text: Any = None
        self._view_btn: Any = None
        self._view_only = False
        self._banner_dragged = False
        self._rec: Any = None              # recording indicator window
        self._rec_label: Any = None
        self._rec_state: dict[str, Any] = {}

    # ------------------------------------------------------------------ API
    def start(self) -> bool:
        self._thread = threading.Thread(target=self._run, name="screenlink-host-ui", daemon=True)
        self._thread.start()
        self._ready.wait(5.0)
        return self.available

    def ask(self, remote: str, role: str) -> Future[str]:
        fut: Future[str] = Future()
        if not self.available:
            fut.set_result(DENY)
        else:
            self._q.put(("ask", remote, role, fut))
        return fut

    def update(self, sessions: list[dict[str, str]], view_only: bool) -> None:
        if self.available:
            self._q.put(("update", list(sessions), bool(view_only)))

    def set_recording(self, status: dict[str, Any]) -> None:
        """Show / update / hide the always-on-top 'Recording' indicator on the host screen."""
        if self.available:
            self._q.put(("rec", dict(status), time.monotonic()))

    def set_share(self, **info: Any) -> None:
        """Show / refresh the host home window: IP, port, one-click link, QR code, pairing code.
        Keys: url (one-click link), code, ttl_s, ip, port, base (plain address), network, others."""
        if self.available:
            self._q.put(("share", dict(info)))

    def show_stopped(self, source: str) -> None:
        """After an emergency stop: tell the host person and offer 'Resume sharing'."""
        if self.available:
            self._q.put(("stopped", source))

    def hide_stopped(self) -> None:
        if self.available:
            self._q.put(("resumed",))

    def stop(self) -> None:
        if self.available:
            self._q.put(("stop",))

    # ------------------------------------------------------------------ Tk thread
    def _run(self) -> None:
        try:
            import tkinter as tk
            self._tk = tk
            root = tk.Tk()
            root.withdraw()
            root.title("ScreenLink")
            self._root = root
            self.available = True
        except Exception as e:  # no display / no tkinter
            self.error = f"{type(e).__name__}: {e}"
            self._ready.set()
            return
        self._ready.set()
        root.after(50, self._poll)
        try:
            root.mainloop()
        finally:
            self.available = False

    def _poll(self) -> None:
        try:
            while True:
                item = self._q.get_nowait()
                kind = item[0]
                if kind == "ask":
                    self._show_request(*item[1:])
                elif kind == "update":
                    self._connected = bool(item[1])
                    self._sessions = list(item[1])
                    self._view_only = bool(item[2])
                    self._render_share_status()
                    self._refresh_share_visibility()
                    if self.banner:
                        self._update_banner(item[1], item[2])
                elif kind == "share":
                    self._show_share(item[1])
                elif kind == "rec":
                    self._update_recording(item[1], item[2])
                elif kind == "stopped":
                    self._is_stopped = True
                    self._render_share_status()
                    self._show_stopped(item[1])
                elif kind == "resumed":
                    self._is_stopped = False
                    self._render_share_status()
                    self._close_stopped()
                elif kind == "stop":
                    self._root.quit()
                    return
        except queue.Empty:
            pass
        except Exception:
            log.exception("host UI error")
        self._root.after(50, self._poll)

    # ------------------------------------------------------------------ recording indicator
    def _update_recording(self, status: dict[str, Any], at: float) -> None:
        tk = self._tk
        self._rec_state = {**status, "_at": at}
        if not status.get("recording"):
            if self._rec is not None:
                self._rec.destroy()
                self._rec = self._rec_label = None
            return
        if self._rec is None:
            w = tk.Toplevel(self._root, bg=RED, padx=2, pady=2)
            w.overrideredirect(True)
            w.attributes("-topmost", True)
            inner = tk.Frame(w, bg=BG, padx=10, pady=5)
            inner.pack()
            tk.Label(inner, text="\u25cf", fg=RED, bg=BG, font=("Segoe UI", 11, "bold")).pack(side="left")
            self._rec_label = tk.Label(inner, text="", fg=FG, bg=BG, font=("Segoe UI", 10, "bold"))
            self._rec_label.pack(side="left", padx=(6, 10))
            if self.on_stop_recording is not None:
                tk.Button(inner, text="Stop recording", bg=RED, fg="white", activebackground=RED,
                          activeforeground="white", relief="flat", bd=0, padx=10, pady=3,
                          font=("Segoe UI", 9, "bold"), cursor="hand2",
                          command=self.on_stop_recording).pack(side="left")
            w.update_idletasks()
            w.geometry(f"+{w.winfo_screenwidth() - w.winfo_reqwidth() - 16}+16")
            if IS_WINDOWS:
                self._no_activate(w)
            self._rec = w
            self._tick_recording()
        self._render_recording()

    def _render_recording(self) -> None:
        st = self._rec_state
        if self._rec_label is None:
            return
        el = float(st.get("elapsed", 0.0))
        if not st.get("paused"):
            el += time.monotonic() - st.get("_at", time.monotonic())
        m, sec = divmod(int(el), 60)
        h, m = divmod(m, 60)
        clock = f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"
        self._rec_label.config(text=f"{'Recording paused' if st.get('paused') else 'Recording your screen'}  {clock}")

    def _tick_recording(self) -> None:
        if self._rec is None:
            return
        self._render_recording()
        self._root.after(500, self._tick_recording)

    # ------------------------------------------------------------------ popup
    def _show_request(self, remote: str, role: str, fut: Future[str]) -> None:
        tk = self._tk
        win = tk.Toplevel(self._root, bg=BG, padx=22, pady=18)
        win.title("ScreenLink - connection request")
        win.resizable(False, False)
        win.attributes("-topmost", True)
        done = {"v": False}

        def finish(result: str) -> None:
            if done["v"]:
                return
            done["v"] = True
            if not fut.done():
                fut.set_result(result)
            win.destroy()

        wants = "control this computer" if role == "controller" else "view your screen"
        tk.Label(win, text="Connection request", bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack(anchor="w")
        tk.Label(win, text=f"{remote} wants to {wants}", bg=BG, fg=FG,
                 font=("Segoe UI", 14, "bold"), wraplength=440, justify="left").pack(anchor="w", pady=(4, 2))
        tk.Label(win, text="They will see everything on your screen" +
                 (" and can use your mouse and keyboard." if role == "controller" else "."),
                 bg=BG, fg=MUTED, font=("Segoe UI", 10), wraplength=440, justify="left").pack(anchor="w")
        countdown = tk.Label(win, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        countdown.pack(anchor="w", pady=(10, 0))

        row = tk.Frame(win, bg=BG)
        row.pack(fill="x", pady=(14, 0))

        def button(text, color, result, key):
            b = tk.Button(row, text=text, bg=color, fg="white", activebackground=color, activeforeground="white",
                          relief="flat", bd=0, padx=14, pady=7, font=("Segoe UI", 10, "bold"),
                          highlightthickness=2, highlightcolor="white", highlightbackground=BG,
                          underline=text.lower().index(key), cursor="hand2", command=lambda: finish(result))
            b.pack(side="right", padx=(8, 0))
            win.bind(f"<Alt-{key}>", lambda e: finish(result))
            return b

        # keyboard: Alt+D / Esc / Enter deny, Alt+V view only, Alt+C (or Alt+A) allow
        deny = button("Deny", RED, DENY, "d")
        if role == "controller":
            button("Allow view only", BLUE, VIEW, "v")
            button("Allow control", GREEN, ALLOW, "c")
        else:
            button("Allow", GREEN, VIEW, "a")
        win.protocol("WM_DELETE_WINDOW", lambda: finish(DENY))
        win.bind("<Escape>", lambda e: finish(DENY))
        win.bind("<Return>", lambda e: finish(DENY))  # safe default: Enter denies
        deny.focus_set()

        left = {"s": self.timeout_s}

        def tick():
            if done["v"]:
                return
            if left["s"] <= 0:
                finish(DENY)
                return
            countdown.config(text=f"Automatically denied in {left['s']} s")
            left["s"] -= 1
            win.after(1000, tick)

        tick()
        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        x = (win.winfo_screenwidth() - w) // 2
        y = (win.winfo_screenheight() - h) // 3
        win.geometry(f"+{x}+{y}")
        win.lift()
        win.focus_force()
        win.bell()

    # ------------------------------------------------------------------ share window (host home)
    def _refresh_share_visibility(self) -> None:
        w = self._share
        if w is None:
            return
        if self._share_hidden_by_user:
            w.withdraw()
        elif self._connected and not self._was_connected:
            w.iconify()  # nothing covers the screen during a session; still one click away in the taskbar
        elif not self._connected and self._was_connected:
            w.deiconify()
        self._was_connected = self._connected

    def _copy(self, text: str, key: str, label: str) -> None:
        try:
            self._root.clipboard_clear()
            self._root.clipboard_append(text)
            self._root.update()
            btn = self._share_widgets.get(key)
            if btn is not None:
                btn.config(text="Copied ✓")
                btn.after(1500, lambda: btn.config(text=label))
        except Exception:
            log.exception("copy failed")

    def _btn(self, parent: Any, text: str, color: str, command: Callable[[], Any], bold: bool = True) -> Any:
        tk = self._tk
        return tk.Button(parent, text=text, bg=color, fg="white" if color != BTN else FG, activebackground=color,
                         activeforeground="white" if color != BTN else FG, relief="flat", bd=0, padx=12, pady=5,
                         font=("Segoe UI", 10, "bold" if bold else "normal"), cursor="hand2", command=command)

    def _make_share(self) -> None:
        tk = self._tk
        win = tk.Toplevel(self._root, bg=BG, padx=20, pady=16)
        win.title("ScreenLink")
        win.resizable(False, False)
        head = tk.Frame(win, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="ScreenLink", bg=BG, fg=FG, font=("Segoe UI", 15, "bold")).pack(side="left")
        status = tk.Label(head, text="", bg=BG, fg=GREEN, font=("Segoe UI", 10, "bold"))
        status.pack(side="right")

        tk.Label(win, text="Connect from a phone, tablet or computer on the same Wi-Fi", bg=BG, fg=MUTED,
                 font=("Segoe UI", 10)).pack(anchor="w", pady=(2, 10))
        grid = tk.Frame(win, bg=BG)
        grid.pack(fill="x")
        vals: dict[str, Any] = {}
        for r, (key, title) in enumerate((("ip", "IP ADDRESS"), ("port", "PORT"), ("base", "ADDRESS"),
                                          ("network", "NETWORK"))):
            tk.Label(grid, text=title, bg=BG, fg=MUTED, font=("Segoe UI", 9, "bold")).grid(
                row=r, column=0, sticky="w", pady=2)
            big = key == "ip"
            vals[key] = tk.Label(grid, text="", bg=BG, fg=FG, font=("Consolas", 16 if big else 11,
                                                                     "bold" if big else "normal"))
            vals[key].grid(row=r, column=1, sticky="w", padx=(14, 8), pady=2)
        copy_ip = self._btn(grid, "Copy IP", BTN, lambda: self._copy(self._share_info.get("ip", ""), "copy_ip",
                                                                     "Copy IP"), bold=False)
        copy_ip.grid(row=0, column=2, sticky="e")
        copy_addr = self._btn(grid, "Copy address", BTN,
                              lambda: self._copy(self._share_info.get("base", ""), "copy_addr", "Copy address"),
                              bold=False)
        copy_addr.grid(row=2, column=2, sticky="e")
        grid.columnconfigure(1, weight=1)

        tk.Label(win, text="Fastest: send this one-click link (pairing code included)", bg=BG, fg=MUTED,
                 font=("Segoe UI", 10)).pack(anchor="w", pady=(12, 4))
        row = tk.Frame(win, bg=BG)
        row.pack(fill="x")
        link = tk.Entry(row, bg=BTN, fg=FG, readonlybackground=BTN, insertbackground=FG, relief="flat",
                        font=("Consolas", 10), width=40)
        link.pack(side="left", fill="x", expand=True, ipady=6)
        copy = self._btn(row, "Copy link", BLUE, lambda: self._copy(self._share_url, "copy", "Copy link"))
        copy.pack(side="left", padx=(8, 0))

        body = tk.Frame(win, bg=BG)
        body.pack(fill="x", pady=(12, 0))
        qr = tk.Canvas(body, bg="white", highlightthickness=0, width=1, height=1)
        qr.pack(side="left")
        info = tk.Frame(body, bg=BG)
        info.pack(side="left", fill="both", expand=True, padx=(16, 0))
        tk.Label(info, text="Phone: scan the QR code with the camera", bg=BG, fg=MUTED,
                 font=("Segoe UI", 10)).pack(anchor="w")
        tk.Label(info, text="Or open the address and type the code:", bg=BG, fg=MUTED,
                 font=("Segoe UI", 10)).pack(anchor="w", pady=(10, 0))
        code = tk.Label(info, text="", bg=BG, fg=FG, font=("Segoe UI", 24, "bold"))
        code.pack(anchor="w")
        tk.Label(info, text="Single use, 5 minutes. A new code appears\nafter each connection. You still click Allow.",
                 bg=BG, fg=MUTED, font=("Segoe UI", 9), justify="left").pack(anchor="w", pady=(6, 0))

        tk.Label(win, text="CONNECTED", bg=BG, fg=MUTED, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(14, 2))
        viewers = tk.Label(win, text="", bg=BG, fg=FG, font=("Segoe UI", 10), justify="left")
        viewers.pack(anchor="w")
        others = tk.Label(win, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), justify="left")
        others.pack(anchor="w", pady=(6, 0))

        bottom = tk.Frame(win, bg=BG)
        bottom.pack(fill="x", pady=(12, 0))
        stop = self._btn(bottom, "Stop sharing", RED, self.on_stop)
        stop.pack(side="left")
        resume = self._btn(bottom, "Resume sharing", GREEN, lambda: self.on_resume() if self.on_resume else None)

        def hide() -> None:
            self._share_hidden_by_user = True
            win.withdraw()

        self._btn(bottom, "Hide", BTN, hide, bold=False).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", hide)
        self._share = win
        self._share_widgets = {"link": link, "copy": copy, "qr": qr, "code": code, "status": status,
                               "viewers": viewers, "others": others, "stop": stop, "resume": resume,
                               "copy_ip": copy_ip, "copy_addr": copy_addr, **vals}

    def _render_share_status(self) -> None:
        w = self._share_widgets
        if not w:
            return
        n = len(self._sessions)
        if self._is_stopped:
            w["status"].config(text="■ Stopped", fg=RED)
            w["stop"].pack_forget()
            w["resume"].pack(side="left")
        else:
            w["status"].config(text=f"● Sharing · {n} connected" if n else "● Ready · waiting for a connection",
                               fg=GREEN)
            w["resume"].pack_forget()
            w["stop"].pack(side="left")
        if n:
            def right(s: dict[str, str]) -> str:
                return "control" if s["role"] == "controller" and not self._view_only else "view only"
            lines = [f"{s['remote']}  ·  {right(s)}" for s in self._sessions[:4]]
            if n > 4:
                lines.append(f"+{n - 4} more")
            w["viewers"].config(text="\n".join(lines), fg=FG)
        else:
            w["viewers"].config(text="Nobody yet", fg=MUTED)

    def _draw_qr(self, canvas: Any, text: str) -> None:
        try:
            import segno
        except ImportError:
            canvas.pack_forget()
            return
        rows = list(segno.make(text, error="m").matrix_iter(scale=1, border=2))
        cell = max(3, 168 // max(1, len(rows)))
        size = cell * len(rows)
        canvas.config(width=size, height=size)
        canvas.delete("all")
        for y, r in enumerate(rows):
            for x, dark in enumerate(r):
                if dark:
                    canvas.create_rectangle(x * cell, y * cell, (x + 1) * cell, (y + 1) * cell, fill="black", width=0)

    def _show_share(self, info: dict[str, Any]) -> None:
        first = self._share is None
        if first:
            self._make_share()
        w = self._share_widgets
        self._share_info = info
        url, code = info.get("url", ""), info.get("code")
        self._share_url = url
        w["link"].config(state="normal")
        w["link"].delete(0, "end")
        w["link"].insert(0, url)
        w["link"].config(state="readonly")
        w["code"].config(text=f"{code[:3]} {code[3:]}" if code else "")
        w["ip"].config(text=info.get("ip") or "no network")
        w["port"].config(text=str(info.get("port", "")))
        w["base"].config(text=(info.get("base") or "").rstrip("/"))
        w["network"].config(text=info.get("network") or "unknown")
        others = info.get("others") or []
        w["others"].config(text=("Other addresses of this computer: " + ", ".join(others)) if others else "")
        self._draw_qr(w["qr"], url)
        self._render_share_status()
        if first:
            win = self._share
            win.update_idletasks()
            win.geometry(f"+{(win.winfo_screenwidth() - win.winfo_reqwidth()) // 2}"
                         f"+{max(0, (win.winfo_screenheight() - win.winfo_reqheight()) // 4)}")
            if self._connected:
                win.iconify()
                self._was_connected = True
            else:
                win.lift()

    # ------------------------------------------------------------------ emergency stop
    def _close_stopped(self) -> None:
        if self._stopped is not None:
            try:
                self._stopped.destroy()
            except Exception:
                pass
            self._stopped = None

    def _show_stopped(self, source: str) -> None:
        tk = self._tk
        self._close_stopped()
        win = tk.Toplevel(self._root, bg=BG, padx=22, pady=18)
        self._stopped = win
        win.title("ScreenLink - sharing stopped")
        win.resizable(False, False)
        win.attributes("-topmost", True)
        tk.Label(win, text="Emergency stop", bg=BG, fg=RED, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        tk.Label(win, text="Sharing is stopped", bg=BG, fg=FG,
                 font=("Segoe UI", 14, "bold")).pack(anchor="w", pady=(4, 2))
        tk.Label(win, text=f"Everyone was disconnected ({source}). Nobody can connect, even with a new code, "
                 "until you resume.", bg=BG, fg=MUTED, font=("Segoe UI", 10), wraplength=440,
                 justify="left").pack(anchor="w")
        row = tk.Frame(win, bg=BG)
        row.pack(fill="x", pady=(14, 0))

        def resume() -> None:
            self._close_stopped()
            if self.on_resume:
                self.on_resume()

        tk.Button(row, text="Resume sharing", bg=GREEN, fg="white", activebackground=GREEN,
                  activeforeground="white", relief="flat", bd=0, padx=14, pady=7, font=("Segoe UI", 10, "bold"),
                  cursor="hand2", command=resume).pack(side="right", padx=(8, 0))
        tk.Button(row, text="Keep stopped", bg=BTN, fg=FG, activebackground=BTN, activeforeground=FG,
                  relief="flat", bd=0, padx=14, pady=7, font=("Segoe UI", 10),
                  cursor="hand2", command=self._close_stopped).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", self._close_stopped)
        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        win.geometry(f"+{(win.winfo_screenwidth() - w) // 2}+{(win.winfo_screenheight() - h) // 3}")
        win.lift()

    # ------------------------------------------------------------------ banner
    def _make_banner(self) -> None:
        tk = self._tk
        b = tk.Toplevel(self._root, bg=RED, padx=2, pady=2)
        b.overrideredirect(True)
        b.attributes("-topmost", True)
        try:
            b.attributes("-alpha", 0.94)
        except Exception:
            pass
        inner = tk.Frame(b, bg=BG, padx=12, pady=6)
        inner.pack()
        dot = tk.Label(inner, text="●", bg=BG, fg=RED, font=("Segoe UI", 12))
        dot.pack(side="left")
        self._banner_text = tk.Label(inner, text="", bg=BG, fg=FG, font=("Segoe UI", 10, "bold"))
        self._banner_text.pack(side="left", padx=(6, 14))
        self._view_btn = tk.Button(inner, text="View only", bg=BTN, fg=FG, activebackground=BTN,
                                   activeforeground=FG, relief="flat", bd=0, padx=10, pady=3,
                                   font=("Segoe UI", 9), cursor="hand2",
                                   command=lambda: self.on_view_only(not self._view_only))
        self._view_btn.pack(side="left", padx=(0, 6))
        tk.Button(inner, text="Stop sharing", bg=RED, fg="white", activebackground=RED, activeforeground="white",
                  relief="flat", bd=0, padx=10, pady=3, font=("Segoe UI", 9, "bold"), cursor="hand2",
                  command=self.on_stop).pack(side="left")

        # drag to move
        drag = {"x": 0, "y": 0}

        def start(e):
            drag["x"], drag["y"] = e.x_root - b.winfo_x(), e.y_root - b.winfo_y()

        def move(e):
            self._banner_dragged = True
            b.geometry(f"+{e.x_root - drag['x']}+{e.y_root - drag['y']}")

        for w in (inner, dot, self._banner_text):
            w.bind("<ButtonPress-1>", start)
            w.bind("<B1-Motion>", move)

        self._banner_dragged = False
        if IS_WINDOWS:
            self._no_activate(b)
        self._banner = b

    @staticmethod
    def _no_activate(win) -> None:
        """WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW: never take focus, not in Alt+Tab / window list."""
        try:
            import ctypes
            u = ctypes.windll.user32
            hwnd = u.GetParent(win.winfo_id()) or win.winfo_id()
            GWL_EXSTYLE = -20
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u.SetWindowLongW(hwnd, GWL_EXSTYLE, style | 0x08000000 | 0x00000080)
        except Exception:
            pass

    def _update_banner(self, sessions: list[dict[str, str]], view_only: bool) -> None:
        self._view_only = view_only
        if not sessions:
            if self._banner is not None:
                self._banner.withdraw()
            return
        if self._banner is None:
            self._make_banner()
        people = ", ".join(f"{s['remote']} ({'control' if s['role'] == 'controller' and not view_only else 'view'})"
                           for s in sessions[:3])
        if len(sessions) > 3:
            people += f" +{len(sessions) - 3} more"
        self._banner_text.config(text=f"Sharing your screen with {people}")
        self._view_btn.config(text="Allow control" if view_only else "View only")
        self._banner.deiconify()
        self._banner.attributes("-topmost", True)
        self._banner.update_idletasks()
        if not self._banner_dragged:  # keep it top-centre as the text changes width
            b = self._banner
            b.geometry(f"+{(b.winfo_screenwidth() - b.winfo_reqwidth()) // 2}+8")
