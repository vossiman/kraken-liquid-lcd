"""Reactor Porthole 640x640 circular LCD renderer for NZXT Kraken Elite.

Renders three sealed full-height liquid chambers (CPU, GPU, AIO) inside a round
porthole bezel. Each liquid has its own cool identity color (Cyan / Emerald /
Violet) and smoothly rises and shifts toward alarming hues as temperature climbs.

Supports both:
  - Single static PIL.Image frames (for rapid static stepping or previews)
  - Seamless looping animated GIFs (played at ~10 FPS in Kraken hardware while
    only uploading over USB when temperatures or clock minute change).
"""

from __future__ import annotations

import io
import math
from datetime import datetime
from typing import Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from sensors import SystemTemperatures

SIZE = 640
HALF = SIZE // 2

_FONT_CANDIDATES = (
    (
        "/usr/share/fonts/truetype/ubuntu/Ubuntu-Bold.ttf",
        "/usr/share/fonts/truetype/ubuntu/Ubuntu-Regular.ttf",
    ),
    (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ),
)

# Bay geometry (3 full-height bays separated by 8px titanium bulkheads)
_BAYS = (
    # (key, label, x0, x1, text_cx, text_cy, val_font_size, phase_offset, seed)
    ("cpu", "CPU", 0, 208, 118, 305, 54, 0.2, 13),
    ("gpu", "GPU", 216, 424, 320, 290, 54, 1.9, 31),
    ("aio", "AIO", 432, 640, 522, 305, 42, 3.7, 53),
)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * max(0.0, min(1.0, t))


def _lerp_rgb(c1: Tuple[int, int, int], c2: Tuple[int, int, int], t: float) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(_lerp(c1[0], c2[0], t))),
        int(round(_lerp(c1[1], c2[1], t))),
        int(round(_lerp(c1[2], c2[2], t))),
    )


def liquid_style(kind: str, temp_c: Optional[float]) -> Tuple[float, Tuple[int, int, int], Tuple[int, int, int]]:
    """Return (fill_fraction, base_color, highlight_color) for a sensor temperature."""
    if kind == "cpu":
        lo, warn, crit = 32.0, 72.0, 88.0
        c_cool = (0, 212, 255)      # Electric Cyan
        c_warn = (255, 168, 0)      # Hot Amber
        c_crit = (255, 42, 24)      # Molten Red-Orange
    elif kind == "gpu":
        lo, warn, crit = 28.0, 72.0, 88.0
        c_cool = (0, 232, 132)      # Bio Emerald
        c_warn = (210, 235, 0)      # Acid Lime-Gold
        c_crit = (255, 62, 18)      # Blazing Orange-Red
    else:  # aio
        lo, warn, crit = 22.0, 38.0, 48.0
        c_cool = (162, 78, 255)     # Plasma Violet
        c_warn = (255, 48, 168)     # Hot Magenta
        c_crit = (255, 24, 68)      # Alarm Crimson

    if temp_c is None:
        return 0.10, (90, 100, 118), (150, 165, 185)

    fill = 0.14 + 0.80 * max(0.0, min(1.0, (temp_c - lo) / (crit - lo)))

    if temp_c <= warn:
        t = max(0.0, (temp_c - lo) / max(1.0, warn - lo))
        color = _lerp_rgb(c_cool, c_warn, t ** 2.2)
    else:
        t = min(1.0, (temp_c - warn) / max(1.0, crit - warn))
        color = _lerp_rgb(c_warn, c_crit, t)

    highlight = _lerp_rgb(color, (255, 255, 255), 0.45)
    return fill, color, highlight


def _load_font(size: int, bold: bool = True) -> ImageFont.ImageFont:
    for bold_path, reg_path in _FONT_CANDIDATES:
        path = bold_path if bold else reg_path
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _draw_outlined_text(
    draw: ImageDraw.ImageDraw,
    pos: Tuple[float, float],
    text: str,
    font: ImageFont.ImageFont,
    fill: Tuple[int, int, int, int] = (255, 255, 255, 255),
    outline: Tuple[int, int, int, int] = (0, 0, 0, 225),
    anchor: str = "mm",
    stroke: int = 3,
) -> None:
    x, y = pos
    for dx in range(-stroke, stroke + 1):
        for dy in range(-stroke, stroke + 1):
            if dx or dy:
                draw.text((x + dx, y + dy), text, font=font, fill=outline, anchor=anchor)
    draw.text((x, y), text, font=font, fill=fill, anchor=anchor)


def format_temp(temp_c: Optional[float], decimals: int = 0) -> str:
    if temp_c is None:
        return "N/A"
    return f"{temp_c:.{decimals}f}"


class ReactorPortholeRenderer:
    """Fast cached renderer for the 3-liquid Reactor Porthole Kraken LCD theme."""

    def __init__(
        self,
        resolution: Tuple[int, int] = (SIZE, SIZE),
        clock_format: str = "%H:%M",
    ) -> None:
        self.resolution = resolution
        self.clock_format = clock_format
        self._label_font = _load_font(28, bold=True)
        self._big_font = _load_font(54, bold=True)
        self._aio_font = _load_font(42, bold=True)
        self._clock_font = _load_font(34, bold=True)

        # Pre-compute circular mask, per-bay masks, and static metallic/glass chrome
        self._circle_mask = Image.new("L", (SIZE, SIZE), 0)
        ImageDraw.Draw(self._circle_mask).ellipse((2, 2, SIZE - 3, SIZE - 3), fill=255)

        self._bay_masks: dict[str, Image.Image] = {}
        for key, _lbl, x0, x1, *_rest in _BAYS:
            bay = Image.new("L", (SIZE, SIZE), 0)
            ImageDraw.Draw(bay).rectangle((x0, 0, x1, SIZE), fill=255)
            clipped = Image.new("L", (SIZE, SIZE), 0)
            clipped.paste(bay, (0, 0), self._circle_mask)
            self._bay_masks[key] = clipped

        self._chrome_overlay = self._build_chrome_overlay()

    def _build_chrome_overlay(self) -> Image.Image:
        """Build cached static grid, riveted bulkheads, clock pill frame, and bezel gloss."""
        overlay = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))

        # Subtle horizontal measurement lines
        grid = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(grid, "RGBA")
        for gy in (128, 224, 320, 416, 512):
            gdraw.line([(16, gy), (SIZE - 16, gy)], fill=(255, 255, 255, 28), width=1)
        overlay.alpha_composite(grid)

        # Heavy titanium vertical bulkheads + rivets
        bulk = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        bdraw = ImageDraw.Draw(bulk, "RGBA")
        for bx in (208, 424):
            bdraw.rectangle((bx, 0, bx + 8, SIZE), fill=(14, 17, 24, 255))
            bdraw.line([(bx, 0), (bx, SIZE)], fill=(86, 98, 120, 225), width=2)
            bdraw.line([(bx + 8, 0), (bx + 8, SIZE)], fill=(86, 98, 120, 225), width=2)
            for ry in range(60, 600, 86):
                bdraw.ellipse((bx + 1, ry - 3, bx + 7, ry + 3), fill=(128, 142, 166, 225))

        # Bottom floating clock pill container
        bdraw.rounded_rectangle(
            (230, 526, 410, 582),
            radius=28,
            fill=(10, 13, 20, 225),
            outline=(95, 112, 138, 220),
            width=2,
        )
        overlay.alpha_composite(bulk)

        # Outer circular bezel rim + subtle top glass lens gloss
        bezel = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        zdraw = ImageDraw.Draw(bezel, "RGBA")
        zdraw.ellipse((3, 3, SIZE - 4, SIZE - 4), outline=(45, 52, 64, 225), width=5)
        zdraw.ellipse((8, 8, SIZE - 9, SIZE - 9), outline=(12, 14, 18, 200), width=4)
        zdraw.arc((36, 22, SIZE - 36, SIZE - 36), start=215, end=325, fill=(255, 255, 255, 34), width=8)
        overlay.alpha_composite(bezel)

        # Clip everything cleanly to circle
        clipped = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        clipped.paste(overlay, (0, 0), self._circle_mask)
        return clipped

    def _build_text_overlay(self, state: Tuple[str, str, str, str]) -> Image.Image:
        """Render crisp labels, temperature values, and clock onto a reusable RGBA layer."""
        cpu_str, gpu_str, aio_str, time_str = state
        values = {
            "cpu": f"{cpu_str}°" if cpu_str != "N/A" else "N/A",
            "gpu": f"{gpu_str}°" if gpu_str != "N/A" else "N/A",
            "aio": f"{aio_str}°" if aio_str != "N/A" else "N/A",
        }
        layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer, "RGBA")

        for key, label, _x0, _x1, cx, cy, val_size, _phase, _seed in _BAYS:
            font = self._big_font if val_size >= 50 else self._aio_font
            _draw_outlined_text(
                draw, (cx, cy - 42), label, self._label_font, fill=(224, 236, 250, 245), stroke=2
            )
            _draw_outlined_text(
                draw, (cx, cy + 12), values[key], font, fill=(255, 255, 255, 255), stroke=4
            )

        _draw_outlined_text(
            draw, (HALF, 554), time_str, self._clock_font, fill=(240, 246, 255, 255), stroke=1
        )
        return layer

    def _draw_bay_liquid(
        self,
        canvas: Image.Image,
        key: str,
        x0: int,
        x1: int,
        fill_frac: float,
        color: Tuple[int, int, int],
        highlight: Tuple[int, int, int],
        phase: float,
        rise_progress: float,
        seed: int,
    ) -> None:
        w = x1 - x0
        surface_y = int(SIZE * (1.0 - fill_frac))
        amp = 8.0

        bay_w = w
        bay_img = Image.new("RGBA", (bay_w, SIZE), (0, 0, 0, 0))
        bdraw = ImageDraw.Draw(bay_img)

        # Ambient tint in upper air space
        bdraw.rectangle((0, 0, bay_w, min(SIZE, surface_y + 12)), fill=(*color, 26))

        deep = _lerp_rgb(color, (10, 12, 20), 0.45)
        bright = _lerp_rgb(color, highlight, 0.25)

        # Seamless periodic front & back waves (exact integer frequency across bay width)
        steps = 40
        wave_pts = []
        back_wave_pts = []
        for i in range(steps + 1):
            px = (bay_w * i) / steps
            angle = (i / steps) * math.tau + phase
            wy = surface_y + math.sin(angle) * amp
            bwy = surface_y + math.sin(angle - 1.4 - phase * 2.0) * (amp * 0.72) - 4
            wave_pts.append((px, wy))
            back_wave_pts.append((px, bwy))

        # Back translucent depth wave
        back_layer = Image.new("RGBA", (bay_w, SIZE), (0, 0, 0, 0))
        ImageDraw.Draw(back_layer).polygon(back_wave_pts + [(bay_w, SIZE), (0, SIZE)], fill=(*deep, 175))
        bay_img = Image.alpha_composite(bay_img, back_layer)

        # Vertical gradient strip stretched horizontally (much faster than line-by-line across width)
        top_y = max(0, surface_y - int(amp) - 2)
        grad_h = max(1, SIZE - top_y)
        strip = Image.new("RGBA", (1, grad_h))
        strip_pixels = []
        denom = max(1, SIZE - surface_y)
        for dy in range(grad_h):
            yy = top_y + dy
            t = max(0.0, min(1.0, (yy - surface_y) / denom))
            c = _lerp_rgb(bright, deep, t ** 0.85)
            strip_pixels.append((*c, 238))
        strip.putdata(strip_pixels)
        grad_rect = strip.resize((bay_w, grad_h), Image.Resampling.NEAREST)

        grad_full = Image.new("RGBA", (bay_w, SIZE), (0, 0, 0, 0))
        grad_full.paste(grad_rect, (0, top_y))
        wave_mask = Image.new("L", (bay_w, SIZE), 0)
        ImageDraw.Draw(wave_mask).polygon(wave_pts + [(bay_w, SIZE), (0, SIZE)], fill=255)
        front_layer = Image.new("RGBA", (bay_w, SIZE), (0, 0, 0, 0))
        front_layer.paste(grad_full, (0, 0), wave_mask)
        bay_img = Image.alpha_composite(bay_img, front_layer)

        # Glowing meniscus crest + smoothly rising bubbles
        fx = Image.new("RGBA", (bay_w, SIZE), (0, 0, 0, 0))
        fx_draw = ImageDraw.Draw(fx, "RGBA")
        for offset, alpha, width in ((0, 235, 4), (4, 110, 7)):
            shifted = [(px, py + offset) for px, py in wave_pts]
            fx_draw.line(shifted, fill=(*highlight, alpha), width=width)

        depth = max(30, SIZE - surface_y - 24)
        bubble_count = int(5 + fill_frac * 10)
        for i in range(bubble_count):
            s = (seed * 73 + i * 197) % 1000
            base_x = 0.14 + 0.72 * ((s * 37 % 100) / 100.0)
            base_y = (s * 53 % 100) / 100.0
            # Wrap vertically so bubbles float smoothly upward across the loop
            y_frac = (base_y - rise_progress) % 1.0
            wobble = math.sin(rise_progress * math.tau + i) * 3.0
            bx = int(base_x * bay_w + wobble)
            by = int(surface_y + 18 + y_frac * depth)
            if surface_y + 10 < by < SIZE - 8:
                r = 2 + (s % 5)
                # Fade bubbles gently near the top surface so wrap-around is invisible
                fade = min(1.0, y_frac * 5.0, (1.0 - y_frac) * 5.0)
                fill_a = int(85 * fade)
                out_a = int(165 * fade)
                if out_a > 10:
                    fx_draw.ellipse(
                        (bx - r, by - r, bx + r, by + r),
                        fill=(*highlight, fill_a),
                        outline=(255, 255, 255, out_a),
                        width=1,
                    )
        bay_img = Image.alpha_composite(bay_img, fx)

        # Soft meniscus glow
        glow = Image.new("RGBA", (bay_w, SIZE), (0, 0, 0, 0))
        ImageDraw.Draw(glow).line(wave_pts, fill=(*color, 190), width=14)
        glow = glow.filter(ImageFilter.GaussianBlur(10))
        bay_img = Image.alpha_composite(bay_img, glow)

        # Paste clipped to this bay's circular mask
        full_bay = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        full_bay.paste(bay_img, (x0, 0))
        clipped = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        clipped.paste(full_bay, (0, 0), self._bay_masks[key])
        canvas.alpha_composite(clipped)

    def format_state(
        self, temps: SystemTemperatures, now: Optional[datetime] = None
    ) -> Tuple[str, str, str, str]:
        current_time = (now or datetime.now()).strftime(self.clock_format)
        return (
            format_temp(temps.cpu_c, decimals=0),
            format_temp(temps.gpu_c, decimals=0),
            format_temp(temps.liquid_c, decimals=1),
            current_time,
        )

    def render(
        self,
        temps: SystemTemperatures,
        now: Optional[datetime] = None,
        *,
        anim_progress: float = 0.0,
        text_overlay: Optional[Image.Image] = None,
    ) -> Tuple[Image.Image, Tuple[str, str, str, str]]:
        """Render a single 640x640 RGB frame at animation progress in [0.0, 1.0)."""
        state = self.format_state(temps, now)
        text_layer = text_overlay if text_overlay is not None else self._build_text_overlay(state)

        canvas = Image.new("RGBA", (SIZE, SIZE), (9, 11, 16, 255))
        temp_map = {"cpu": temps.cpu_c, "gpu": temps.gpu_c, "aio": temps.liquid_c}

        for key, _lbl, x0, x1, _cx, _cy, _vs, phase0, seed in _BAYS:
            fill, color, highlight = liquid_style(key, temp_map[key])
            phase = phase0 + anim_progress * math.tau
            self._draw_bay_liquid(
                canvas, key, x0, x1, fill, color, highlight, phase, anim_progress, seed
            )

        canvas.alpha_composite(self._chrome_overlay)
        canvas.alpha_composite(text_layer)

        out = Image.new("RGB", (SIZE, SIZE), (0, 0, 0))
        out.paste(canvas.convert("RGB"), (0, 0), self._circle_mask)
        if self.resolution != (SIZE, SIZE):
            out = out.resize(self.resolution, Image.Resampling.LANCZOS)
        return out, state

    def render_gif(
        self,
        temps: SystemTemperatures,
        now: Optional[datetime] = None,
        *,
        rotation: int = 0,
        num_frames: int = 12,
        frame_duration_ms: int = 90,
        colors: int = 256,
    ) -> Tuple[bytes, Tuple[str, str, str, str]]:
        """Render a seamless looping animated GIF (bytes) ready for Kraken upload."""
        state = self.format_state(temps, now)
        text_layer = self._build_text_overlay(state)

        rgb_frames = []
        for idx in range(num_frames):
            progress = idx / num_frames
            frame, _ = self.render(temps, now, anim_progress=progress, text_overlay=text_layer)
            if rotation:
                frame = frame.rotate(rotation * -90)
            rgb_frames.append(frame)

        # Build one shared palette from frame 0 so there is zero color flicker across frames
        palette_img = rgb_frames[0].quantize(colors=colors, method=Image.Quantize.FASTOCTREE)
        p_frames = [palette_img] + [
            f.quantize(palette=palette_img, dither=Image.Dither.NONE) for f in rgb_frames[1:]
        ]

        buf = io.BytesIO()
        p_frames[0].save(
            buf,
            format="GIF",
            interlace=False,
            save_all=True,
            append_images=p_frames[1:],
            duration=frame_duration_ms,
            loop=0,
            optimize=True,
        )
        return buf.getvalue(), state
