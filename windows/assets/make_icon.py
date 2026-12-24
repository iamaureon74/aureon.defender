"""Draws the aureon.defender icon in Nocturne: an ivory shield holding a lotus, on near-black, lit from below like the pond.

Rendered at 4x and downsampled for clean edges; the small sizes thicken the line and drop the glow so they stay legible.
Writes every place the mark ships: the Windows .ico and app PNGs, the website favicons and the Android logo.
  python windows/assets/make_icon.py
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
VOID, IVORY, BLUSH, AMBER, RIM = (11, 10, 9), (227, 205, 180), (197, 158, 130), (217, 149, 69), (38, 32, 27)


def _cubic(p0, p1, p2, p3, steps=28):
    return [tuple((1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * b + 3 * (1 - t) * t ** 2 * c + t ** 3 * d
                  for a, b, c, d in zip(p0, p1, p2, p3)) for t in (i / steps for i in range(1, steps + 1))]


def shield(cx, cy, scale):
    """The mockup's shield (a 34-unit box): M17 3 l11 4 v9 c0 7-5 12-11 15 C11 28 6 23 6 16 V7z, centred on cx, cy."""
    pts = [(17, 3), (28, 7), (28, 16)]
    pts += _cubic((28, 16), (28, 23), (23, 28), (17, 31))
    pts += _cubic((17, 31), (11, 28), (6, 23), (6, 16))
    pts += [(6, 7)]
    return [(cx + (x - 17) * scale, cy + (y - 17) * scale) for x, y in pts]


def petal(cx, cy, scale, angle, length=6.2, width=2.5):
    """A lotus petal: a pointed lens from the base (cx, cy) outward at angle (degrees, 0 = straight up)."""
    a = math.radians(angle)
    ux, uy = math.sin(a), -math.cos(a)            # along the petal
    nx, ny = -uy, ux                              # across it
    tip = (cx + ux * length * scale, cy + uy * length * scale)
    pts = [(cx, cy)]
    for side in (1, -1):
        c1 = (cx + (ux * length * .25 + nx * width * side) * scale, cy + (uy * length * .25 + ny * width * side) * scale)
        c2 = (cx + (ux * length * .8 + nx * width * .7 * side) * scale, cy + (uy * length * .8 + ny * width * .7 * side) * scale)
        seg = _cubic((cx, cy), c1, c2, tip) if side == 1 else list(reversed(_cubic((cx, cy), c1, c2, tip)))[1:] + [(cx, cy)]
        pts += seg
    return pts


def draw(size, detail=True, rounded=True):
    S = size * 4
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    mask = Image.new("L", (S, S), 0)
    if rounded:
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, S - 1, S - 1), radius=S * 0.23, fill=255)
    else:
        mask.paste(255, (0, 0, S, S))
    base = Image.new("RGBA", (S, S), VOID + (255,))
    if detail:                                    # warm light rising off the water, under the mark
        glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.ellipse((S * 0.12, S * 0.58, S * 0.88, S * 1.12), fill=AMBER + (92,))
        gd.ellipse((S * 0.3, S * 0.66, S * 0.7, S * 0.98), fill=BLUSH + (90,))
        glow = glow.filter(ImageFilter.GaussianBlur(S * 0.09))
        base.alpha_composite(glow)
    img.paste(base, (0, 0), mask)
    if rounded and detail:                        # a hairline rim so the tile holds its edge on dark taskbars
        ImageDraw.Draw(img).rounded_rectangle((0, 0, S - 1, S - 1), radius=S * 0.23, outline=RIM + (255,), width=max(2, S // 128))
    scale = S * (0.0215 if detail else 0.025)
    cx, cy = S / 2, S * 0.5
    stroke = S * (0.034 if size > 48 else 0.06 if size > 20 else 0.075)
    outer = shield(cx, cy, scale)
    ring = Image.new("L", (S, S), 0)
    rd = ImageDraw.Draw(ring)
    rd.polygon(outer, fill=255)
    k = 1 - stroke / (scale * 13.5)               # inset by roughly one stroke all round
    rd.polygon([(cx + (x - cx) * k, cy + (y - cy) * k + stroke * .12) for x, y in outer], fill=0)
    fill = Image.new("L", (S, S), 0)
    ImageDraw.Draw(fill).polygon(outer, fill=26)  # the shield's faint ivory wash, as in the app
    img.paste(Image.new("RGBA", (S, S), IVORY + (255,)), (0, 0), fill)
    img.paste(Image.new("RGBA", (S, S), IVORY + (255,)), (0, 0), ring)
    d = ImageDraw.Draw(img)
    by = cy + scale * 4.6                         # the lotus sits low in the shield, on the water line
    if detail:
        for ang, col, ln in ((-62, BLUSH, 5.0), (62, BLUSH, 5.0), (-30, IVORY, 6.0), (30, IVORY, 6.0), (0, IVORY, 7.0)):
            d.polygon(petal(cx, by, scale, ang, length=ln, width=2.0 if ang else 2.4), fill=col + (255,))
        d.line((cx - scale * 6.6, by + scale * .9, cx + scale * 6.6, by + scale * .9), fill=AMBER + (255,), width=max(3, int(S * 0.012)))
    else:                                         # small sizes: one bold petal reads better than five
        for ang, ln in ((-48, 6.4), (48, 6.4), (0, 9.0)):
            d.polygon(petal(cx, by + scale * 1.2, scale, ang, length=ln, width=3.6 if ang else 4.4), fill=IVORY + (255,))
    return img.resize((size, size), Image.LANCZOS)


def opaque(size):
    """Full-bleed square for maskable / launcher icons: the platform rounds it."""
    out = Image.new("RGBA", (size, size), VOID + (255,))
    out.alpha_composite(draw(size, rounded=False))
    return out.convert("RGB")


def main():
    sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
    frames = [draw(s, detail=s >= 40) for s in sizes]
    frames[-1].save(HERE / "aureon.ico", sizes=[(s, s) for s in sizes], append_images=frames[:-1])
    draw(256).save(HERE / "aureon.png")
    ui = HERE.parent / "aureon_defender" / "ui"
    draw(256).save(ui / "icon.png")
    for n in (180, 192, 512):
        draw(n).save(ui / f"icon-{n}.png")
    opaque(512).save(ui / "icon-maskable-512.png")
    docs = ROOT / "docs"
    if docs.is_dir():                             # the website: favicons, home-screen icons, manifest icons
        ico = [draw(s, detail=s >= 40) for s in (16, 32, 48)]
        ico[-1].save(docs / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)], append_images=ico[:-1])
        for n in (32, 48, 180, 192, 512):
            draw(n, detail=n >= 40).save(docs / "icons" / f"rounded-{n}.png")
        for n in (192, 512):
            opaque(n).save(docs / "icons" / f"icon-{n}.png")
    logo = ROOT / "android" / "defender" / "res" / "drawable" / "logo.png"
    if logo.parent.is_dir():
        opaque(512).save(logo)
    preview = Image.new("RGBA", (sum(sizes) + 12 * len(sizes), 270), (26, 22, 18, 255))
    x = 8
    for s, f in zip(sizes, frames):
        preview.paste(f, (x, 260 - s), f)
        x += s + 12
    preview.save(HERE / "icon-preview.png")


def from_photo(src):
    """python make_icon.py path\\to\\photo.jpg  -> builds every icon size from that picture."""
    import shutil
    import sys
    sys.path.insert(0, str(HERE.parent))
    from aureon_defender.icon import make_set
    ui = HERE.parent / "aureon_defender" / "ui"
    paths = make_set(src, ui)
    shutil.copy(paths["aureon.ico"], HERE / "aureon.ico")
    shutil.copy(paths["icon-512.png"], HERE / "aureon.png")
    (ui / "aureon.ico").unlink()
    print("icon set built from", src)


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        from_photo(sys.argv[1])
    else:
        main()
