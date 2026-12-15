"""Binary video-frame protocol over WebSocket.

Every binary WebSocket message from server -> client is one frame:

    offset size type     field
    0      4    char[4]  magic  b"SLF1"
    4      1    u8       version (1)
    5      1    u8       format  (0 jpeg, 1 webp, 2 png)
    6      2    u16      flags   (1 = KEY full frame, 2 = PATCH dirty rect)
    8      4    u32      seq
    12     8    f64      capture wall-clock time (unix seconds, host clock)
    20     4    f32      capture_ms
    24     4    f32      encode_ms
    28     2    u16      x      patch position inside the stream image
    30     2    u16      y
    32     2    u16      w      patch size
    34     2    u16      h
    36     2    u16      full_w stream image size
    38     2    u16      full_h
    40     ...  bytes    encoded image

All integers/floats are big-endian (network order). Everything else
(control, telemetry, acks) is JSON text messages: ``{"type": ..., ...}``.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

MAGIC = b"SLF1"
VERSION = 1
HEADER = struct.Struct("!4sBBHIdffHHHHHH")
HEADER_SIZE = HEADER.size  # 40

FLAG_KEY = 1
FLAG_PATCH = 2


@dataclass
class FrameHeader:
    fmt: int
    flags: int
    seq: int
    ts: float
    capture_ms: float
    encode_ms: float
    x: int
    y: int
    w: int
    h: int
    full_w: int
    full_h: int


def pack_frame(h: FrameHeader, payload: bytes) -> bytes:
    return HEADER.pack(MAGIC, VERSION, h.fmt, h.flags, h.seq & 0xFFFFFFFF, h.ts,
                       h.capture_ms, h.encode_ms, h.x, h.y, h.w, h.h, h.full_w, h.full_h) + payload


def unpack_frame(buf: bytes) -> tuple[FrameHeader, bytes]:
    if len(buf) < HEADER_SIZE:
        raise ValueError("frame too short")
    magic, ver, fmt, flags, seq, ts, cap, enc, x, y, w, h, fw, fh = HEADER.unpack_from(buf, 0)
    if magic != MAGIC:
        raise ValueError("bad magic")
    if ver != VERSION:
        raise ValueError(f"unsupported protocol version {ver}")
    return FrameHeader(fmt, flags, seq, ts, cap, enc, x, y, w, h, fw, fh), buf[HEADER_SIZE:]
