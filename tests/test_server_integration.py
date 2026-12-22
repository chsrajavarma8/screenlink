"""End-to-end tests: real aiohttp server + WebSocket client, synthetic screen,
recording (null) input backend and in-memory window manager."""
import asyncio
import base64
import hashlib
import json

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from screenlink.host import make_synthetic_host
from screenlink.transport.auth import Authenticator
from screenlink.transport.protocol import FLAG_KEY, unpack_frame
from screenlink.transport.server import Server

TOKEN = "test-token"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


class Harness:
    def __init__(self, cfg, pairing=False):
        self.host = make_synthetic_host(cfg)
        self.auth = Authenticator(True, TOKEN, pairing=pairing)
        self.server = Server(self.host, self.auth)

    async def __aenter__(self):
        self.client = TestClient(TestServer(self.server.app))
        await self.client.start_server()
        return self

    async def __aexit__(self, *exc):
        await self.client.close()

    async def ws(self, token=TOKEN, role="controller", headers=None):
        ws = await self.client.ws_connect("/ws", headers=headers or {})
        await ws.send_json({"type": "auth", "token": token, "role": role})
        return ws


async def next_json(ws, type_, timeout=5.0):
    # Receive in this task (ws.receive's own timeout), not inside asyncio.wait_for: on Python 3.10,
    # wait_for runs the loop in a separate task and aiohttp's client then reports the server's
    # close code as 1006.
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        left = deadline - asyncio.get_running_loop().time()
        if left <= 0:
            raise asyncio.TimeoutError(f"no {type_!r} message within {timeout} s")
        msg = await ws.receive(timeout=left)
        if msg.type == aiohttp.WSMsgType.TEXT:
            m = json.loads(msg.data)
            if m.get("type") == type_:
                return m
        elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING):
            raise ConnectionError(f"closed: {ws.close_code}")


async def request(ws, type_, rid, **fields):
    await ws.send_json({"type": type_, "id": rid, **fields})

    async def loop():
        while True:
            msg = await ws.receive()
            if msg.type == aiohttp.WSMsgType.TEXT:
                m = json.loads(msg.data)
                if m.get("type") == "result" and m.get("id") == rid:
                    return m
            elif msg.type == aiohttp.WSMsgType.BINARY:
                h, _ = unpack_frame(msg.data)
                await ws.send_json({"type": "ack", "seq": h.seq})
            else:
                raise ConnectionError("closed")
    return await asyncio.wait_for(loop(), 10)


async def next_frame(ws, ack=True, timeout=5.0):
    async def loop():
        while True:
            msg = await ws.receive()
            if msg.type == aiohttp.WSMsgType.BINARY:
                h, payload = unpack_frame(msg.data)
                if ack:
                    await ws.send_json({"type": "ack", "seq": h.seq, "age_ms": 5})
                return h, payload
            if msg.type not in (aiohttp.WSMsgType.TEXT,):
                raise ConnectionError("closed")
    return await asyncio.wait_for(loop(), timeout)


def test_health_and_security_headers(cfg):
    async def t():
        async with Harness(cfg) as h:
            r = await h.client.get("/api/health")
            assert (await r.json())["auth"] is True
            assert r.headers["X-Frame-Options"] == "DENY"
            r = await h.client.get("/")
            assert r.status == 200 and "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
            r = await h.client.get("/api/metrics")
            assert r.status == 401
            r = await h.client.get("/api/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
            assert r.status == 403  # even the master token needs a live, approved connection
            ws = await h.ws()
            await next_json(ws, "hello")
            r = await h.client.get("/api/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
            assert r.status == 200 and "host" in await r.json()
            await ws.close()
    run(t())


def test_ws_rejects_bad_token_and_foreign_origin(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws(token="wrong")
            msg = await ws.receive()
            assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED) and ws.close_code == 4003
            with pytest.raises(aiohttp.WSServerHandshakeError):
                await h.client.ws_connect("/ws", headers={"Origin": "https://evil.example"})
    run(t())


def test_stream_frames_ack_flow_and_fps_switch(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            hello = await next_json(ws, "hello")
            assert hello["settings"]["fps"] == 30 and hello["role"] == "controller"
            hdr, payload = await next_frame(ws)
            assert hdr.flags & FLAG_KEY and payload[:2] == b"\xff\xd8"  # JPEG
            assert (hdr.full_w, hdr.full_h) == (960, 540)  # synthetic 1280x720 at 75%
            for _ in range(10):
                await next_frame(ws)
            r = await request(ws, "stream.settings", 1, fps=60, preset="ultra-low-latency")
            assert r["ok"] and r["data"]["fps"] == 60 and r["data"]["scale"] == 0.5
            assert h.host.capture.pacer.fps == pytest.approx(60)
            hdr, _ = await next_frame(ws)
            while hdr.full_w != 640:
                hdr, _ = await next_frame(ws)
            await ws.close()
    run(t())


def test_flow_control_limits_inflight_and_drops_stale(cfg):
    cfg.stream.fps = 60
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            # Never ACK: the server must stop after max_inflight frames instead of queueing.
            got = 0
            try:
                while True:
                    await next_frame(ws, ack=False, timeout=0.5)
                    got += 1
            except asyncio.TimeoutError:
                pass
            assert 1 <= got <= cfg.stream.max_inflight + 1
            session = next(iter(h.host.sessions))
            await asyncio.sleep(1.3)  # un-ACKed frames expire as lost, capture kept running
            assert session.lost_acks >= 1 or session.telemetry.frames_dropped > 0
            await ws.close()
    run(t())


def test_input_commands_reach_backend_in_order(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            await ws.send_json({"type": "input.mouse.move", "x": 0.5, "y": 0.5})
            await ws.send_json({"type": "input.mouse.button", "button": "left", "action": "down", "x": 0.5, "y": 0.5})
            await ws.send_json({"type": "input.mouse.button", "button": "left", "action": "up", "x": 0.5, "y": 0.5})
            await ws.send_json({"type": "input.key", "key": "Control", "action": "down"})
            r = await request(ws, "input.hotkey", 5, keys="ctrl+c")
            assert r["ok"]
            ev = h.host.input.events
            assert ("move", 640, 360) in ev
            i_down = ev.index(("button", "left", True))
            assert ev.index(("button", "left", False)) > i_down
            assert ("key", "c", True) in ev
            # bad command -> error result, not a crash
            r = await request(ws, "input.mouse.move", 6, x=3, y=0)
            assert not r["ok"] and "within" in r["error"]
            await ws.close()
            await asyncio.sleep(0.2)
            assert h.host.input.held["keys"] == []  # disconnect released the held Ctrl
    run(t())


def test_view_only_and_viewer_role_block_input(cfg):
    async def t():
        async with Harness(cfg) as h:
            viewer = await h.ws(role="viewer")
            assert (await next_json(viewer, "hello"))["role"] == "viewer"
            r = await request(viewer, "input.key", 1, key="a")
            assert not r["ok"] and "view-only" in r["error"]
            ctl = await h.ws()
            await next_json(ctl, "hello")
            r = await request(ctl, "safety.view_only", 2, enabled=True)
            assert r["ok"] and r["data"]["view_only"]
            r = await request(ctl, "window.action", 3, window="0x1", action="close")
            assert not r["ok"] and "view-only mode" in r["error"]
            r = await request(ctl, "window.list", 4)  # read-only stays allowed
            assert r["ok"] and len(r["data"]["windows"]) == 3
            await viewer.close()
            await ctl.close()
    run(t())


def test_panic_disconnects_releases_and_locks(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            await request(ws, "input.key", 1, key="shift", action="down")
            assert h.host.input.held["keys"] == ["shift"]
            r = await h.client.post("/api/panic")  # loopback: no token needed
            assert r.status == 200
            with pytest.raises(ConnectionError):
                await next_json(ws, "never", timeout=5)
            assert ws.close_code == 4001
            assert h.host.input.held["keys"] == []
            assert h.host.safety.panicked
            with pytest.raises(aiohttp.WSServerHandshakeError):
                await h.client.ws_connect("/ws")
            r = await h.client.post("/api/resume")
            assert r.status == 401  # loopback but token still required
            r = await h.client.post("/api/resume", headers={"Authorization": f"Bearer {TOKEN}"})
            assert r.status == 200 and not (await r.json())["panicked"]
            ws2 = await h.ws()
            await next_json(ws2, "hello")
            await ws2.close()
    run(t())


def test_pairing_flow(cfg):
    async def t():
        async with Harness(cfg, pairing=True) as h:
            r = await h.client.post("/api/pair", json={"code": "12345"})
            assert r.status == 400
            wrong = "000000" if h.auth.pairing_code != "000000" else "111111"
            r = await h.client.post("/api/pair", json={"code": wrong})
            assert r.status == 403
            r = await h.client.post("/api/pair", json={"code": h.auth.pairing_code})
            tok = (await r.json())["token"]
            ws = await h.ws(token=tok)
            await next_json(ws, "hello")
            await ws.close()
    run(t())


def test_emergency_stop_keeps_code_then_resume_issues_a_working_new_code(cfg):
    async def t():
        async with Harness(cfg, pairing=True) as h:
            resumed = []
            h.host.resume_hooks.insert(0, lambda: resumed.append(True))
            old = h.auth.pairing_code
            h.host.panic("test")
            await asyncio.sleep(0.1)
            r = await h.client.post("/api/pair", json={"code": old})
            assert r.status == 503                      # refused while stopped ...
            assert h.auth.pairing_code == old           # ... without using up the code
            h.host.resume("test")
            assert resumed == [True] and not h.host.safety.panicked
            new = h.auth.pairing_code
            assert new is not None
            r = await h.client.post("/api/pair", json={"code": new})
            assert r.status == 200
            ws = await h.ws(token=(await r.json())["token"])
            await next_json(ws, "hello")
            await ws.close()
            h.host.resume("again")                      # resuming when not stopped does nothing
            assert resumed == [True]
    run(t())


def test_window_layout_macro_clipboard_snapshot(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            r = await request(ws, "window.action", 1, window="0x1", action="snap", layout="left")
            assert r["ok"] and r["data"]["rect"] == [0, 0, 960, 1040]
            r = await request(ws, "window.action", 2, window="0xdead", action="focus")
            assert not r["ok"] and "not found" in r["error"]
            r = await request(ws, "layout.apply", 3, name="Coding Layout")
            assert r["ok"] and any(x["ok"] for x in r["data"]["report"])
            r = await request(ws, "layout.save", 4, name="Mine", capture=True)
            assert r["ok"] and r["data"]["rules"] == 3
            steps = [{"type": "input.key", "key": "a"}, {"type": "wait", "ms": 10},
                     {"type": "input.text", "text": "hi"}]
            assert (await request(ws, "macro.save", 5, name="m1", steps=steps))["ok"]
            assert (await request(ws, "macro.run", 6, name="m1", speed=5))["ok"]
            await asyncio.sleep(0.3)
            assert ("text", "hi") in h.host.input.events
            assert (await request(ws, "macro.record.start", 7))["ok"]
            await request(ws, "input.key", 8, key="b")
            r = await request(ws, "macro.record.stop", 9)
            assert [s["type"] for s in r["data"]["steps"]] == ["input.key"]
            assert (await request(ws, "clipboard.set", 10, text="from controller"))["ok"]
            assert (await request(ws, "clipboard.get", 11))["data"]["text"] == "from controller"
            r = await request(ws, "snapshot", 12)
            assert r["ok"] and r["data"]["width"] == 1280
            resp = await h.client.get(r["data"]["url"], headers={"Authorization": f"Bearer {TOKEN}"})
            assert resp.status == 200 and (await resp.read())[:4] == b"\x89PNG"
            r = await request(ws, "workspace.switch", 13, index=2)
            assert r["ok"] and h.host.wm.workspace == 2
            await ws.close()
    run(t())


def test_file_upload_download_over_ws(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            data = b"hello world " * 50_000
            r = (await request(ws, "file.upload.begin", 1, name="big.txt", size=len(data)))["data"]
            n = r["chunk_bytes"]
            for seq, off in enumerate(range(0, len(data), n)):
                rr = await request(ws, "file.upload.chunk", 100 + seq, upload=r["id"], seq=seq,
                                   data=base64.b64encode(data[off:off + n]).decode())
                assert rr["ok"]
            assert rr["data"]["progress"] == 1.0
            done = await request(ws, "file.upload.end", 2, upload=r["id"], sha256=hashlib.sha256(data).hexdigest())
            assert done["ok"] and done["data"]["path"] == "big.txt"
            r = await request(ws, "file.download", 3, path="big.txt")
            assert r["ok"]
            parts = []
            while True:
                m = await next_json(ws, "file.chunk") if not parts or len(b"".join(parts)) < len(data) else None
                if m is None:
                    break
                parts.append(base64.b64decode(m["data"]))
            assert b"".join(parts) == data
            r = await request(ws, "file.download", 4, path="../secret")
            assert not r["ok"]
            await ws.close()
    run(t())


# ---------------------------------------------------------------- host approval (Allow / Deny popup)
class ApprovalHarness(Harness):
    def __init__(self, cfg, decision):
        cfg.control.approve_local = False   # treat the test client like a remote friend
        self.asked = []

        async def approver(remote, role):
            self.asked.append((remote, role))
            await asyncio.sleep(0.05)
            return decision
        Harness.__init__(self, cfg, pairing=True)
        self.host.approver = approver


def test_connection_denied_by_host(cfg):
    async def t():
        async with ApprovalHarness(cfg, "deny") as h:
            ws = await h.ws()
            m = await next_json(ws, "approval")
            assert m["state"] == "pending"
            with pytest.raises(ConnectionError):
                await next_json(ws, "hello")
            assert ws.close_code == 4004
            assert h.asked == [("127.0.0.1", "controller")]
            assert not h.host.sessions
    run(t())


def test_connection_allowed_view_only_downgrades_role(cfg):
    async def t():
        async with ApprovalHarness(cfg, "view") as h:
            ws = await h.ws()
            hello = await next_json(ws, "hello")
            assert hello["role"] == "viewer"
            r = await request(ws, "input.key", 1, key="a")
            assert not r["ok"]
            await ws.close()
    run(t())


def test_pairing_token_needs_approval_for_rest(cfg):
    async def t():
        async with ApprovalHarness(cfg, "allow") as h:
            r = await h.client.post("/api/pair", json={"code": h.auth.pairing_code})
            tok = (await r.json())["token"]
            hdr = {"Authorization": f"Bearer {tok}"}
            r = await h.client.get("/api/snapshot", headers=hdr)
            assert r.status == 403            # valid token, but host hasn't approved it yet
            ws = await h.ws(token=tok)
            await next_json(ws, "hello")      # approved
            r = await h.client.get("/api/snapshot", headers=hdr)
            assert r.status == 200
            await ws.close()
    run(t())


def test_require_approval_off_and_local_autoapprove(cfg):
    async def t():
        cfg.control.require_approval = True
        async with Harness(cfg) as h:     # approve_local=True: same-machine browser skips the popup
            ws = await h.ws()
            await next_json(ws, "hello")
            await ws.close()
        assert (await h.host.approve("192.168.1.50", "controller")) == "deny"  # no UI available -> deny
        h.host.cfg.control.require_approval = False
        assert (await h.host.approve("192.168.1.50", "controller")) == "allow"
    run(t())


def test_disconnect_after_host_stop_still_releases_keys(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            await request(ws, "input.key", 1, key="shift", action="down")
            await asyncio.sleep(0.2)
            await h.host.stop()                 # executors are gone now
            await ws.close()
            await asyncio.sleep(0.3)
            assert ("key", "shift", False) in h.host.input.events
    run(t())


def test_proxied_loopback_cannot_bypass_approval_or_panic_auth(cfg):
    async def t():
        cfg.control.approve_local = True
        cfg.control.require_approval = True
        asked = []

        async def approver(remote, role):
            asked.append((remote, role))
            return "deny"

        async with Harness(cfg) as h:
            h.host.approver = approver
            # Forwarding header from 127.0.0.1 must not get direct-loopback privileges.
            r = await h.client.post("/api/panic", headers={"X-Forwarded-For": "203.0.113.5"})
            assert r.status == 401
            assert not h.host.safety.panicked

            r = await h.client.post("/api/resume",
                                    headers={"Authorization": f"Bearer {TOKEN}",
                                             "X-Forwarded-For": "203.0.113.5"})
            assert r.status == 403

            ws = await h.client.ws_connect("/ws", headers={"X-Forwarded-For": "203.0.113.5"})
            await ws.send_json({"type": "auth", "token": TOKEN, "role": "controller"})
            m = await next_json(ws, "approval")
            assert m["state"] == "pending"
            with pytest.raises(ConnectionError):
                await next_json(ws, "hello")
            assert ws.close_code == 4004
            assert asked == [("127.0.0.1 (via proxy)", "controller")]
    run(t())


def test_trusted_proxies_extracts_real_ip_for_approval_and_rate_limit(cfg):
    async def t():
        cfg.control.approve_local = True
        cfg.control.require_approval = True
        cfg.server.trusted_proxies = ["127.0.0.1"]
        asked = []

        async def approver(remote, role):
            asked.append((remote, role))
            return "allow"

        async with Harness(cfg, pairing=True) as h:
            h.host.approver = approver
            # Rightmost untrusted IP in X-Forwarded-For is selected.
            ws = await h.client.ws_connect(
                "/ws", headers={"X-Forwarded-For": "198.51.100.1, 203.0.113.9, 127.0.0.1"})
            await ws.send_json({"type": "auth", "token": TOKEN, "role": "controller"})
            await next_json(ws, "hello")
            assert asked == [("203.0.113.9", "controller")]
            await ws.close()

            # Rate limiting is isolated per real client IP behind trusted proxy.
            for _ in range(5):
                r = await h.client.post("/api/pair", json={"code": "000000"},
                                        headers={"X-Forwarded-For": "203.0.113.10"})
                assert r.status == 403
            r_other = await h.client.post("/api/pair", json={"code": h.auth.pairing_code},
                                          headers={"Forwarded": 'for="[2001:db8::1]:4321"'})
            assert r_other.status == 200
            assert "token" in (await r_other.json())
    run(t())
