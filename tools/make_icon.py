"""生成应用图标 assets/quant.ico（多尺寸，透明圆角）。

    python tools/make_icon.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "quant.ico"

BG_TOP = (19, 28, 43)
BG_BOTTOM = (9, 13, 20)
BORDER = (38, 52, 74)
BLUE = (61, 125, 255)
TEAL = (46, 211, 183)


def rounded_mask(size: int, radius: int) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return m


def build(size: int = 256) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    # 竖渐变背景
    bg = Image.new("RGBA", (size, size))
    px = bg.load()
    for y in range(size):
        t = y / max(1, size - 1)
        c = tuple(int(BG_TOP[i] + (BG_BOTTOM[i] - BG_TOP[i]) * t) for i in range(3))
        for x in range(size):
            px[x, y] = (*c, 255)
    img.paste(bg, (0, 0), rounded_mask(size, int(size * 0.22)))

    d = ImageDraw.Draw(img)
    # 细边框
    d.rounded_rectangle((1, 1, size - 2, size - 2), radius=int(size * 0.22),
                        outline=BORDER, width=max(1, size // 128))

    # 「Q」的圆环 + 尾巴
    pad = int(size * 0.22)
    ring = (pad, pad, size - pad, size - pad)
    w = max(3, int(size * 0.085))
    d.arc(ring, start=0, end=360, fill=BLUE, width=w)
    d.arc(ring, start=20, end=125, fill=TEAL, width=w)
    tail_start = (int(size * 0.685), int(size * 0.685))
    tail_end = (int(size * 0.845), int(size * 0.845))
    d.line([tail_start, tail_end], fill=TEAL, width=w)
    r = w / 2
    d.ellipse((tail_end[0] - r, tail_end[1] - r, tail_end[0] + r, tail_end[1] + r), fill=TEAL)
    return img


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    base = build(256)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    base.save(OUT, format="ICO", sizes=sizes)
    base.save(OUT.with_suffix(".png"))
    print("icon ->", OUT, "sizes:", sizes)


if __name__ == "__main__":
    main()
