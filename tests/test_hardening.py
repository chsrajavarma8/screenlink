"""Regression tests for issues #7, #8, #9, #10 and #12."""
import asyncio
import base64
from email.message import Message
from urllib.parse import unquote

import aiohttp
import pytest

from screenlink.control.files import FileTransfers, TransferError
from screenlink.transport.auth import RateLimiter
from screenlink.transport.server import content_disposition
from test_server_integration import TOKEN, ApprovalHarness, Harness, next_json, run

MASTER = {"Authorization": f"Bearer {TOKEN}"}


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


async def _pair(h) -> str:
    r = await h.client.post("/api/pair", json={"code": h.auth.pairing_code})
    return (await r.json())["token"]


# ---------------------------------------------------------------- #7 logout closes live sessions
def test_logout_closes_open_websocket_sessions(cfg):
    async def t():
        async with ApprovalHarness(cfg, "allow") as h:
            tok = await _pair(h)
            ws = await h.ws(token=tok)
            await next_json(ws, "hello")
            assert len(h.host.sessions) == 1
            r = await h.client.post("/api/logout", headers={"Authorization": f"Bearer {tok}"})
            body = await r.json()
            assert body["revoked"] is True and body["closed"] == 1
            with pytest.raises(ConnectionError):
                await next_json(ws, "never")
            assert ws.close_code == 4005
            await asyncio.sleep(0.1)
            assert not h.host.sessions
            assert (await h.client.get("/api/metrics", headers={"Authorization": f"Bearer {tok}"})).status == 401
    run(t())


def test_logout_during_approval_does_not_connect(cfg):
    async def t():
        async with ApprovalHarness(cfg, "allow") as h:
            gate = asyncio.Event()

            async def slow_approver(remote, role):
                await gate.wait()
                return "allow"
            h.host.approver = slow_approver
            tok = await _pair(h)
            ws = await h.ws(token=tok)
            await next_json(ws, "approval")
            await h.client.post("/api/logout", headers={"Authorization": f"Bearer {tok}"})
            gate.set()
            with pytest.raises(ConnectionError):
                await next_json(ws, "hello")
            assert ws.close_code == 4005 and not h.host.sessions
    run(t())


def test_master_token_logout_leaves_other_sessions(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            r = await h.client.post("/api/logout", headers=MASTER)
            assert (await r.json()) == {"logged_out": True, "revoked": False, "closed": 0}
            assert len(h.host.sessions) == 1
            await ws.close()
    run(t())


# ---------------------------------------------------------------- #8 resource limits
def test_rate_limiter_memory_is_bounded(clock):
    r = RateLimiter(5, 10, clock, max_keys=100)
    for i in range(1000):
        assert not r.blocked(f"10.0.{i // 256}.{i % 256}")  # checking never creates entries
    assert len(r) == 0
    for i in range(1000):
        r.hit(f"10.0.{i // 256}.{i % 256}")
    assert len(r) <= 100
    clock.advance(11)
    r.prune()
    assert len(r) == 0
    for _ in range(50):
        r.hit("a")
    assert r.blocked("a") and len(r._ev["a"]) == 5  # per-key history is capped too


def test_concurrent_upload_caps(tmp_path):
    ft = FileTransfers(tmp_path, max_uploads=3, max_uploads_per_owner=2)
    a, b = object(), object()
    ft.begin_upload("1.txt", 1, owner=a)
    ft.begin_upload("2.txt", 1, owner=a)
    with pytest.raises(TransferError, match="this session"):
        ft.begin_upload("3.txt", 1, owner=a)
    ft.begin_upload("3.txt", 1, owner=b)
    with pytest.raises(TransferError, match="too many uploads"):
        ft.begin_upload("4.txt", 1, owner=b)
    assert len(ft.owned_by(a)) == 2
    for uid in ft.owned_by(a):
        ft.abort(uid)
    ft.begin_upload("4.txt", 1, owner=b)  # slots are freed again
    ft.abort_all()
    assert not list(tmp_path.glob("*.part"))


def test_preauth_websockets_count_against_max_clients(cfg):
    async def t():
        cfg.server.max_clients = 2
        async with Harness(cfg) as h:
            idle = [await h.client.ws_connect("/ws") for _ in range(2)]  # never send the auth message
            with pytest.raises(aiohttp.WSServerHandshakeError) as e:
                await h.client.ws_connect("/ws")
            assert e.value.status == 503
            for ws in idle:
                await ws.close()
            await asyncio.sleep(0.1)
            ws = await h.ws()
            await next_json(ws, "hello")  # slots were released
            await ws.close()
    run(t())


# ---------------------------------------------------------------- #9 Content-Disposition
@pytest.mark.parametrize("name", ['a"b.txt', "x\r\nSet-Cookie: y=1.txt", "a;b=c.txt", "résumé 2026.pdf",
                                  "..", "日本語.txt", "back\\slash.txt"])
def test_content_disposition_is_always_well_formed(name):
    h = content_disposition(name)
    assert "\r" not in h and "\n" not in h
    m = Message()
    m["Content-Disposition"] = h
    fallback = m.get_param("filename", header="Content-Disposition")
    assert fallback and all(c.isalnum() or c in "._-" for c in fallback)
    assert unquote(h.split("filename*=UTF-8''", 1)[1]) == name


def test_download_header_sanitized(cfg, tmp_path):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            root = h.host.files.root
            root.mkdir(parents=True, exist_ok=True)
            (root / "we;ird name.txt").write_text("hi")
            r = await h.client.get("/api/files/download?path=we;ird name.txt", headers=MASTER)
            assert r.status == 200
            cd = r.headers["Content-Disposition"]
            assert 'filename="we_ird_name.txt"' in cd and "filename*=UTF-8''we%3Bird%20name.txt" in cd
            await ws.close()
    run(t())


# ---------------------------------------------------------------- #10 master token on REST
def test_master_token_needs_live_approved_controller_for_rest(cfg):
    async def t():
        async with ApprovalHarness(cfg, "view") as h:
            for path in ("/api/snapshot", "/api/files/download?path=x", "/api/metrics"):
                assert (await h.client.get(path, headers=MASTER)).status == 403, path
            ws = await h.ws()  # master token, but the host only allowed viewing
            assert (await next_json(ws, "hello"))["role"] == "viewer"
            assert (await h.client.get("/api/metrics", headers=MASTER)).status == 200
            assert (await h.client.get("/api/snapshot", headers=MASTER)).status == 403
            assert (await h.client.get("/api/files/download?path=x", headers=MASTER)).status == 403
            assert (await h.client.get("/api/recordings/abc/video", headers=MASTER)).status == 403
            await ws.close()
    run(t())


# ---------------------------------------------------------------- #12 same-name uploads
def test_two_uploads_with_same_name_keep_both(tmp_path):
    ft = FileTransfers(tmp_path)
    a = ft.begin_upload("report.txt", 5)
    b = ft.begin_upload("report.txt", 5)
    assert a["path"] == "report.txt" and b["path"] == "report (1).txt"
    ft.chunk(a["id"], 0, _b64(b"AAAAA"))
    ft.end_upload(a["id"])
    ft.chunk(b["id"], 0, _b64(b"BBBBB"))
    ft.end_upload(b["id"])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["report (1).txt", "report.txt"]
    assert (tmp_path / "report.txt").read_text() == "AAAAA"
    assert (tmp_path / "report (1).txt").read_text() == "BBBBB"


def test_upload_does_not_replace_file_created_meanwhile(tmp_path):
    ft = FileTransfers(tmp_path)
    a = ft.begin_upload("notes.txt", 3)
    (tmp_path / "notes.txt").write_text("mine")  # someone else creates it mid-upload
    ft.chunk(a["id"], 0, _b64(b"new"))
    r = ft.end_upload(a["id"])
    assert r["path"] != "notes.txt"
    assert (tmp_path / "notes.txt").read_text() == "mine"


def test_overwrite_still_replaces_but_not_a_reserved_name(tmp_path):
    (tmp_path / "f.txt").write_text("old")
    ft = FileTransfers(tmp_path)
    a = ft.begin_upload("f.txt", 1, overwrite=True)
    assert a["path"] == "f.txt"
    b = ft.begin_upload("f.txt", 1, overwrite=True)  # f.txt is reserved by a
    assert b["path"] != "f.txt"
    ft.chunk(a["id"], 0, _b64(b"1"))
    ft.end_upload(a["id"])
    assert (tmp_path / "f.txt").read_text() == "1"
    ft.abort(b["id"])
