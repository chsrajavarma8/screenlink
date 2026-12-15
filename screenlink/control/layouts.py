"""Pure window-geometry helpers: snap rectangles and tiling."""
from __future__ import annotations

import math
from typing import Mapping, Sequence

Rect = tuple[int, int, int, int]  # x, y, w, h

# name -> (x, y, w, h) as fractions of the work area
SNAP_FRACTIONS: dict[str, tuple[float, float, float, float]] = {
    "full": (0, 0, 1, 1),
    "left": (0, 0, 0.5, 1),
    "right": (0.5, 0, 0.5, 1),
    "top": (0, 0, 1, 0.5),
    "bottom": (0, 0.5, 1, 0.5),
    "top-left": (0, 0, 0.5, 0.5),
    "top-right": (0.5, 0, 0.5, 0.5),
    "bottom-left": (0, 0.5, 0.5, 0.5),
    "bottom-right": (0.5, 0.5, 0.5, 0.5),
    "left-third": (0, 0, 1 / 3, 1),
    "center-third": (1 / 3, 0, 1 / 3, 1),
    "right-third": (2 / 3, 0, 1 / 3, 1),
    "left-two-thirds": (0, 0, 2 / 3, 1),
    "right-two-thirds": (1 / 3, 0, 2 / 3, 1),
    "center": (0.15, 0.1, 0.7, 0.8),
}
SNAP_LAYOUTS = (*tuple(SNAP_FRACTIONS), "grid")


def snap_rect(work: Mapping[str, int], layout: str, cols: int = 2, rows: int = 2, cell: int = 0,
              gap: int = 0) -> Rect:
    """Rectangle for ``layout`` inside a monitor work area ``{left, top, width, height}``.

    ``grid`` uses ``cols`` x ``rows`` and ``cell`` (row-major index). Edges are
    computed from cumulative fractions so adjacent cells never overlap or leave
    1-pixel gaps through rounding.
    """
    L, T, W, H = work["left"], work["top"], work["width"], work["height"]
    if layout == "grid":
        cols, rows = max(1, int(cols)), max(1, int(rows))
        cell = int(cell) % (cols * rows)
        c, r = cell % cols, cell // cols
        fx0, fx1 = c / cols, (c + 1) / cols
        fy0, fy1 = r / rows, (r + 1) / rows
    elif layout in SNAP_FRACTIONS:
        fx, fy, fw, fh = SNAP_FRACTIONS[layout]
        fx0, fx1, fy0, fy1 = fx, fx + fw, fy, fy + fh
    else:
        raise ValueError(f"unknown layout {layout!r}; choose from {', '.join(SNAP_LAYOUTS)}")
    x0, x1 = L + round(W * fx0), L + round(W * fx1)
    y0, y1 = T + round(H * fy0), T + round(H * fy1)
    g = gap // 2
    return (x0 + g, y0 + g, max(1, x1 - x0 - 2 * g), max(1, y1 - y0 - 2 * g))


def tile_rects(work: Mapping[str, int], n: int, mode: str = "grid", gap: int = 0) -> list[Rect]:
    """Rectangles to tile ``n`` windows: ``grid`` (near-square), ``columns`` or ``rows``."""
    if n <= 0:
        return []
    if mode == "columns":
        cols, rows = n, 1
    elif mode == "rows":
        cols, rows = 1, n
    elif mode == "grid":
        cols = math.ceil(math.sqrt(n))
        rows = math.ceil(n / cols)
    else:
        raise ValueError("tile mode must be grid, columns or rows")
    return [snap_rect(work, "grid", cols, rows, i, gap) for i in range(n)]


def relocate_rect(rect: Rect, src: Mapping[str, int], dst: Mapping[str, int]) -> Rect:
    """Move a window rect from one monitor work area to another, keeping its
    relative position and (clamped) size."""
    x, y, w, h = rect
    rx = (x - src["left"]) / max(1, src["width"])
    ry = (y - src["top"]) / max(1, src["height"])
    w = min(w, dst["width"])
    h = min(h, dst["height"])
    nx = dst["left"] + round(rx * dst["width"])
    ny = dst["top"] + round(ry * dst["height"])
    nx = max(dst["left"], min(nx, dst["left"] + dst["width"] - w))
    ny = max(dst["top"], min(ny, dst["top"] + dst["height"] - h))
    return (nx, ny, w, h)


def area_containing(areas: Sequence[Mapping[str, int]], x: int, y: int) -> int | None:
    for i, a in enumerate(areas):
        if a["left"] <= x < a["left"] + a["width"] and a["top"] <= y < a["top"] + a["height"]:
            return i
    return None
