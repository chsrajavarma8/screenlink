"""aiohttp server: web UI, WebSocket stream/control endpoint and a small REST API.

Endpoints
---------
GET  /                      web client (static)
GET  /ws                    WebSocket. First message must be {"type":"auth","token":...} within 5 s
GET  /api/health            {"ok", "auth", "pairing", "panicked"}               (no auth)
POST /api/pair              {"code": "123456"} -> {"token": ...}                (rate-limited)
POST /api/panic             kill switch (token required, except from loopback)
POST /api/resume            clear panic (loopback + token only)
GET  /api/metrics           host + per-session telemetry                        (token)
GET  /api/snapshot          fresh PNG screenshot                                (token)
GET  /api/snapshots/{name}  a saved snapshot                                    (token)
GET  /api/files/download    ?path=... direct file download from transfer root   (token)
GET  /api/recordings/{id}/{file}  recording video / index / export              (token)
POST /api/logout            revoke this token and close its sessions             (bearer only)

HTTP API auth: ``Authorization: Bearer <token>``. "(token)" means a token with a live WebSocket
connection the host approved (the master token included); snapshots, files and recordings
also need that connection to have control.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import ssl
from pathlib import Path
from dataclasses import dataclass, field
from urllib.parse import quote, urlparse

from aiohttp import WSMsgType, web

from ..capture.recorder import RecordingError
from ..control.commands import CommandError, validate
from ..control.files import TransferError
from .auth import Authenticator
from .session import Session

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "client" / "web"
AUTH_TIMEOUT_S = 5.0

SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",  # a remote-control UI must never be framed (click-jacking)
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
                                "connect-src 'self' ws: wss:; style-src 'self'; script-src 'self'; "
                                "frame-ancestors 'none'"),
}


_PROXY_HEADERS = ("Forwarded", "X-Forwarded-For", "X-Real-IP", "CF-Connecting-IP", "True-Client-IP")
_IPNet = ipaddress.IPv4Network | ipaddress.IPv6Network
_IPAddr = ipaddress.IPv4Address | ipaddress.IPv6Address


def content_disposition(filename: str) -> str:
    """``attachment`` header that is safe for any file name (RFC 6266 / RFC 5987).

    The plain ``filename=`` fallback keeps only ``[A-Za-z0-9._-]`` so quotes, semicolons,
    CR/LF and other header-breaking characters can never get through; the exact
    (Unicode) name travels percent-encoded in ``filename*``."""
    fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).strip("._")[:120] or "download"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _is_loopback(remote: str | None) -> bool:
    try:
        return ipaddress.ip_address((remote or "").split("%")[0]).is_loopback
    except ValueError:
        return False


def _parse_ip(raw: str | None) -> _IPAddr | None:
    s = (raw or "").strip().strip('"').strip("'")
    if not s:
        return None
    if s.startswith("["):
        end = s.find("]")
        if end == -1:
            return None
        s = s[1:end]
    elif s.count(":") == 1:  # IPv4:port
        s = s.split(":", 1)[0]
    s = s.split("%", 1)[0]
    try:
        return ipaddress.ip_address(s)
    except ValueError:
        return None


def _ip_in_networks(addr: _IPAddr | None, nets: tuple[_IPNet, ...]) -> bool:
    if addr is None:
        return False
    return any(
        (isinstance(addr, ipaddress.IPv4Address) and isinstance(net, ipaddress.IPv4Network) and addr in net)
        or (isinstance(addr, ipaddress.IPv6Address) and isinstance(net, ipaddress.IPv6Network) and addr in net)
        for net in nets
    )


def _extract_forwarded_ip(request: web.Request, trusted_nets: tuple[_IPNet, ...]) -> str | None:
    candidates: list[_IPAddr] = []
    xff = request.headers.get("X-Forwarded-For")
    if xff:
        for part in xff.split(","):
            addr = _parse_ip(part)
            if addr is not None:
                candidates.append(addr)
    elif "Forwarded" in request.headers:
        for item in request.headers["Forwarded"].split(","):
            for param in item.split(";"):
                k, sep, v = param.strip().partition("=")
                if sep and k.lower() == "for":
                    addr = _parse_ip(v)
                    if addr is not None:
                        candidates.append(addr)
    if candidates:
        for addr in reversed(candidates):
            if not _ip_in_networks(addr, trusted_nets):
                return str(addr)
        return str(candidates[0])
    for hdr in ("CF-Connecting-IP", "True-Client-IP", "X-Real-IP"):
        addr = _parse_ip(request.headers.get(hdr))
        if addr is not None:
            return str(addr)
    return None


@web.middleware
async def security_headers(request: web.Request, handler):
    resp = await handler(request)
    if not isinstance(resp, web.WebSocketResponse):
        for k, v in SECURITY_HEADERS.items():
            resp.headers.setdefault(k, v)
    return resp


@dataclass
class _Live:
    """The host-approved WebSocket sessions that use one token."""
    role: str
    sessions: set[Session] = field(default_factory=set)


class Server:
    def __init__(self, host, auth: Authenticator) -> None:
        self.host = host
        self.auth = auth
        self.cfg = host.cfg
        self._trusted_proxies: tuple[_IPNet, ...] = tuple(
            ipaddress.ip_network(entry, strict=False) for entry in self.cfg.server.trusted_proxies
        )
        # token -> its approved live sessions. REST access needs a live connection the host allowed.
        self._live: dict[str, _Live] = {}
        host.panic_hooks.append(self._revoke_all)
        host.resume_hooks.append(self._fresh_code_after_resume)
        # WebSockets that hold a client slot but are not a Session yet: waiting for the auth
        # message or for the host's Allow / Deny. They count against max_clients.
        self._pending = 0
        self.app = web.Application(middlewares=[security_headers], client_max_size=8 * 1024 * 1024)
        r = self.app.router
        r.add_get("/", self.index)
        r.add_get("/ws", self.websocket)
        r.add_get("/api/health", self.health)
        r.add_post("/api/pair", self.pair)
        r.add_post("/api/panic", self.api_panic)
        r.add_post("/api/resume", self.api_resume)
        r.add_get("/api/metrics", self.api_metrics)
        r.add_get("/api/snapshot", self.api_snapshot)
        r.add_get("/api/snapshots/{name}", self.api_snapshot_file)
        r.add_get("/api/files/download", self.api_download)
        r.add_post("/api/logout", self.api_logout)
        r.add_get("/api/recordings/{id}/{file}", self.api_recording_file)
        if WEB_DIR.is_dir():
            r.add_static("/static/", WEB_DIR, show_index=False)
        self.app.on_startup.append(self._on_startup)
        self.app.on_shutdown.append(self._on_shutdown)

    async def _on_startup(self, app):
        await self.host.start()

    async def _on_shutdown(self, app):
        for s in list(self.host.sessions):
            await s.close(code=1001, reason="server shutting down")
        await self.host.stop()

    # ---- helpers ------------------------------------------------------
    def remote(self, request: web.Request) -> str:
        peer = request.remote or "?"
        if self._trusted_proxies and _ip_in_networks(_parse_ip(peer), self._trusted_proxies):
            fwd = _extract_forwarded_ip(request, self._trusted_proxies)
            if fwd:
                return fwd
        return peer

    def is_proxied(self, request: web.Request) -> bool:
        if any(h in request.headers for h in _PROXY_HEADERS):
            return True
        return bool(self._trusted_proxies) and _ip_in_networks(_parse_ip(request.remote), self._trusted_proxies)

    def is_direct_loopback(self, request: web.Request) -> bool:
        return _is_loopback(request.remote) and not self.is_proxied(request)

    def bearer(self, request: web.Request) -> str | None:
        h = request.headers.get("Authorization", "")
        if h.lower().startswith("bearer "):
            return h[7:].strip()
        return None

    def require_auth(self, request: web.Request, control: bool = True, live: bool = True) -> str:
        """Valid token AND a live WebSocket connection with that token that the host approved.
        ``control=True`` additionally requires that connection to have control (not view-only):
        snapshots, files and recordings are as sensitive as the mouse and keyboard.
        The master token gets no exemption: knowing it is not the same as the host having
        clicked Allow. Only ``live=False`` (panic, resume) skips the connection check.
        Returns the token."""
        tok = self.bearer(request)
        if not self.auth.check(tok, self.remote(request)):
            raise web.HTTPUnauthorized(text=json.dumps({"error": "unauthorized"}), content_type="application/json")
        if not self.auth.enabled or not live:
            return tok or ""
        entry = self._live.get(tok or "")
        if entry is None or not entry.sessions:
            raise web.HTTPForbidden(text=json.dumps({"error": "not approved by the host"}),
                                    content_type="application/json")
        if control and entry.role != "controller":
            raise web.HTTPForbidden(text=json.dumps({"error": "view-only session"}), content_type="application/json")
        return tok or ""

    async def close_token_sessions(self, token: str, code: int = 4005, reason: str = "logged out") -> int:
        """Disconnect every live session that authenticated with ``token``."""
        entry = self._live.pop(token, None)
        if entry is None:
            return 0
        sessions = list(entry.sessions)
        for s in sessions:
            await s.close(code=code, reason=reason)
        return len(sessions)

    def _revoke_all(self) -> None:
        """Panic: every pairing-issued token stops working; reconnecting needs a new code."""
        self.auth.revoke_sessions()
        self._live.clear()

    def _fresh_code_after_resume(self) -> None:
        """After an emergency stop, sharing restarts with a new pairing code (shown on the host)."""
        if self.auth.pairing_enabled:
            self.auth.new_pairing_code()

    def origin_ok(self, request: web.Request) -> bool:
        """Block cross-site WebSocket hijacking: a browser page from another origin
        must not be able to drive this host. Non-browser clients send no Origin."""
        origin = request.headers.get("Origin")
        if not origin:
            return True
        if origin in self.cfg.server.allowed_origins:
            return True
        o = urlparse(origin)
        return bool(o.netloc) and o.netloc.lower() == request.host.lower()

    # ---- pages ----------------------------------------------------------
    async def index(self, request: web.Request):
        f = WEB_DIR / "index.html"
        if not f.exists():
            raise web.HTTPNotFound(text="web client not installed")
        return web.FileResponse(f)

    async def health(self, request: web.Request):
        return web.json_response({"ok": True, "auth": self.auth.enabled, "pairing": self.auth.pairing_enabled,
                                  "panicked": self.host.safety.panicked})

    async def pair(self, request: web.Request):
        try:
            body = await request.json()
            code = str(body.get("code", ""))
        except (ValueError, AttributeError):
            raise web.HTTPBadRequest(text="expected JSON {code}") from None
        if not re.fullmatch(r"\d{6}", code.strip()):
            raise web.HTTPBadRequest(text="code must be 6 digits")
        if self.host.safety.panicked:  # don't use up the code on a connection that would be refused
            raise web.HTTPServiceUnavailable(text=json.dumps({"error": "sharing stopped; resume on the host"}),
                                             content_type="application/json")
        tok = self.auth.pair(code, self.remote(request))
        if not tok:
            await asyncio.sleep(0.5)  # slow down guessing
            raise web.HTTPForbidden(text=json.dumps({"error": "invalid or expired pairing code"}),
                                    content_type="application/json")
        log.info("pairing succeeded from %s", self.remote(request))
        return web.json_response({"token": tok})

    # ---- WebSocket ------------------------------------------------------
    async def websocket(self, request: web.Request):
        remote = self.remote(request)
        proxied = self.is_proxied(request)
        if not self.origin_ok(request):
            log.warning("rejected WebSocket from foreign origin %s (%s)", request.headers.get("Origin"), remote)
            raise web.HTTPForbidden(text="origin not allowed")
        if self.host.safety.panicked:
            raise web.HTTPServiceUnavailable(text="panic stop active; resume on the host")
        if len(self.host.sessions) + self._pending >= self.cfg.server.max_clients:
            raise web.HTTPServiceUnavailable(text="too many clients")
        # Take the slot *before* the handshake so clients that never send the auth message
        # (they have AUTH_TIMEOUT_S) or wait for approval can't exceed max_clients.
        self._pending += 1
        try:
            ws = web.WebSocketResponse(compress=False, heartbeat=15.0, max_msg_size=6 * 1024 * 1024)
            await ws.prepare(request)
            auth = await self._authenticate_ws(ws, remote)
            if auth is None:
                return ws
            role, token = auth
            # Hold the connection until the person at the host clicks Allow / Deny.
            if self.host.needs_approval(remote, proxied=proxied):
                await ws.send_json({"type": "approval", "state": "pending",
                                    "timeout_s": self.cfg.control.approval_timeout_s})
            decision = await self.host.approve(remote, role, proxied=proxied)
            if ws.closed:
                return ws
            if not self.auth.is_valid(token):  # logged out (or panic) while waiting for approval
                await ws.close(code=4005, message=b"token revoked")
                return ws
            if decision == "deny" or self.host.safety.panicked:
                await ws.close(code=4004, message=b"denied by host")
                return ws
            if decision == "view":
                role = "viewer"
            session = Session(self.host, ws, remote, controller=(role == "controller"))
            live = self._live.setdefault(token, _Live(role))
            if not live.sessions or role == "controller":
                live.role = role
            live.sessions.add(session)
        finally:
            self._pending -= 1
        hk = self.cfg.control.panic_hotkey
        log.warning(">>> %s CONNECTED as %s (session %s)%s", remote, role, session.id,
                    f" -- press {hk.upper()} to disconnect everyone" if hk else "")
        try:
            await session.run()
        finally:
            log.warning("<<< %s disconnected (session %s)", remote, session.id)
            cur = self._live.get(token)
            if cur is not None:
                cur.sessions.discard(session)
                if not cur.sessions:
                    self._live.pop(token, None)
        return ws

    async def _authenticate_ws(self, ws: web.WebSocketResponse, remote: str) -> tuple | None:
        try:
            msg = await ws.receive(timeout=AUTH_TIMEOUT_S)
        except asyncio.TimeoutError:
            await ws.close(code=4000, message=b"auth timeout")
            return None
        if msg.type != WSMsgType.TEXT:
            await ws.close(code=4000, message=b"expected auth message")
            return None
        try:
            _, p = validate(json.loads(msg.data), allowed=("auth",))
        except (ValueError, CommandError):
            await ws.close(code=4000, message=b"expected auth message")
            return None
        if not self.auth.check(p["token"], remote):
            log.warning("authentication failed from %s", remote)
            await asyncio.sleep(0.3)
            await ws.close(code=4003, message=b"authentication failed")
            return None
        return p["role"], p["token"]

    # ---- REST -----------------------------------------------------------
    async def api_logout(self, request: web.Request):
        """Secure logout: a pairing token stops working immediately and every WebSocket
        session opened with it is disconnected. The master token can't be revoked at
        runtime, so its sessions (possibly other devices) are left alone."""
        tok = self.bearer(request)
        revoked = self.auth.revoke(tok)
        closed = await self.close_token_sessions(tok) if revoked and tok else 0
        if closed:
            log.warning("logout from %s: closed %d session(s)", self.remote(request), closed)
        return web.json_response({"logged_out": True, "revoked": revoked, "closed": closed})

    async def api_recording_file(self, request: web.Request):
        self.require_auth(request)
        rid, name = request.match_info["id"], request.match_info["file"]
        files = {"video": ("video.mjpeg", "video/x-motion-jpeg"), "index": ("index.jsonl", "application/x-ndjson"),
                 "export.mp4": ("export.mp4", "video/mp4"), "export.webm": ("export.webm", "video/webm")}
        if name not in files:
            raise web.HTTPNotFound()
        try:
            d = self.host.recordings.dir_for(rid)
        except RecordingError:
            raise web.HTTPNotFound() from None
        fname, ctype = files[name]
        p = d / fname
        if not p.is_file():
            raise web.HTTPNotFound()
        headers = {"Content-Type": ctype, "Cache-Control": "private, no-store"}
        if request.query.get("download"):
            title = str(self.host.recordings.meta(rid).get("name") or rid)[:60]
            ext = {"video": ".mjpeg", "index": ".jsonl"}.get(name, "." + name.split(".")[-1])
            headers["Content-Disposition"] = content_disposition(title + ext)
        return web.FileResponse(p, headers=headers)   # supports Range requests (seeking)

    async def api_panic(self, request: web.Request):
        if not self.is_direct_loopback(request):
            self.require_auth(request, control=False, live=False)  # any valid token may stop everything
        self.host.panic(f"HTTP {self.remote(request)}")
        return web.json_response({"panicked": True})

    async def api_resume(self, request: web.Request):
        if not self.is_direct_loopback(request):
            raise web.HTTPForbidden(text="resume is only allowed from the host itself")
        self.require_auth(request, live=False)  # after a panic no session is live
        self.host.resume("HTTP /api/resume")
        return web.json_response(self.host.safety.status())

    async def api_metrics(self, request: web.Request):
        self.require_auth(request, control=False)
        return web.json_response({"host": self.host.host_metrics(),
                                  "sessions": {s.id: s.metrics() for s in self.host.sessions},
                                  "stream": self.host.stream_state()}, dumps=lambda o: json.dumps(o, default=str))

    async def api_snapshot(self, request: web.Request):
        self.require_auth(request)
        try:
            data = await self.host.execute("snapshot", {}, None)
        except CommandError as e:
            raise web.HTTPServiceUnavailable(text=str(e)) from None
        return web.FileResponse(data["path"], headers={"Content-Type": "image/png"})

    async def api_snapshot_file(self, request: web.Request):
        self.require_auth(request)
        name = request.match_info["name"]
        if not re.fullmatch(r"snapshot-[\w.-]+\.png", name):
            raise web.HTTPNotFound()
        p = self.host.snap_dir / name
        if not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Content-Type": "image/png"})

    async def api_download(self, request: web.Request):
        self.require_auth(request)
        if self.host.files is None:
            raise web.HTTPForbidden(text="file transfer disabled")
        try:
            p = self.host.files.stat_download(request.query.get("path", ""))
        except TransferError as e:
            raise web.HTTPNotFound(text=str(e)) from None
        return web.FileResponse(p, headers={"Content-Disposition": content_disposition(p.name)})


def ssl_context(cert: str | None, key: str | None) -> ssl.SSLContext | None:
    if not cert:
        return None
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cert, key)
    return ctx
