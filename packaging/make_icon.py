"""Draw packaging/screenlink.ico (multi-size) with Pillow. Run: python packaging/make_icon.py"""
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent


def draw(size: int = 256) -> Image.Image:
    s = size / 256
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([8 * s, 8 * s, 248 * s, 248 * s], radius=56 * s, fill=(79, 140, 255, 255))
    # monitor
    d.rounded_rectangle([52 * s, 64 * s, 204 * s, 164 * s], radius=14 * s, fill=(11, 13, 18, 255))
    d.rounded_rectangle([64 * s, 76 * s, 192 * s, 152 * s], radius=6 * s, fill=(29, 33, 43, 255))
    d.rectangle([116 * s, 164 * s, 140 * s, 186 * s], fill=(11, 13, 18, 255))
    d.rounded_rectangle([88 * s, 184 * s, 168 * s, 198 * s], radius=7 * s, fill=(11, 13, 18, 255))
    # live dot
    d.ellipse([112 * s, 98 * s, 144 * s, 130 * s], fill=(47, 191, 113, 255))
    return im


if __name__ == "__main__":
    out = HERE / "screenlink.ico"
    draw().save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote", out)
