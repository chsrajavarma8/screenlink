"""Recording engine, recordings library, recording API, and the view-only / REST authorization rules."""
import asyncio
import json

import pytest

from screenlink.capture.recorder import RecordingError, RecordingStore, export_capabilities
from test_server_integration import TOKEN, ApprovalHarness, Harness, next_json, request, run

AUTH = {"Authorization": f"Bearer {TOKEN}"}


# ---------------------------------------------------------------- library (unit)
def _fake_recording(root, rec_id, created, status="complete", frames=3, size=1000):
    d = root / rec_id
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"name": rec_id, "created": created, "status": status,
                                             "duration": frames * 0.1, "frames": frames}))
    (d / "video.mjpeg").write_bytes(b"x" * size)
    (d / "index.jsonl").write_text("".join(json.dumps({"o": i * 10, "n": 10, "t": i * 0.1}) + "\n"
                                           for i in range(frames)))
    return d


def test_store_rejects_bad_ids_and_traversal(tmp_path):
    store = RecordingStore(tmp_path)
    for bad in ("../etc", "..\\x", "20260101-000000-zzzzzz", "", "a/b", "20260101-000000-abcdef/../x"):
        with pytest.raises(RecordingError):
            store.dir_for(bad)
    with pytest.raises(RecordingError):
        store.dir_for("20260101-000000-abcdef")    # well-formed but missing


def test_store_list_search_sort_rename_delete(tmp_path):
    store = RecordingStore(tmp_path)
    _fake_recording(tmp_path, "20260101-100000-aaaaaa", "2026-01-01T10:00:00", size=100)
    _fake_recording(tmp_path, "20260102-100000-bbbbbb", "2026-01-02T10:00:00", size=5000)
    assert [m["id"] for m in store.list()] == ["20260102-100000-bbbbbb", "20260101-100000-aaaaaa"]
    assert store.list(sort="oldest")[0]["id"] == "20260101-100000-aaaaaa"
    assert store.list(sort="largest")[0]["id"] == "20260102-100000-bbbbbb"
    store.rename("20260101-100000-aaaaaa", "Demo for Ravi")
    assert [m["id"] for m in store.list(query="ravi")] == ["20260101-100000-aaaaaa"]
    store.delete("20260101-100000-aaaaaa")
    assert len(store.list()) == 1
    with pytest.raises(RecordingError):
        store.list(sort="random")


def test_store_recovers_crashed_recording_with_half_written_index(tmp_path):
    store = RecordingStore(tmp_path)
    d = _fake_recording(tmp_path, "20260101-100000-cccccc", "2026-01-01T10:00:00", status="recording", frames=4)
    with (d / "index.jsonl").open("a") as f:
        f.write('{"o": 40, "n"')                    # power loss mid-line
    assert store.recover() == ["20260101-100000-cccccc"]
    meta = store.meta("20260101-100000-cccccc")
    assert meta["status"] == "recovered" and meta["frames"] == 4 and meta["duration"] == pytest.approx(0.3)


def test_store_cleanup_by_age_and_total_size(tmp_path):
    store = RecordingStore(tmp_path)
    _fake_recording(tmp_path, "20200101-100000-aaaaaa", "2020-01-01T10:00:00", size=100)      # too old
    _fake_recording(tmp_path, "20991231-100000-bbbbbb", "2099-12-31T10:00:00", size=4000)
    _fake_recording(tmp_path, "20991231-110000-cccccc", "2099-12-31T11:00:00", size=4000)
    removed = store.cleanup(retention_days=30, max_total_bytes=6000)
    assert removed == ["20200101-100000-aaaaaa", "20991231-100000-bbbbbb"]
    assert [m["id"] for m in store.list()] == ["20991231-110000-cccccc"]


# ---------------------------------------------------------------- recording over the API
def test_record_start_pause_resume_stop_list_play_delete(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            r = await request(ws, "record.start", 1, quality="low", name="Bug repro")
            assert r["ok"] and r["data"]["recording"] and r["data"]["quality"] == "low"
            rid = r["data"]["id"]
            st = await next_json(ws, "recording")
            assert st["recording"] is True
            await asyncio.sleep(0.6)
            r = await request(ws, "record.pause", 2)
            assert r["data"]["paused"] is True
            paused_at = r["data"]["elapsed"]
            await asyncio.sleep(0.4)
            r = await request(ws, "record.status", 3)
            assert r["data"]["elapsed"] == pytest.approx(paused_at, abs=0.05)   # clock frozen while paused
            await request(ws, "record.resume", 4)
            await asyncio.sleep(0.4)
            r = await request(ws, "record.start", 5)
            assert not r["ok"] and "already" in r["error"]
            r = await request(ws, "record.stop", 6)
            meta = r["data"]["saved"]
            assert meta["status"] == "complete" and meta["frames"] >= 3 and meta["name"] == "Bug repro"
            assert 0.8 < meta["duration"] < 2.0 and meta["width"] > 0

            r = await request(ws, "record.list", 7, query="bug")
            assert [m["id"] for m in r["data"]["recordings"]] == [rid]
            # stream it back: index + byte-range read of the first frame
            idx_r = await h.client.get(f"/api/recordings/{rid}/index", headers=AUTH)
            index = [json.loads(line) for line in (await idx_r.text()).splitlines()]
            assert len(index) == meta["frames"] and index[0]["t"] < 0.5
            first = index[0]
            vr = await h.client.get(f"/api/recordings/{rid}/video",
                                    headers={**AUTH, "Range": f"bytes={first['o']}-{first['o'] + first['n'] - 1}"})
            assert vr.status == 206
            body = await vr.read()
            assert body[:2] == b"\xff\xd8" and len(body) == first["n"]          # a whole JPEG
            dl = await h.client.get(f"/api/recordings/{rid}/video?download=1", headers=AUTH)
            assert 'filename="Bug_repro.mjpeg"' in dl.headers["Content-Disposition"]
            # bad ids / files / no token
            assert (await h.client.get("/api/recordings/../video", headers=AUTH)).status == 404
            assert (await h.client.get(f"/api/recordings/{rid}/meta.json", headers=AUTH)).status == 404
            assert (await h.client.get(f"/api/recordings/{rid}/video")).status == 401

            r = await request(ws, "record.storage", 8)
            assert r["data"]["count"] == 1 and r["data"]["recordings_bytes"] > 0
            r = await request(ws, "record.delete", 9, recording=rid)
            assert r["ok"]
            r = await request(ws, "record.list", 10)
            assert r["data"]["recordings"] == []
            await ws.close()
    run(t())


def test_record_cancel_deletes_and_time_limit_stops(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            r = await request(ws, "record.start", 1)
            rid = r["data"]["id"]
            await asyncio.sleep(0.3)
            r = await request(ws, "record.cancel", 2)
            assert r["ok"] and r["data"]["cancelled"]
            assert not (h.host.recordings.root / rid).exists()
            r = await request(ws, "record.start", 3, seconds=1)
            assert r["ok"], r
            await asyncio.sleep(1.5)
            r = await request(ws, "record.status", 4)
            assert r["data"]["recording"] is False
            items = (await request(ws, "record.list", 5))["data"]["recordings"]
            assert items[0]["status"].startswith("complete") and items[0]["duration"] <= 1.2
            await ws.close()
    run(t())


def test_record_refuses_when_disk_too_full_and_when_disabled(cfg):
    async def t():
        cfg.recording.min_free_mb = 10 ** 9          # a petabyte free required
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            r = await request(ws, "record.start", 1)
            assert not r["ok"] and "disk space" in r["error"]
            h.host.cfg.recording.enabled = False
            r = await request(ws, "record.start", 2)
            assert not r["ok"] and "disabled" in r["error"]
            await ws.close()
    run(t())


def test_panic_stops_recording(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            await request(ws, "record.start", 1)
            await asyncio.sleep(0.3)
            h.host.panic("test")
            for _ in range(50):  # the stop runs on the event loop; give it up to 5 s on a slow machine
                if not h.host.recorder.active:
                    break
                await asyncio.sleep(0.1)
            assert not h.host.recorder.active
            assert h.host.recordings.list()[0]["status"] == "complete"
    run(t())


@pytest.mark.skipif(not any(export_capabilities().values()), reason="needs ffmpeg or OpenCV")
def test_export_to_video_file(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws()
            await next_json(ws, "hello")
            rid = (await request(ws, "record.start", 1, quality="low"))["data"]["id"]
            await asyncio.sleep(0.6)
            await request(ws, "record.stop", 2)
            r = await request(ws, "record.export", 3, recording=rid)
            assert r["ok"] and r["data"]["exporting"]
            while True:
                m = await next_json(ws, "record.export", timeout=30)
                if m["done"]:
                    break
            assert "error" not in m, m.get("error")
            v = await h.client.get(m["url"], headers=AUTH)
            assert v.status == 200 and len(await v.read()) > 1000
            await ws.close()
    run(t())


# ---------------------------------------------------------------- authorization
def test_viewer_can_only_watch(cfg):
    async def t():
        async with Harness(cfg) as h:
            ws = await h.ws(role="viewer")
            hello = await next_json(ws, "hello")
            assert hello["role"] == "viewer"
            for i, (cmd, fields) in enumerate([
                    ("record.start", {}), ("record.list", {}), ("file.list", {}), ("clipboard.get", {}),
                    ("file.upload.begin", {"name": "x.txt", "size": 1}), ("snapshot", {}),
                    ("macro.save", {"name": "m", "steps": []}), ("stream.settings", {"fps": 5}),
                    ("safety.view_only", {"enabled": False}), ("window.list", {})], start=1):
                r = await request(ws, cmd, i, **fields)
                assert not r["ok"] and "view-only" in r["error"], cmd
            r = await request(ws, "metrics", 50)
            assert r["ok"]
            await ws.close()
    run(t())


def test_rest_needs_live_controller_connection_for_pairing_tokens(cfg):
    async def t():
        async with ApprovalHarness(cfg, "view") as h:
            r = await h.client.post("/api/pair", json={"code": h.auth.pairing_code})
            tok = (await r.json())["token"]
            hdr = {"Authorization": f"Bearer {tok}"}
            ws = await h.ws(token=tok)
            assert (await next_json(ws, "hello"))["role"] == "viewer"
            assert (await h.client.get("/api/metrics", headers=hdr)).status == 200     # viewers may see stats
            assert (await h.client.get("/api/snapshot", headers=hdr)).status == 403    # but not screenshots
            assert (await h.client.get("/api/files/download?path=x", headers=hdr)).status == 403
            await ws.close()
            await asyncio.sleep(0.2)
            # connection gone: the token no longer unlocks anything over REST
            assert (await h.client.get("/api/metrics", headers=hdr)).status == 403
    run(t())


def test_logout_revokes_token(cfg):
    async def t():
        async with ApprovalHarness(cfg, "allow") as h:
            r = await h.client.post("/api/pair", json={"code": h.auth.pairing_code})
            tok = (await r.json())["token"]
            r = await h.client.post("/api/logout", headers={"Authorization": f"Bearer {tok}"})
            assert (await r.json())["revoked"] is True
            ws = await h.ws(token=tok)
            await ws.receive()
            assert ws.close_code == 4003
    run(t())


def test_panic_revokes_pairing_tokens(cfg):
    async def t():
        async with ApprovalHarness(cfg, "allow") as h:
            r = await h.client.post("/api/pair", json={"code": h.auth.pairing_code})
            tok = (await r.json())["token"]
            ws = await h.ws(token=tok)
            await next_json(ws, "hello")
            h.host.panic("test")
            await asyncio.sleep(0.3)
            assert not h.auth.check(tok)
            h.host.resume()
            ws2 = await h.ws(token=tok)
            await ws2.receive()
            assert ws2.close_code == 4003
    run(t())
