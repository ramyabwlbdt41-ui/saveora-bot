"""يولّد بانر أنيق لبوت «مِنبَر غزة» — هندسي، بلا صور أشخاص."""

from __future__ import annotations

from pathlib import Path

import arabic_reshaper
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont

W, H = 1600, 900
GOLD = (212, 175, 55)
GOLD_SOFT = (168, 138, 46)
INK = (4, 12, 9)
GREEN = (0, 122, 61)
WHITE = (240, 244, 240)
RED = (206, 17, 38)
BLACK = (10, 12, 11)


def ar(text: str) -> str:
    return get_display(arabic_reshaper.reshape(text))


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def star(d: ImageDraw.ImageDraw, cx: int, cy: int, r: int, color, width: int = 2) -> None:
    import math

    pts1 = [
        (cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a)))
        for a in range(0, 360, 90)
    ]
    pts2 = [
        (cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a)))
        for a in range(45, 405, 90)
    ]
    d.polygon(pts1, outline=color, width=width)
    d.polygon(pts2, outline=color, width=width)


def main() -> None:
    out = Path(__file__).resolve().parent / "assets" / "banner.png"
    img = Image.new("RGB", (W, H), INK)
    d = ImageDraw.Draw(img)

    # تدرّج أخضر داكن
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=(int(3 + 9 * t), int(16 + 30 * t), int(12 + 20 * t)))

    # شبكة نجوم إسلامية خفيفة
    step = 130
    for gy in range(0, H + step, step):
        for gx in range(0, W + step, step):
            off = (step // 2) if (gy // step) % 2 else 0
            star(d, gx + off, gy, 46, (22, 60, 45), 2)

    # إطار ذهبي مزدوج
    d.rectangle([28, 28, W - 28, H - 28], outline=GOLD, width=4)
    d.rectangle([46, 46, W - 46, H - 46], outline=GOLD_SOFT, width=1)
    for cx, cy in ((28, 28), (W - 28, 28), (28, H - 28), (W - 28, H - 28)):
        d.rectangle([cx - 14, cy - 14, cx + 14, cy + 14], outline=GOLD, width=3)

    # أفاريز زخرفية أعلى وأسفل العنوان
    for y in (250, 640):
        d.line([(300, y), (W - 300, y)], fill=GOLD_SOFT, width=2)
        d.polygon(
            [(W // 2, y - 16), (W // 2 + 16, y), (W // 2, y + 16), (W // 2 - 16, y)],
            outline=GOLD,
            width=2,
        )

    try:
        f_title = font(r"C:\Windows\Fonts\arialbd.ttf", 150)
        f_sub = font(r"C:\Windows\Fonts\arial.ttf", 44)
        f_small = font(r"C:\Windows\Fonts\arial.ttf", 30)
    except Exception:
        f_title = f_sub = f_small = ImageFont.load_default()

    title = ar("مِنبَر غزة")
    tw = d.textlength(title, font=f_title)
    d.text(((W - tw) / 2, 330), title, font=f_title, fill=GOLD)

    sub = ar("نشر منشورات غزة … على مدار الساعة")
    sw = d.textlength(sub, font=f_sub)
    d.text(((W - sw) / 2, 545), sub, font=f_sub, fill=WHITE)

    small = ar("أخبار · بيانات · منشورات")
    mw = d.textlength(small, font=f_small)
    d.text(((W - mw) / 2, 670), small, font=f_small, fill=(196, 210, 200))

    # أفق غزة: قباب ومآذن
    base = H - 120
    d.rectangle([0, base, W, H], fill=(2, 8, 6))
    skyline = [
        (180, 70), (300, 40), (420, 95), (540, 55), (660, 80),
        (800, 60), (940, 100), (1080, 50), (1220, 85), (1360, 45),
    ]
    for x, h in skyline:
        d.rectangle([x, base - h // 2, x + 70, base], fill=(5, 16, 12))
        d.ellipse([x + 8, base - h, x + 62, base - h // 3], fill=(5, 16, 12))
        d.line([(x + 35, base - h - 26), (x + 35, base - h + 2)], fill=(5, 16, 12), width=5)
    # مأذنة مميزة
    d.rectangle([1195, base - 190, 1215, base], fill=(5, 16, 12))
    d.ellipse([1188, base - 230, 1222, base - 186], fill=(5, 16, 12))

    # شريط الألوان الفلسطينية
    y = H - 18
    for color, h in ((GREEN, 4), (WHITE, 4), (RED, 4), (BLACK, 6)):
        d.rectangle([0, y, W, y + h], fill=color)
        y += h

    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "PNG", optimize=True)
    print("saved", out, out.stat().st_size)


if __name__ == "__main__":
    main()
