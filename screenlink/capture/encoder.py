"""Image encoders (JPEG / WebP / PNG) tuned for latency.

JPEG goes through OpenCV's libjpeg-turbo straight from the captured BGRA buffer when
OpenCV is installed (about 7 ms for a 1920x1200 frame vs 12 ms through Pillow, same
size and quality); everything else uses Pillow.
"""
from __future__ import annotations

import io

from PIL import Image

from .scaler import Rect, cv2, render_region, render_region_bgr

FORMAT_IDS: dict[str, int] = {"jpeg": 0, "webp": 1, "png": 2}
FORMAT_MIME: dict[str, str] = {"jpeg": "image/jpeg", "webp": "image/webp", "png": "image/png"}


def encode(img: Image.Image, fmt: str = "jpeg", quality: int = 75) -> bytes:
    buf = io.BytesIO()
    if fmt == "jpeg":
        # 4:4:4 above q85 keeps coloured text crisp; 4:2:0 is ~30% smaller/faster.
        img.save(buf, "JPEG", quality=int(quality), optimize=False, progressive=False,
                 subsampling=0 if quality >= 85 else 2)
    elif fmt == "webp":
        # method=0 is the fastest WebP effort level; still beats JPEG on size.
        img.save(buf, "WEBP", quality=int(quality), method=0)
    elif fmt == "png":
        img.save(buf, "PNG", compress_level=1)
    else:
        raise ValueError(f"unsupported format {fmt!r}")
    return buf.getvalue()


def _jpeg_cv2(bgr, quality: int) -> bytes | None:
    sampling = cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444 if quality >= 85 else cv2.IMWRITE_JPEG_SAMPLING_FACTOR_420
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, int(quality),
                                         cv2.IMWRITE_JPEG_SAMPLING_FACTOR, sampling])
    return buf.tobytes() if ok else None


def encode_region(data: bytes, src_w: int, src_h: int, out_w: int, out_h: int, rect: Rect | None,
                  fmt: str = "jpeg", quality: int = 75) -> bytes:
    """Scale/crop the BGRA frame region and encode it, on the fastest available path."""
    if fmt == "jpeg" and cv2 is not None:
        try:
            bgr = render_region_bgr(data, src_w, src_h, out_w, out_h, rect)
            if bgr is not None:
                out = _jpeg_cv2(bgr, quality)
                if out is not None:
                    return out
        except Exception:  # any OpenCV edge case: fall back to Pillow below
            pass
    return encode(render_region(data, src_w, src_h, out_w, out_h, rect), fmt, quality)
