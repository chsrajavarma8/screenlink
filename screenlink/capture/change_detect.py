"""Change detection / dirty-rectangle computation.

The fast path compares the *raw* BGRA capture buffers as 32-bit words
(~1-2 ms for 1920x1200), before any colour conversion or scaling, and then maps
the changed rectangle into the scaled output image. Comparing the converted
RGB arrays instead costs ~10x more.
"""
from __future__ import annotations


import numpy as np

Rect = tuple[int, int, int, int]  # x, y, w, h


def _bbox(diff: np.ndarray) -> Rect | None:
    rows = np.flatnonzero(diff.any(axis=1))
    if rows.size == 0:
        return None
    y0, y1 = int(rows[0]), int(rows[-1]) + 1
    cols = np.flatnonzero(diff[y0:y1].any(axis=0))
    x0, x1 = int(cols[0]), int(cols[-1]) + 1
    return (x0, y0, x1 - x0, y1 - y0)


def dirty_rect_raw(prev: bytes | None, cur: bytes, width: int, height: int) -> Rect | None:
    """Changed bounding box between two BGRA buffers of the same size (source pixels).
    Full frame if ``prev`` is missing or a different size; None if identical."""
    if prev is None or len(prev) != len(cur) or len(cur) != width * height * 4:
        return (0, 0, width, height)
    if prev == cur:  # memcmp; cheapest possible "nothing changed"
        return None
    a = np.frombuffer(prev, dtype=np.uint32).reshape(height, width)
    b = np.frombuffer(cur, dtype=np.uint32).reshape(height, width)
    return _bbox(a != b)


def dirty_rect(prev: np.ndarray | None, cur: np.ndarray, align: int = 16) -> Rect | None:
    """Same for HxW[xC] arrays, aligned to ``align`` (generic helper)."""
    h, w = cur.shape[:2]
    if prev is None or prev.shape != cur.shape:
        return (0, 0, w, h)
    diff = prev != cur
    if diff.ndim == 3:
        diff = diff.any(axis=2)
    r = _bbox(diff)
    return None if r is None else align_rect(r, w, h, align)


def align_rect(r: Rect, w: int, h: int, align: int = 16) -> Rect:
    """Grow a rect outward to multiples of ``align`` (JPEG MCU size) inside w x h,
    so patch edges coincide with block boundaries and show no seams."""
    x0, y0, x1, y1 = r[0], r[1], r[0] + r[2], r[1] + r[3]
    if align > 1:
        x0 = (x0 // align) * align
        y0 = (y0 // align) * align
        x1 = min(w, -(-x1 // align) * align)
        y1 = min(h, -(-y1 // align) * align)
    return (x0, y0, x1 - x0, y1 - y0)


def scale_rect(r: Rect, src_w: int, src_h: int, dst_w: int, dst_h: int, align: int = 16, pad: int = 2) -> Rect:
    """Map a source-pixel rect into the scaled image, padded by ``pad`` output
    pixels (resampling filters bleed ~1 px) and aligned."""
    sx, sy = dst_w / src_w, dst_h / src_h
    x0 = max(0, int(r[0] * sx) - pad)
    y0 = max(0, int(r[1] * sy) - pad)
    x1 = min(dst_w, int(np.ceil((r[0] + r[2]) * sx)) + pad)
    y1 = min(dst_h, int(np.ceil((r[1] + r[3]) * sy)) + pad)
    return align_rect((x0, y0, x1 - x0, y1 - y0), dst_w, dst_h, align)


def should_send_full(rect: Rect, w: int, h: int, threshold: float = 0.55) -> bool:
    """Patches bigger than ``threshold`` of the frame aren't worth the bookkeeping."""
    return rect[2] * rect[3] >= threshold * w * h
