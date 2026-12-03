"""Generate high-DPI Aurora app icons (assets/aurora.png and assets/aurora.ico)."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


def generate_aurora_icon(size: int = 512) -> Image.Image:
    """Render an anti-aliased Aurora squircle emblem with glowing borealis ribbons."""
    y, x = np.mgrid[0:size, 0:size].astype(np.float32)
    nx = x / float(size)
    ny = y / float(size)

    # Midnight indigo-slate base gradient
    r = 10.0 + 14.0 * (1.0 - ny) + 18.0 * nx * (1.0 - ny)
    g = 15.0 + 18.0 * (1.0 - ny) + 12.0 * (1.0 - nx)
    b = 30.0 + 28.0 * (1.0 - ny) + 22.0 * nx

    # Layered Aurora borealis waves (cyan -> teal -> violet)
    w1_y = 0.56 - 0.14 * np.sin(nx * math.pi * 1.4 + 0.3)
    d1 = np.exp(-((ny - w1_y) / 0.13) ** 2)

    w2_y = 0.43 + 0.11 * np.cos(nx * math.pi * 1.6 - 0.4)
    d2 = np.exp(-((ny - w2_y) / 0.11) ** 2)

    w3_y = 0.32 - 0.08 * np.sin(nx * math.pi * 1.9 + 0.9)
    d3 = np.exp(-((ny - w3_y) / 0.09) ** 2)

    # Wave 1: Cyan / Teal
    r += d1 * 28.0
    g += d1 * 195.0
    b += d1 * 210.0

    # Wave 2: Emerald / Sky
    r += d2 * 56.0
    g += d2 * 155.0
    b += d2 * 235.0

    # Wave 3: Violet / Magenta highlight
    r += d3 * 165.0
    g += d3 * 78.0
    b += d3 * 225.0

    rgb = np.stack([np.clip(r, 0, 255), np.clip(g, 0, 255), np.clip(b, 0, 255)], axis=-1).astype(np.uint8)
    base = Image.fromarray(rgb, mode="RGB").convert("RGBA")

    # Anti-aliased rounded-square mask (supersampled 2x)
    mask_hi = Image.new("L", (size * 2, size * 2), 0)
    mdraw = ImageDraw.Draw(mask_hi)
    pad = int(size * 2 * 0.06)
    rad = int(size * 2 * 0.22)
    mdraw.rounded_rectangle([pad, pad, size * 2 - pad, size * 2 - pad], radius=rad, fill=255)
    mask = mask_hi.resize((size, size), Image.Resampling.LANCZOS)

    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(base, (0, 0), mask)

    # Subtle glass rim highlight
    rim = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rdraw = ImageDraw.Draw(rim)
    p = int(size * 0.03)
    rdraw.rounded_rectangle(
        [p, p, size - p, size - p],
        radius=int(size * 0.22),
        outline=(255, 255, 255, 64),
        width=max(2, size // 96),
    )
    return Image.alpha_composite(out, rim)


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    img = generate_aurora_icon(512)
    png_path = assets / "aurora.png"
    ico_path = assets / "aurora.ico"
    img.save(png_path, format="PNG")
    img.save(ico_path, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    print(f"Generated {png_path} and {ico_path}")


if __name__ == "__main__":
    main()
