#!/usr/bin/env python3
"""Generate 640x640 circular Kraken Elite LCD visual concept drafts.

Creates 3 distinct '3 sealed liquids' concepts, each rendered in both
Cool/Idle and Hot/Load states so the fill-level + color-escalation behavior
can be compared side by side.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont

SIZE = 640
HALF = SIZE // 2
OUT_DIR = Path(__file__).resolve().parent

# Fonts
FONT_BOLD = "/usr/share/fonts/truetype/ubuntu/Ubuntu-Bold.ttf"
FONT_REG = "/usr/share/fonts/truetype/ubuntu/Ubuntu-Regular.ttf"


def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    path = FONT_BOLD if bold else FONT_REG
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        fallback = (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
            if bold
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        )
        return ImageFont.truetype(fallback, size)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * max(0.0, min(1.0, t))


def _lerp_rgb(c1: Tuple[int, int, int], c2: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(_lerp(c1[0], c2[0], t))),
        int(round(_lerp(c1[1], c2[1], t))),
        int(round(_lerp(c1[2], c2[2], t))),
    )


def liquid_style(kind: str, temp: float) -> Tuple[float, Tuple[int, int, int], Tuple[int, int, int]]:
    """Return (fill_fraction 0.12..0.95, base_color, highlight_color) for a sensor."""
    if kind == "cpu":
        lo, warn, crit = 32.0, 72.0, 88.0
        c_cool = (0, 212, 255)      # Electric Cyan
        c_warn = (255, 168, 0)      # Hot Amber
        c_crit = (255, 42, 24)      # Molten Red-Orange
    elif kind == "gpu":
        lo, warn, crit = 28.0, 72.0, 88.0
        c_cool = (0, 232, 132)      # Bio Emerald / Mint
        c_warn = (210, 235, 0)      # Acid Yellow-Lime
        c_crit = (255, 62, 18)      # Blazing Orange-Red
    else:  # aio
        lo, warn, crit = 22.0, 38.0, 48.0
        c_cool = (162, 78, 255)     # Plasma Violet
        c_warn = (255, 48, 168)     # Hot Magenta
        c_crit = (255, 24, 68)      # Alarm Crimson

    fill = 0.14 + 0.80 * max(0.0, min(1.0, (temp - lo) / (crit - lo)))

    if temp <= warn:
        t = max(0.0, (temp - lo) / max(1.0, warn - lo))
        # Keep distinct identity color strongly until approaching warning
        color = _lerp_rgb(c_cool, c_warn, t ** 2.2)
    else:
        t = min(1.0, (temp - warn) / max(1.0, crit - warn))
        color = _lerp_rgb(c_warn, c_crit, t)

    highlight = _lerp_rgb(color, (255, 255, 255), 0.45)
    return fill, color, highlight


def _circle_mask(size: int = SIZE) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((2, 2, size - 3, size - 3), fill=255)
    return mask


def _draw_outlined_text(
    draw: ImageDraw.ImageDraw,
    pos: Tuple[float, float],
    text: str,
    font: ImageFont.ImageFont,
    fill: Tuple[int, int, int, int] = (255, 255, 255, 255),
    outline: Tuple[int, int, int, int] = (0, 0, 0, 220),
    anchor: str = "mm",
    stroke: int = 2,
) -> None:
    x, y = pos
    for dx in range(-stroke, stroke + 1):
        for dy in range(-stroke, stroke + 1):
            if dx or dy:
                draw.text((x + dx, y + dy), text, font=font, fill=outline, anchor=anchor)
    draw.text((x, y), text, font=font, fill=fill, anchor=anchor)


def _draw_liquid_in_mask(
    canvas: Image.Image,
    mask: Image.Image,
    bbox: Tuple[int, int, int, int],
    fill_frac: float,
    color: Tuple[int, int, int],
    highlight: Tuple[int, int, int],
    phase: float,
    bubbles_seed: int,
) -> None:
    """Render glowing gradient liquid with wavy meniscus and bubbles clipped to mask."""
    x0, y0, x1, y1 = bbox
    h = y1 - y0
    w = x1 - x0
    surface_y = int(y1 - h * fill_frac)

    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    # Subtle dark ambient glow of the liquid color inside the empty upper air space
    air_tint = (*color, 26)
    draw.rectangle((x0, y0, x1, surface_y + 10), fill=air_tint)

    # Vertical gradient for liquid body (brighter near surface, deeper at bottom)
    deep = _lerp_rgb(color, (10, 12, 20), 0.45)
    bright = _lerp_rgb(color, highlight, 0.25)

    # Build wavy top edge polygon
    amp = max(4.0, min(9.0, h * 0.025))
    wave_pts = []
    back_wave_pts = []
    steps = max(24, w // 4)
    for i in range(steps + 1):
        px = x0 + (w * i) / steps
        angle = (i / steps) * math.tau * 1.15 + phase
        wy = surface_y + math.sin(angle) * amp
        bwy = surface_y + math.cos(angle * 0.9 + 1.1) * (amp * 0.75) - 4
        wave_pts.append((px, wy))
        back_wave_pts.append((px, bwy))

    # Back wave (slightly darker translucent depth wave)
    back_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(back_layer).polygon(back_wave_pts + [(x1, y1), (x0, y1)], fill=(*deep, 175))
    layer = Image.alpha_composite(layer, back_layer)

    # Main liquid gradient fill clipped by front wave
    grad = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    liq_h = max(1, y1 - (surface_y - int(amp)))
    for yy in range(max(y0, surface_y - int(amp)), y1 + 1):
        t = max(0.0, min(1.0, (yy - surface_y) / max(1, liq_h)))
        c = _lerp_rgb(bright, deep, t ** 0.85)
        gdraw.line([(x0, yy), (x1, yy)], fill=(*c, 238))

    wave_mask = Image.new("L", canvas.size, 0)
    ImageDraw.Draw(wave_mask).polygon(wave_pts + [(x1, y1), (x0, y1)], fill=255)
    front_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    front_layer.paste(grad, (0, 0), wave_mask)
    layer = Image.alpha_composite(layer, front_layer)

    # Glowing meniscus crest + translucent bubbles on a composited overlay
    fx = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    fx_draw = ImageDraw.Draw(fx, "RGBA")
    for offset, alpha, width in ((0, 235, 4), (4, 110, 7)):
        shifted = [(px, py + offset) for px, py in wave_pts]
        fx_draw.line(shifted, fill=(*highlight, alpha), width=width)

    # Rising translucent bubbles (more bubbles when hotter/fuller)
    bubble_count = int(5 + fill_frac * 12)
    for i in range(bubble_count):
        s = (bubbles_seed * 73 + i * 197) % 1000
        bx = x0 + int((0.14 + 0.72 * ((s * 37 % 100) / 100.0)) * w)
        by_rel = (s * 53 % 100) / 100.0
        by = int(surface_y + 16 + by_rel * max(10, (y1 - surface_y - 26)))
        if surface_y + 10 < by < y1 - 8:
            r = 2 + (s % 5)
            fx_draw.ellipse(
                (bx - r, by - r, bx + r, by + r),
                fill=(*highlight, 85),
                outline=(255, 255, 255, 165),
                width=1,
            )
            if r >= 4:
                fx_draw.ellipse((bx - r + 1, by - r + 1, bx - r + 3, by - r + 3), fill=(255, 255, 255, 200))
    layer = Image.alpha_composite(layer, fx)

    # Soft bloom glow around meniscus
    glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).line(wave_pts, fill=(*color, 195), width=14)
    glow = glow.filter(ImageFilter.GaussianBlur(12))
    layer = Image.alpha_composite(layer, glow)

    # Composite into canvas using container mask
    clipped = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    clipped.paste(layer, (0, 0), mask)
    canvas.alpha_composite(clipped)


def _apply_circular_bezel(img: Image.Image) -> Image.Image:
    """Clip to circular Kraken screen and add sleek metallic outer bezel + lens gloss."""
    out = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 255))
    mask = _circle_mask(SIZE)
    out.paste(img, (0, 0), mask)

    overlay = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    # Subtle inner vignette / dark bezel rim
    d.ellipse((3, 3, SIZE - 4, SIZE - 4), outline=(45, 52, 64, 220), width=5)
    d.ellipse((8, 8, SIZE - 9, SIZE - 9), outline=(12, 14, 18, 200), width=4)
    # Top glass lens crescent reflection
    d.arc((36, 22, SIZE - 36, SIZE - 36), start=215, end=325, fill=(255, 255, 255, 34), width=8)
    out.alpha_composite(overlay)
    return out.convert("RGB")


# =============================================================================
# CONCEPT 1: "Alchemist Vials" — 3 Sealed Vertical Glass Tubes
# =============================================================================
def render_concept_1_vials(cpu: float, gpu: float, aio: float, clock: str) -> Image.Image:
    img = Image.new("RGBA", (SIZE, SIZE), (10, 12, 18, 255))
    draw = ImageDraw.Draw(img)

    # Subtle radial dark background shading
    for r in range(320, 0, -8):
        shade = int(10 + (1 - r / 320) * 18)
        draw.ellipse((HALF - r, HALF - r, HALF + r, HALF + r), fill=(shade, shade + 3, shade + 9, 255))

    # Top header clock pill
    draw.rounded_rectangle((235, 36, 405, 86), radius=24, fill=(18, 22, 32, 230), outline=(65, 76, 98, 200), width=2)
    _draw_outlined_text(draw, (HALF, 61), clock, _font(32, bold=True), fill=(225, 235, 248, 255), stroke=1)

    specs = [
        ("cpu", "CPU", f"{cpu:.0f}°", cpu, 92, 224, 130, 500, 0.4, 11),
        ("gpu", "GPU", f"{gpu:.0f}°", gpu, 254, 386, 112, 518, 2.2, 29),
        ("aio", "AIO", f"{aio:.1f}°", aio, 416, 548, 130, 500, 4.1, 47),
    ]

    for kind, label, val_str, temp, x0, x1, y0, y1, phase, seed in specs:
        fill, color, highlight = liquid_style(kind, temp)
        cx = (x0 + x1) // 2

        # Outer aura glow behind hot vials
        if fill > 0.65:
            aura = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
            ImageDraw.Draw(aura).rounded_rectangle(
                (x0 - 6, y0 - 6, x1 + 6, y1 + 6), radius=48, fill=(*color, int(75 * fill))
            )
            img.alpha_composite(aura.filter(ImageFilter.GaussianBlur(18)))
            draw = ImageDraw.Draw(img)

        # Vial dark glass chamber interior
        draw.rounded_rectangle((x0, y0, x1, y1), radius=46, fill=(14, 18, 26, 255))

        # Liquid clipped to inner rounded vial
        vial_mask = Image.new("L", (SIZE, SIZE), 0)
        ImageDraw.Draw(vial_mask).rounded_rectangle((x0 + 4, y0 + 4, x1 - 4, y1 - 4), radius=42, fill=255)
        _draw_liquid_in_mask(img, vial_mask, (x0 + 4, y0 + 4, x1 - 4, y1 - 4), fill, color, highlight, phase, seed)

        glass = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(glass, "RGBA")
        # Graduated laboratory tick marks on right glass wall
        for step in range(1, 8):
            ty = int(y1 - (y1 - y0) * (step / 8.0))
            tlen = 14 if step % 2 == 0 else 8
            gdraw.line([(x1 - 10 - tlen, ty), (x1 - 10, ty)], fill=(255, 255, 255, 70), width=2)

        # Soft specular glass highlight bar on left side
        gdraw.rounded_rectangle((x0 + 11, y0 + 28, x0 + 19, y1 - 28), radius=4, fill=(255, 255, 255, 58))
        img.alpha_composite(glass)

        draw = ImageDraw.Draw(img, "RGBA")
        # Vial glass border + metallic top/bottom seal caps
        border_col = _lerp_rgb((95, 110, 132), color, 0.50 if fill > 0.6 else 0.20)
        draw.rounded_rectangle((x0, y0, x1, y1), radius=46, outline=(*border_col, 235), width=4)
        draw.rounded_rectangle((x0 + 20, y0 - 10, x1 - 20, y0 + 10), radius=6, fill=(58, 66, 80, 255), outline=(120, 132, 150, 255), width=2)
        draw.rounded_rectangle((x0 + 20, y1 - 10, x1 - 20, y1 + 10), radius=6, fill=(58, 66, 80, 255), outline=(120, 132, 150, 255), width=2)

        # Crisp label & temperature readout inside the vial
        _draw_outlined_text(draw, (cx, y0 + 48), label, _font(25, bold=True), fill=(215, 226, 240, 240), stroke=2)
        _draw_outlined_text(draw, (cx + 2, (y0 + y1) // 2 + 12), val_str, _font(42 if kind != "aio" else 31, bold=True), fill=(255, 255, 255, 255), stroke=3)

    # Bottom subtle status bar
    _draw_outlined_text(draw, (HALF, 578), "KRAKEN ELITE", _font(18, bold=True), fill=(130, 145, 168, 200), stroke=1)
    return _apply_circular_bezel(img)


# =============================================================================
# CONCEPT 2: "Reactor Porthole" — Full-Circle Split into 3 Sealed Liquid Bays
# =============================================================================
def render_concept_2_porthole(cpu: float, gpu: float, aio: float, clock: str) -> Image.Image:
    img = Image.new("RGBA", (SIZE, SIZE), (9, 11, 16, 255))

    bays = [
        ("cpu", "CPU", f"{cpu:.0f}°", cpu, 0, 208, 0.2, 13),
        ("gpu", "GPU", f"{gpu:.0f}°", gpu, 216, 424, 1.9, 31),
        ("aio", "AIO", f"{aio:.1f}°", aio, 432, 640, 3.7, 53),
    ]

    circle = _circle_mask(SIZE)
    for kind, label, val_str, temp, x0, x1, phase, seed in bays:
        fill, color, highlight = liquid_style(kind, temp)
        bay_mask = Image.new("L", (SIZE, SIZE), 0)
        ImageDraw.Draw(bay_mask).rectangle((x0, 0, x1, SIZE), fill=255)
        # Intersect bay with full circular viewport (edge-to-edge top & bottom)
        combined = Image.new("L", (SIZE, SIZE), 0)
        combined.paste(bay_mask, (0, 0), circle)
        # Map fill into the visible chord height of each bay while filling 0..SIZE
        _draw_liquid_in_mask(img, combined, (x0, 0, x1, SIZE), fill, color, highlight, phase, seed)

    # Subtle translucent measurement grid ticks across viewport
    grid = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grid, "RGBA")
    for gy in (128, 224, 320, 416, 512):
        gdraw.line([(16, gy), (SIZE - 16, gy)], fill=(255, 255, 255, 28), width=1)
    img.alpha_composite(grid)

    draw = ImageDraw.Draw(img, "RGBA")
    # Heavy dark titanium vertical bulkheads separating the 3 sealed liquids
    for bx in (208, 424):
        draw.rectangle((bx, 0, bx + 8, SIZE), fill=(14, 17, 24, 255))
        draw.line([(bx, 0), (bx, SIZE)], fill=(86, 98, 120, 225), width=2)
        draw.line([(bx + 8, 0), (bx + 8, SIZE)], fill=(86, 98, 120, 225), width=2)
        # Rivet bolts along bulkheads (extending closer to top/bottom rim)
        for ry in range(60, 600, 86):
            draw.ellipse((bx + 1, ry - 3, bx + 7, ry + 3), fill=(128, 142, 166, 225))

    # Readouts in each bay
    positions = [
        ("CPU", f"{cpu:.0f}°", 118, 305),
        ("GPU", f"{gpu:.0f}°", 320, 290),
        ("AIO", f"{aio:.1f}°", 522, 305),
    ]
    for idx, (label, val_str, cx, cy) in enumerate(positions):
        _draw_outlined_text(draw, (cx, cy - 42), label, _font(28, bold=True), fill=(224, 236, 250, 245), stroke=2)
        _draw_outlined_text(
            draw,
            (cx, cy + 12),
            val_str,
            _font(54 if idx < 2 else 42, bold=True),
            fill=(255, 255, 255, 255),
            stroke=4,
        )

    # Bottom floating dark clock badge
    draw.rounded_rectangle((230, 526, 410, 582), radius=28, fill=(10, 13, 20, 225), outline=(95, 112, 138, 220), width=2)
    _draw_outlined_text(draw, (HALF, 554), clock, _font(34, bold=True), fill=(240, 246, 255, 255), stroke=1)

    return _apply_circular_bezel(img)


# =============================================================================
# CONCEPT 3: "Containment Pods" — 3 Glass Spheres in Triangle Formation
# =============================================================================
def render_concept_3_pods(cpu: float, gpu: float, aio: float, clock: str) -> Image.Image:
    img = Image.new("RGBA", (SIZE, SIZE), (8, 10, 16, 255))
    draw = ImageDraw.Draw(img)

    # Subtle tech circuit rings in dark background
    for r in (290, 210, 120):
        draw.ellipse((HALF - r, HALF - r, HALF + r, HALF + r), outline=(30, 38, 54, 150), width=2)

    # Top sleek clock display
    _draw_outlined_text(draw, (HALF, 72), clock, _font(40, bold=True), fill=(225, 236, 250, 255), stroke=2)

    pods = [
        ("cpu", "CPU", f"{cpu:.0f}°", cpu, 192, 248, 116, 0.5, 17),
        ("gpu", "GPU", f"{gpu:.0f}°", gpu, 448, 248, 116, 2.4, 37),
        ("aio", "AIO", f"{aio:.1f}°", aio, 320, 466, 112, 4.0, 59),
    ]

    for kind, label, val_str, temp, cx, cy, rad, phase, seed in pods:
        fill, color, highlight = liquid_style(kind, temp)
        box = (cx - rad, cy - rad, cx + rad, cy + rad)

        # Ambient halo around pod (intensifies as temp rises)
        aura = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        ImageDraw.Draw(aura).ellipse(
            (cx - rad - 10, cy - rad - 10, cx + rad + 10, cy + rad + 10),
            fill=(*color, int(45 + 95 * fill)),
        )
        img.alpha_composite(aura.filter(ImageFilter.GaussianBlur(20)))
        draw = ImageDraw.Draw(img)

        # Dark glass sphere interior
        draw.ellipse(box, fill=(13, 17, 25, 255))

        # Liquid clipped to sphere
        pod_mask = Image.new("L", (SIZE, SIZE), 0)
        ImageDraw.Draw(pod_mask).ellipse((cx - rad + 4, cy - rad + 4, cx + rad - 4, cy + rad - 4), fill=255)
        _draw_liquid_in_mask(img, pod_mask, (cx - rad + 4, cy - rad + 4, cx + rad - 4, cy + rad - 4), fill, color, highlight, phase, seed)

        # Curved translucent specular glass reflection inside sphere
        gloss = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        ImageDraw.Draw(gloss, "RGBA").arc(
            (cx - rad + 14, cy - rad + 14, cx + rad - 14, cy + rad - 14),
            start=205,
            end=285,
            fill=(255, 255, 255, 85),
            width=7,
        )
        img.alpha_composite(gloss)

        draw = ImageDraw.Draw(img, "RGBA")
        # Metallic containment ring around sphere
        ring_col = _lerp_rgb((110, 124, 148), color, 0.55)
        draw.ellipse(box, outline=(*ring_col, 240), width=5)

        # Crisp text inside sphere
        _draw_outlined_text(draw, (cx, cy - 34), label, _font(26, bold=True), fill=(215, 228, 245, 245), stroke=2)
        _draw_outlined_text(
            draw,
            (cx, cy + 16),
            val_str,
            _font(50 if kind != "aio" else 40, bold=True),
            fill=(255, 255, 255, 255),
            stroke=4,
        )

    return _apply_circular_bezel(img)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    states = [
        ("cool", (46.0, 34.0, 27.5, "08:45")),
        ("warm", (70.0, 66.0, 36.5, "15:20")),
        ("hot", (86.0, 82.0, 44.5, "21:14")),
    ]
    concepts = [
        ("concept1_vials", render_concept_1_vials),
        ("concept2_porthole", render_concept_2_porthole),
        ("concept3_pods", render_concept_3_pods),
    ]
    for name, fn in concepts:
        for state_name, (cpu, gpu, aio, clock) in states:
            out_path = OUT_DIR / f"{name}_{state_name}.png"
            fn(cpu, gpu, aio, clock).save(out_path)
            print(f"Wrote {out_path}")


if __name__ == "__main__":
    main()
