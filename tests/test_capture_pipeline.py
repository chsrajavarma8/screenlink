import asyncio
import io
import time

import numpy as np
import pytest
from PIL import Image

from screenlink.capture.change_detect import dirty_rect, dirty_rect_raw, scale_rect, should_send_full
from screenlink.capture.encoder import encode
from screenlink.capture.grabber import Frame, SyntheticGrabber, clamp_region
from screenlink.capture.pipeline import CaptureLoop, ClientEncoder, FrameSlot
from screenlink.capture.scaler import integer_factor, output_size, render_region, to_image
from screenlink.config import StreamConfig


def make_frame(arr: np.ndarray, seq=1) -> Frame:
    h, w = arr.shape[:2]
    return Frame(np.ascontiguousarray(arr).tobytes(), w, h, 0, 0, time.time(), time.perf_counter(), 1.0, seq)


def bgra(w=320, h=200, value=40):
    a = np.full((h, w, 4), value, np.uint8)
    a[..., 3] = 255
    return a


# ---------------------------------------------------------------- scaling
@pytest.mark.parametrize("args,expected", [
    ((1920, 1080, 1.0), (1920, 1080)),
    ((1920, 1080, 0.75), (1440, 810)),
    ((1920, 1080, 0.5), (960, 540)),
    ((1919, 1079, 0.5), (959, 539)),           # integer factor stays exact
    ((1920, 1080, 1.0, 1280, None), (1280, 720)),
    ((1920, 1080, 1.0, None, 540), (960, 540)),
    ((1920, 1080, 1.0, 4000, 3000), (1920, 1080)),  # never upscale
    ((100, 100, 0.01), (16, 16)),
])
def test_output_size(args, expected):
    assert output_size(*args) == expected


def test_integer_factor():
    assert integer_factor(0.5) == 2 and integer_factor(1 / 3) == 3 and integer_factor(0.75) == 0


@pytest.mark.parametrize("out", [(320, 200), (160, 100), (240, 150)])
def test_render_region_patch_matches_full_frame(out):
    rng = np.random.default_rng(1)
    a = rng.integers(0, 255, (200, 320, 4), dtype=np.uint8)
    data = a.tobytes()
    full = np.asarray(render_region(data, 320, 200, *out)).astype(int)
    rect = (32, 16, 48, 32)
    patch = np.asarray(render_region(data, 320, 200, *out, rect)).astype(int)
    assert patch.shape == (32, 48, 3)
    ref = full[16:48, 32:80]
    if out == (240, 150):  # fractional scale: same filter, tiny edge differences allowed
        assert np.abs(patch - ref).mean() < 12
    else:                  # 1:1 and integer reduce are bit-exact
        assert np.array_equal(patch, ref)


def test_to_image_channel_order():
    a = bgra(4, 4)
    a[0, 0] = (255, 0, 0, 255)  # B
    img = to_image(a.tobytes(), 4, 4)
    assert img.getpixel((0, 0)) == (0, 0, 255)


@pytest.mark.parametrize("fmt", ["jpeg", "webp", "png"])
def test_encode_roundtrip(fmt):
    img = to_image(bgra(64, 48, 120).tobytes(), 64, 48)
    data = encode(img, fmt, 80)
    back = Image.open(io.BytesIO(data))
    assert back.size == (64, 48)
    with pytest.raises(ValueError):
        encode(img, "gif", 80)


# ---------------------------------------------------------------- change detection
def test_dirty_rect_raw():
    a = bgra()
    b = a.copy()
    assert dirty_rect_raw(a.tobytes(), b.tobytes(), 320, 200) is None
    b[50:60, 100:130, :3] = 255
    assert dirty_rect_raw(a.tobytes(), b.tobytes(), 320, 200) == (100, 50, 30, 10)
    assert dirty_rect_raw(None, b.tobytes(), 320, 200) == (0, 0, 320, 200)


def test_dirty_rect_array_aligned():
    a = np.zeros((100, 100, 3), np.uint8)
    b = a.copy()
    assert dirty_rect(a, b) is None
    b[20, 30] = 1
    assert dirty_rect(a, b, align=16) == (16, 16, 16, 16)
    assert dirty_rect(None, b) == (0, 0, 100, 100)


def test_scale_rect_and_full_threshold():
    r = scale_rect((100, 50, 30, 10), 320, 200, 160, 100, align=16, pad=2)
    x, y, w, h = r
    assert x % 16 == 0 and y % 16 == 0
    assert x <= 50 and x + w >= 65 and y <= 25 and y + h >= 30
    assert should_send_full((0, 0, 300, 190), 320, 200)
    assert not should_send_full((0, 0, 32, 32), 320, 200)


# ---------------------------------------------------------------- encoder state machine
def test_client_encoder_key_patch_unchanged():
    s = StreamConfig(scale=1.0, format="jpeg", quality=70, change_detect=True, keyframe_interval_s=60)
    enc = ClientEncoder()
    a = bgra()
    e1 = enc.encode(make_frame(a, 1), s, 70, 1.0)
    assert e1.flags == 1 and (e1.full_w, e1.full_h) == (320, 200)
    assert enc.encode(make_frame(a.copy(), 2), s, 70, 1.0) is None  # unchanged -> skipped
    b = a.copy()
    b[100:110, 200:210, :3] = 255
    e3 = enc.encode(make_frame(b, 3), s, 70, 1.0)
    assert e3.flags == 2 and e3.partial
    assert e3.x <= 200 and e3.x + e3.w >= 210 and e3.y <= 100 and e3.y + e3.h >= 110
    patch = Image.open(io.BytesIO(e3.payload))
    assert patch.size == (e3.w, e3.h)
    # change of scale forces a key frame
    e4 = enc.encode(make_frame(b, 4), s, 70, 0.5)
    assert e4.flags == 1 and e4.full_w == 160


def test_client_encoder_big_change_sends_full_and_no_change_detect_always_full():
    s = StreamConfig(scale=1.0, change_detect=True, keyframe_interval_s=60)
    enc = ClientEncoder()
    a = bgra()
    enc.encode(make_frame(a), s, 70, 1.0)
    b = bgra(value=200)
    assert enc.encode(make_frame(b), s, 70, 1.0).flags == 1
    s.change_detect = False
    assert enc.encode(make_frame(b), s, 70, 1.0).flags == 1


def test_client_encoder_keyframe_interval():
    s = StreamConfig(scale=1.0, change_detect=True, keyframe_interval_s=0.0)
    enc = ClientEncoder()
    a = bgra()
    enc.encode(make_frame(a), s, 70, 1.0)
    # interval elapsed: even an identical frame is re-sent as key frame (refresh)
    assert enc.encode(make_frame(a), s, 70, 1.0).flags == 1


# ---------------------------------------------------------------- grabbers & slot
def test_clamp_region():
    mon = {"left": 1920, "top": 0, "width": 1920, "height": 1080}
    assert clamp_region(mon, None) == mon
    assert clamp_region(mon, [100, 50, 400, 300]) == {"left": 2020, "top": 50, "width": 400, "height": 300}
    assert clamp_region(mon, [1800, 1000, 400, 300]) == {"left": 3720, "top": 1000, "width": 120, "height": 80}


def test_synthetic_grabber_region():
    g = SyntheticGrabber(200, 100)
    f = g.grab(1, [10, 10, 50, 40])
    assert (f.width, f.height) == (50, 40) and len(f.data) == 50 * 40 * 4


def test_frame_slot_keeps_only_latest():
    async def run():
        slot = FrameSlot()
        ev = asyncio.Event()
        slot.register(asyncio.get_running_loop(), ev)
        for _ in range(5):
            slot.put(make_frame(bgra(8, 8), 0))
        v, f = await asyncio.wait_for(slot.wait_newer(0, ev), 1)
        assert v == 5 and f.seq == 5     # 4 stale frames were never queued
        waiter = asyncio.ensure_future(slot.wait_newer(5, ev))
        await asyncio.sleep(0.01)
        assert not waiter.done()
        slot.put(make_frame(bgra(8, 8)))
        v2, _ = await asyncio.wait_for(waiter, 1)
        assert v2 == 6
        slot.unregister(ev)
    asyncio.run(run())


def test_capture_loop_paces_and_switches_fps():
    s = StreamConfig(fps=60)
    loop = CaptureLoop(s, lambda: SyntheticGrabber(160, 90))
    loop.start()
    try:
        time.sleep(0.2)
        assert loop.frames_captured == 0   # idle without subscribers
        loop.subscribe()
        time.sleep(1.0)
        n60 = loop.frames_captured
        loop.set_fps(30)
        time.sleep(1.0)
        n30 = loop.frames_captured - n60
        assert 45 <= n60 <= 66, n60
        assert 22 <= n30 <= 34, n30
        assert loop.area == {"left": 0, "top": 0, "width": 160, "height": 90}
    finally:
        loop.stop()


@pytest.mark.parametrize("out", [(320, 200), (240, 150), (160, 100), (106, 66)])
@pytest.mark.parametrize("rect", [None, (32, 16, 64, 48)])
def test_fast_jpeg_path_matches_pillow_path(out, rect):
    """encode_region's OpenCV path must decode to (nearly) the same pixels as the Pillow path,
    for native size, fractional scale, integer reduce and dirty-rect patches."""
    import io

    import numpy as np
    from PIL import Image

    from screenlink.capture import encoder, scaler
    if scaler.cv2 is None:
        pytest.skip("OpenCV not installed")
    rng = np.random.default_rng(1)
    base = rng.integers(0, 256, (20, 32, 4), dtype=np.uint8).repeat(10, 0).repeat(10, 1)  # 320x200 blocks
    data = np.ascontiguousarray(base).tobytes()
    ow, oh = out
    if rect is not None and (rect[0] + rect[2] > ow or rect[1] + rect[3] > oh):
        rect = (0, 0, min(ow, 48), min(oh, 32))
    fast = encoder.encode_region(data, 320, 200, ow, oh, rect, "jpeg", 95)
    slow = encoder.encode(scaler.render_region(data, 320, 200, ow, oh, rect), "jpeg", 95)
    a = np.asarray(Image.open(io.BytesIO(fast)).convert("RGB"), dtype=np.int16)
    b = np.asarray(Image.open(io.BytesIO(slow)).convert("RGB"), dtype=np.int16)
    assert a.shape == b.shape
    assert np.abs(a - b).mean() < 6.0


def test_dxgi_failure_falls_back_to_gdi_and_retries(monkeypatch):
    """'Access is denied' from DXGI (UAC prompt, lock screen) must not stop the picture:
    frames come from mss meanwhile, and DXGI is tried again after a short pause."""
    import sys
    import types

    import numpy as np

    from screenlink.capture import grabber as gr

    MON = {"left": 0, "top": 0, "width": 8, "height": 4}

    class FakeMSS(gr.BaseGrabber):
        name = "mss"

        def __init__(self):
            self.grabs = 0

        def monitors(self):
            return [MON, MON]

        def grab(self, monitor, region=None):
            self.grabs += 1
            return gr.Frame(b"\0" * 8 * 4 * 4, 8, 4, 0, 0, 0.0, 0.0, 30.0)

    class Cam:
        def grab(self, region=None):
            return np.full((4, 8, 4), 7, dtype=np.uint8)

        def release(self):
            pass

    state = {"fail": True, "creates": 0}

    def create(**kw):
        state["creates"] += 1
        if state["fail"]:
            raise OSError("Access is denied.")
        return Cam()

    monkeypatch.setitem(sys.modules, "dxcam", types.SimpleNamespace(create=create))
    monkeypatch.setattr(gr, "MSSGrabber", FakeMSS)
    clock = {"t": 100.0}
    monkeypatch.setattr(gr.time, "monotonic", lambda: clock["t"])
    g = gr.DXCamGrabber()
    f = g.grab(1)
    assert f.data[0] == 0 and g._mss.grabs == 1 and g.fallbacks == 1      # GDI frame, not an exception
    g.grab(1)
    assert state["creates"] == 1 and g._mss.grabs == 2                    # still waiting before retrying
    state["fail"] = False
    clock["t"] += 2.5
    f = g.grab(1)
    assert f.data[0] == 7 and state["creates"] == 2                       # back on DXGI
