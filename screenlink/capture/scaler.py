"""BGRA capture -> RGB image conversion and fast scaling.

Speed matters here more than anywhere else (measured on a 1920x1200 laptop):

    Pillow BILINEAR resize to 75%   ~29 ms   <- too slow for 60 FPS
    Pillow BOX resize to 75%        ~19 ms   (area average, same idea as INTER_AREA; used for downscaling)
    Pillow reduce(2)  (exact 50%)    ~3 ms
    OpenCV INTER_LINEAR resize to 75% ~5 ms  (optional, used automatically if installed)

So: integer factors (50%, 33%, 25%) always use ``reduce``; other factors use
OpenCV when available, else Pillow. Partial (dirty-rect) updates only convert
and scale the changed region, which is what makes 60 FPS cheap on mostly
static desktops.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image

try:
    _BILINEAR, _BOX = Image.Resampling.BILINEAR, Image.Resampling.BOX
except AttributeError:  # pragma: no cover - Pillow < 9.1
    _BILINEAR, _BOX = Image.BILINEAR, Image.BOX  # type: ignore[attr-defined]


def _filter(src_w: int, out_w: int):
    """BOX (area average) when shrinking: ~35% faster than BILINEAR and keeps text crisp."""
    return _BOX if out_w <= src_w else _BILINEAR

cv2: Any
try:  # optional accelerator
    import cv2  # type: ignore
    cv2.setNumThreads(1)  # we already parallelise across clients; avoid oversubscription
except Exception:  # pragma: no cover - depends on environment
    cv2 = None

Rect = tuple[int, int, int, int]


def output_size(src_w: int, src_h: int, scale: float = 1.0,
                width: int | None = None, height: int | None = None) -> tuple[int, int]:
    """Target size. Explicit width/height win over scale; a single dimension keeps
    the aspect ratio. Clamped to [16, source]. Integer factors are kept exact
    (so 0.5 of 1919 px uses the fast reduce path)."""
    if width and height:
        w, h = width, height
    elif width:
        w, h = width, round(src_h * width / src_w)
    elif height:
        w, h = round(src_w * height / src_h), height
    else:
        k = integer_factor(scale)
        if k:
            w, h = src_w // k, src_h // k
        else:
            w, h = round(src_w * scale), round(src_h * scale)
            w -= w % 2
            h -= h % 2
    return max(16, min(int(w), src_w)), max(16, min(int(h), src_h))


def integer_factor(scale: float) -> int:
    """2/3/4 if ``scale`` is (almost) 1/2, 1/3, 1/4, else 0."""
    for k in (2, 3, 4):
        if abs(scale - 1.0 / k) < 0.01:
            return k
    return 0


def to_image(data: bytes, width: int, height: int) -> Image.Image:
    """BGRA bytes -> RGB PIL image."""
    return Image.frombuffer("RGB", (width, height), data, "raw", "BGRX", 0, 1)


def scale_image(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    if img.size == size:
        return img
    sw, sh = img.size
    tw, th = size
    for f in (2, 3, 4):
        if sw // f == tw and sh // f == th:
            if sw % f or sh % f:
                img = img.crop((0, 0, tw * f, th * f))
            return img.reduce(f)
    return img.resize(size, _filter(sw, tw))


def _bgra(data: bytes, width: int, height: int) -> np.ndarray:
    return np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4)


def render_region(data: bytes, src_w: int, src_h: int, out_w: int, out_h: int,
                  rect: Rect | None = None) -> Image.Image:
    """Produce the RGB pixels of output rectangle ``rect`` (in *output* coordinates)
    of the source frame scaled to ``out_w`` x ``out_h``. ``rect=None`` -> full frame.
    Only the needed part of the source is converted/scaled."""
    x, y, w, h = rect if rect is not None else (0, 0, out_w, out_h)
    full = rect is None or (x == 0 and y == 0 and w == out_w and h == out_h)
    if out_w == src_w and out_h == src_h:
        if full:
            return to_image(data, src_w, src_h)
        crop = np.ascontiguousarray(_bgra(data, src_w, src_h)[y:y + h, x:x + w])
        return to_image(crop.tobytes(), w, h)

    k = 0
    for f in (2, 3, 4):
        if src_w // f == out_w and src_h // f == out_h:
            k = f
    if k:  # exact integer reduce: crop the matching source block and reduce it
        if full:
            img = to_image(data, src_w, src_h)
            if src_w % k or src_h % k:  # reduce() rounds up; keep exactly out_w x out_h
                img = img.crop((0, 0, out_w * k, out_h * k))
            return img.reduce(k)
        crop = np.ascontiguousarray(_bgra(data, src_w, src_h)[y * k:(y + h) * k, x * k:(x + w) * k])
        return to_image(crop.tobytes(), w * k, h * k).reduce(k)

    sx, sy = src_w / out_w, src_h / out_h
    if cv2 is not None:
        try:
            return _render_cv2(data, src_w, src_h, out_w, out_h, x, y, w, h, full, sx, sy)
        except Exception:  # any OpenCV edge case: fall back to the Pillow path below
            pass

    if full:
        return to_image(data, src_w, src_h).resize((out_w, out_h), _filter(src_w, out_w))
    # Pillow: convert just the source window, then resample with a fractional box.
    x0, y0 = max(0, math.floor(x * sx) - 2), max(0, math.floor(y * sy) - 2)
    x1, y1 = min(src_w, math.ceil((x + w) * sx) + 2), min(src_h, math.ceil((y + h) * sy) + 2)
    crop = np.ascontiguousarray(_bgra(data, src_w, src_h)[y0:y1, x0:x1])
    img = to_image(crop.tobytes(), x1 - x0, y1 - y0)
    box = (x * sx - x0, y * sy - y0, (x + w) * sx - x0, (y + h) * sy - y0)
    return img.resize((w, h), _filter(src_w, out_w), box=box)


def _render_cv2(data, src_w, src_h, out_w, out_h, x, y, w, h, full, sx, sy) -> Image.Image:
    """OpenCV path. Shrinking to >= 50 % uses INTER_LINEAR (~5 ms for 1920x1200 -> 75 %,
    visually the same as area averaging at these ratios); stronger shrinking uses INTER_AREA.
    Patches use warpAffine with the exact pixel mapping cv2.resize uses, so they line up
    with full frames to the pixel."""
    arr = _bgra(data, src_w, src_h)
    linear = sx <= 2.0 and sy <= 2.0
    if full:
        out = cv2.resize(arr, (out_w, out_h), interpolation=cv2.INTER_LINEAR if linear else cv2.INTER_AREA)
        out = cv2.cvtColor(out, cv2.COLOR_BGRA2RGB)
        return Image.frombuffer("RGB", (out_w, out_h), out.tobytes(), "raw", "RGB", 0, 1)
    if not linear:
        raise ValueError("use the Pillow path for strong-shrink patches")
    # output pixel (u, v) of the patch samples source ((x+u+0.5)*sx - 0.5, (y+v+0.5)*sy - 0.5)
    x0 = max(0, math.floor(x * sx) - 2)
    y0 = max(0, math.floor(y * sy) - 2)
    x1 = min(src_w, math.ceil((x + w) * sx) + 2)
    y1 = min(src_h, math.ceil((y + h) * sy) + 2)
    sub = arr[y0:y1, x0:x1]
    m = np.array([[sx, 0.0, (x + 0.5) * sx - 0.5 - x0],
                  [0.0, sy, (y + 0.5) * sy - 0.5 - y0]], dtype=np.float64)
    out = cv2.warpAffine(sub, m, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                         borderMode=cv2.BORDER_REPLICATE)
    out = cv2.cvtColor(out, cv2.COLOR_BGRA2RGB)
    return Image.frombuffer("RGB", (w, h), out.tobytes(), "raw", "RGB", 0, 1)


def render_region_bgr(data: bytes, src_w: int, src_h: int, out_w: int, out_h: int,
                      rect: Rect | None = None) -> np.ndarray | None:
    """OpenCV-only twin of :func:`render_region` that returns a contiguous BGR array
    (what ``cv2.imencode`` wants), skipping the RGB/PIL round trip. ``None`` when
    OpenCV is unavailable or the case is better served by the Pillow path."""
    if cv2 is None:
        return None
    x, y, w, h = rect if rect is not None else (0, 0, out_w, out_h)
    full = rect is None or (x == 0 and y == 0 and w == out_w and h == out_h)
    arr = _bgra(data, src_w, src_h)
    if out_w == src_w and out_h == src_h:
        sub = arr if full else arr[y:y + h, x:x + w]
        return cv2.cvtColor(sub, cv2.COLOR_BGRA2BGR)
    for k in (2, 3, 4):
        if src_w // k == out_w and src_h // k == out_h:
            sub = arr[: out_h * k, : out_w * k] if full else arr[y * k:(y + h) * k, x * k:(x + w) * k]
            return cv2.cvtColor(cv2.resize(sub, (w, h), interpolation=cv2.INTER_AREA), cv2.COLOR_BGRA2BGR)
    sx, sy = src_w / out_w, src_h / out_h
    linear = sx <= 2.0 and sy <= 2.0
    if full:
        out = cv2.resize(arr, (out_w, out_h), interpolation=cv2.INTER_LINEAR if linear else cv2.INTER_AREA)
        return cv2.cvtColor(out, cv2.COLOR_BGRA2BGR)
    if not linear:
        return None
    x0 = max(0, math.floor(x * sx) - 2)
    y0 = max(0, math.floor(y * sy) - 2)
    x1 = min(src_w, math.ceil((x + w) * sx) + 2)
    y1 = min(src_h, math.ceil((y + h) * sy) + 2)
    m = np.array([[sx, 0.0, (x + 0.5) * sx - 0.5 - x0],
                  [0.0, sy, (y + 0.5) * sy - 0.5 - y0]], dtype=np.float64)
    out = cv2.warpAffine(arr[y0:y1, x0:x1], m, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                         borderMode=cv2.BORDER_REPLICATE)
    return cv2.cvtColor(out, cv2.COLOR_BGRA2BGR)


def accelerator() -> str:
    return "opencv" if cv2 is not None else "pillow"
