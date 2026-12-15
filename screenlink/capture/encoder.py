"""Image encoders (JPEG / WebP / PNG) tuned for latency."""
from __future__ import annotations

import io

from PIL import Image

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
