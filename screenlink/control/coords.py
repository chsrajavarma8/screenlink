"""Coordinate mapping between the streamed image and the host desktop.

Clients always send *normalized* coordinates (0.0-1.0) relative to the image
they are displaying. That makes input independent of the stream scale, the
browser zoom, the canvas CSS size and the client's own DPI. The host maps them
to absolute *physical* desktop pixels of the captured area (monitor or region).
With DPI awareness enabled (see platform_utils), capture pixels == input pixels
on Windows; on macOS mss returns logical points and pynput also uses points.
"""
from __future__ import annotations

from typing import Mapping


def clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v


def norm_to_abs(nx: float, ny: float, area: Mapping[str, int]) -> tuple[int, int]:
    """(0..1, 0..1) inside ``area`` -> absolute desktop pixel. 1.0 maps to the last pixel."""
    nx, ny = clamp01(float(nx)), clamp01(float(ny))
    x = area["left"] + min(area["width"] - 1, int(nx * area["width"]))
    y = area["top"] + min(area["height"] - 1, int(ny * area["height"]))
    return x, y


def abs_to_norm(x: int, y: int, area: Mapping[str, int]) -> tuple[float, float]:
    return ((x - area["left"] + 0.5) / area["width"], (y - area["top"] + 0.5) / area["height"])


def rel_to_abs_delta(dx: float, dy: float, area: Mapping[str, int], stream_w: int, stream_h: int) -> tuple[int, int]:
    """Relative motion measured in *stream image* pixels -> desktop pixels."""
    sx = area["width"] / max(1, stream_w)
    sy = area["height"] / max(1, stream_h)
    return round(dx * sx), round(dy * sy)


def inside(x: int, y: int, area: Mapping[str, int]) -> bool:
    return area["left"] <= x < area["left"] + area["width"] and area["top"] <= y < area["top"] + area["height"]
