"""Palette extraction via k-means (k=8) with HSL clamping, ΔL guard, and WCAG 2.1 contrast enforcement."""

from __future__ import annotations

import colorsys
import hashlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
from PIL import Image

from aurora.safety import ContrastAssertionError

SAT_MIN = 0.35
SAT_MAX = 0.75
LIGHT_MIN = 0.40
LIGHT_MAX = 0.65
MIN_DELTA_L = 0.20
MIN_WCAG_CONTRAST = 4.5


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        raise ValueError(f"Invalid hex color: {hex_color!r}")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def rgb_to_hsl(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    """Return (h_deg in [0, 360), s in [0, 1], l in [0, 1])."""
    r, g, b = (max(0, min(255, c)) / 255.0 for c in rgb)
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    return (h * 360.0) % 360.0, s, l


def hsl_to_rgb(h_deg: float, s: float, l: float) -> tuple[int, int, int]:
    """Convert (h_deg in [0, 360), s in [0, 1], l in [0, 1]) to 8-bit RGB."""
    h = (h_deg % 360.0) / 360.0
    s_c = max(0.0, min(1.0, s))
    l_c = max(0.0, min(1.0, l))
    r, g, b = colorsys.hls_to_rgb(h, l_c, s_c)
    return (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))


def _linearize_channel(c_8bit: int) -> float:
    c = c_8bit / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    """WCAG 2.1 relative luminance in [0.0, 1.0]."""
    r, g, b = (_linearize_channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    """WCAG 2.1 contrast ratio in [1.0, 21.0]."""
    l1 = relative_luminance(rgb1)
    l2 = relative_luminance(rgb2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def clamp_accent_hsl(h_deg: float, s: float, l: float) -> tuple[float, float, float]:
    """Clamp accent saturation to [0.35, 0.75] and lightness to [0.40, 0.65]."""
    return (h_deg % 360.0, max(SAT_MIN, min(SAT_MAX, s)), max(LIGHT_MIN, min(LIGHT_MAX, l)))


def enforce_foreground_contrast(
    fg_rgb: tuple[int, int, int],
    bg_rgb: tuple[int, int, int],
    min_ratio: float = MIN_WCAG_CONTRAST,
) -> tuple[int, int, int]:
    """Adjust foreground lightness toward white or black until WCAG contrast >= min_ratio."""
    if contrast_ratio(fg_rgb, bg_rgb) >= min_ratio:
        return fg_rgb

    bg_lum = relative_luminance(bg_rgb)
    h, s, _ = rgb_to_hsl(fg_rgb)
    # Choose direction with higher maximum possible contrast
    white_ratio = contrast_ratio((255, 255, 255), bg_rgb)
    black_ratio = contrast_ratio((0, 0, 0), bg_rgb)
    go_light = white_ratio >= black_ratio if bg_lum < 0.5 else black_ratio < white_ratio

    # Binary search lightness toward 1.0 (light) or 0.0 (dark), reducing saturation near extremes if needed
    for sat in (min(s, 0.25), min(s, 0.12), 0.0):
        lo, hi = (0.5, 1.0) if go_light else (0.0, 0.5)
        best: tuple[int, int, int] | None = None
        for _ in range(24):
            mid = (lo + hi) / 2.0
            cand = hsl_to_rgb(h, sat, mid)
            if contrast_ratio(cand, bg_rgb) >= min_ratio:
                best = cand
                if go_light:
                    hi = mid
                else:
                    lo = mid
            else:
                if go_light:
                    lo = mid
                else:
                    hi = mid
        if best is not None:
            return best

    return (255, 255, 255) if white_ratio >= black_ratio else (0, 0, 0)


@dataclass
class ClusterColor:
    rgb: tuple[int, int, int]
    hex: str
    h: float
    s: float
    l: float
    population: float
    score: float


@dataclass
class Palette:
    accent: str
    secondary: str
    surface: str
    foreground: str
    on_accent: str
    mode: Literal["light", "dark"]
    avg_lightness: float
    clusters: list[ClusterColor]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Palette:
        clusters = [ClusterColor(**{**c, "rgb": tuple(c["rgb"])}) for c in data.get("clusters", [])]
        return cls(
            accent=data["accent"],
            secondary=data["secondary"],
            surface=data["surface"],
            foreground=data["foreground"],
            on_accent=data["on_accent"],
            mode=data["mode"],
            avg_lightness=float(data["avg_lightness"]),
            clusters=clusters,
        )

    def assert_valid(self) -> None:
        """Enforce all saturation, lightness, ΔL, and WCAG 4.5:1 contrast invariants."""
        accent_rgb = hex_to_rgb(self.accent)
        surface_rgb = hex_to_rgb(self.surface)
        fg_rgb = hex_to_rgb(self.foreground)
        on_accent_rgb = hex_to_rgb(self.on_accent)

        _, acc_s, acc_l = rgb_to_hsl(accent_rgb)
        _, _, surf_l = rgb_to_hsl(surface_rgb)

        # Allow tiny rounding tolerance from 8-bit RGB quantization
        eps = 0.015
        if not (SAT_MIN - eps <= acc_s <= SAT_MAX + eps):
            raise ContrastAssertionError(f"Accent saturation {acc_s:.3f} outside [{SAT_MIN}, {SAT_MAX}]")
        if not (LIGHT_MIN - eps <= acc_l <= LIGHT_MAX + eps):
            raise ContrastAssertionError(f"Accent lightness {acc_l:.3f} outside [{LIGHT_MIN}, {LIGHT_MAX}]")

        delta_l = abs(acc_l - surf_l)
        if delta_l < (MIN_DELTA_L - eps):
            raise ContrastAssertionError(f"Accent/surface ΔL={delta_l:.3f} < {MIN_DELTA_L}")

        fg_ratio = contrast_ratio(fg_rgb, surface_rgb)
        if fg_ratio < MIN_WCAG_CONTRAST:
            raise ContrastAssertionError(f"Foreground/surface WCAG contrast {fg_ratio:.2f} < {MIN_WCAG_CONTRAST}")

        oa_ratio = contrast_ratio(on_accent_rgb, accent_rgb)
        if oa_ratio < MIN_WCAG_CONTRAST:
            raise ContrastAssertionError(f"On-accent/accent WCAG contrast {oa_ratio:.2f} < {MIN_WCAG_CONTRAST}")


def preprocess_image_rgb(path: Path, *, max_dim: int = 160, border_crop: float = 0.08) -> np.ndarray:
    """Load image, border-crop 8% on each edge, and downscale to max_dim x max_dim RGB uint8 array."""
    with Image.open(path) as im:
        rgb_im = im.convert("RGB")
        w, h = rgb_im.size
        dx = int(w * border_crop)
        dy = int(h * border_crop)
        if (w - 2 * dx) >= 16 and (h - 2 * dy) >= 16:
            rgb_im = rgb_im.crop((dx, dy, w - dx, h - dy))
        rgb_im.thumbnail((max_dim, max_dim), Image.Resampling.BILINEAR)
        return np.asarray(rgb_im, dtype=np.uint8)


def kmeans_rgb(pixels: np.ndarray, k: int = 8, max_iter: int = 20, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic NumPy k-means (k-means++ init) returning (centers_float[k,3], counts[k])."""
    flat = pixels.reshape(-1, 3).astype(np.float32)
    n = flat.shape[0]
    if n == 0:
        raise ValueError("Cannot run k-means on empty pixel array.")

    k_eff = min(k, n)
    rng = np.random.default_rng(seed)

    # k-means++ initialization
    centers = np.empty((k_eff, 3), dtype=np.float32)
    centers[0] = flat[int(rng.integers(0, n))]
    closest_dist_sq = np.sum((flat - centers[0]) ** 2, axis=1)
    for i in range(1, k_eff):
        total = float(closest_dist_sq.sum())
        if total <= 1e-6:
            centers[i] = flat[int(rng.integers(0, n))]
        else:
            probs = closest_dist_sq / total
            idx = int(rng.choice(n, p=probs))
            centers[i] = flat[idx]
        d2 = np.sum((flat - centers[i]) ** 2, axis=1)
        closest_dist_sq = np.minimum(closest_dist_sq, d2)

    labels = np.zeros(n, dtype=np.int32)
    for _ in range(max_iter):
        dists = np.sum((flat[:, None, :] - centers[None, :, :]) ** 2, axis=2)
        new_labels = np.argmin(dists, axis=1)
        if np.array_equal(new_labels, labels) and _ > 0:
            break
        labels = new_labels
        for j in range(k_eff):
            mask = labels == j
            if np.any(mask):
                centers[j] = flat[mask].mean(axis=0)
            else:
                centers[j] = flat[int(rng.integers(0, n))]

    counts = np.bincount(labels, minlength=k_eff)
    return centers, counts


def select_accent_cluster(
    scored_clusters: list[ClusterColor],
    surface_rgb: tuple[int, int, int],
    *,
    min_delta_l: float = MIN_DELTA_L,
) -> tuple[ClusterColor, tuple[int, int, int]]:
    """Pick the highest-scoring cluster whose clamped accent satisfies ΔL >= min_delta_l vs surface.

    Explicitly rejects and re-picks the next cluster if ΔL < min_delta_l.
    """
    if not scored_clusters:
        raise ContrastAssertionError("No clusters available for accent selection.")

    _, _, surf_l = rgb_to_hsl(surface_rgb)
    for cluster in scored_clusters:
        h, s, l = clamp_accent_hsl(cluster.h, cluster.s, cluster.l)
        cand_rgb = hsl_to_rgb(h, s, l)
        _, _, cand_l = rgb_to_hsl(cand_rgb)
        if abs(cand_l - surf_l) >= min_delta_l:
            return cluster, cand_rgb

    # If every cluster's natural clamped L was too close to surface (e.g. a mid-tone surface),
    # try pushing L to whichever boundary of [0.40, 0.65] maximizes ΔL.
    top = scored_clusters[0]
    h, s, _ = clamp_accent_hsl(top.h, top.s, top.l)
    target_l = LIGHT_MAX if abs(LIGHT_MAX - surf_l) >= abs(LIGHT_MIN - surf_l) else LIGHT_MIN
    cand_rgb = hsl_to_rgb(h, s, target_l)
    _, _, cand_l = rgb_to_hsl(cand_rgb)
    if abs(cand_l - surf_l) >= min_delta_l - 0.01:
        return top, cand_rgb

    raise ContrastAssertionError(
        f"Unable to satisfy accent/surface ΔL >= {min_delta_l} for surface lightness {surf_l:.3f}."
    )


def _hue_distance_deg(h1: float, h2: float) -> float:
    d = abs(h1 - h2) % 360.0
    return 360.0 - d if d > 180.0 else d


def extract_palette_from_array(pixels: np.ndarray, k: int = 8) -> Palette:
    """Run k-means (k=8) and derive a contrast-safe Palette from an RGB uint8 array."""
    digest = hashlib.blake2b(pixels.tobytes()[:4096], digest_size=4).digest()
    seed = int.from_bytes(digest, "little")

    centers, counts = kmeans_rgb(pixels, k=k, seed=seed)
    total_px = float(counts.sum())

    # Image average perceived lightness
    flat_norm = pixels.reshape(-1, 3).astype(np.float32) / 255.0
    avg_l = float((0.2126 * flat_norm[:, 0] + 0.7152 * flat_norm[:, 1] + 0.0722 * flat_norm[:, 2]).mean())
    mode: Literal["light", "dark"] = "dark" if avg_l < 0.5 else "light"

    clusters: list[ClusterColor] = []
    for center, count in zip(centers, counts):
        rgb = (int(round(center[0])), int(round(center[1])), int(round(center[2])))
        h, s, l = rgb_to_hsl(rgb)
        pop = float(count) / total_px
        score = pop * s
        clusters.append(
            ClusterColor(
                rgb=rgb,
                hex=rgb_to_hex(rgb),
                h=h,
                s=s,
                l=l,
                population=pop,
                score=score,
            )
        )

    clusters.sort(key=lambda c: c.score, reverse=True)

    dom_hue = clusters[0].h if clusters else 210.0
    if mode == "dark":
        surface_rgb = hsl_to_rgb(dom_hue, 0.14, 0.11)
        base_fg = hsl_to_rgb(dom_hue, 0.08, 0.92)
    else:
        surface_rgb = hsl_to_rgb(dom_hue, 0.10, 0.95)
        base_fg = hsl_to_rgb(dom_hue, 0.12, 0.12)

    accent_cluster, accent_rgb = select_accent_cluster(clusters, surface_rgb, min_delta_l=MIN_DELTA_L)

    # Pick secondary cluster with >= 25 deg hue separation when possible
    sec_cluster = None
    for c in clusters:
        if c is not accent_cluster and _hue_distance_deg(c.h, accent_cluster.h) >= 25.0:
            sec_cluster = c
            break
    if sec_cluster is None:
        sec_cluster = clusters[1] if len(clusters) > 1 else accent_cluster

    sec_h, sec_s, sec_l = clamp_accent_hsl(
        sec_cluster.h if sec_cluster is not accent_cluster else (accent_cluster.h + 35.0) % 360.0,
        sec_cluster.s,
        sec_cluster.l,
    )
    secondary_rgb = hsl_to_rgb(sec_h, sec_s, sec_l)

    fg_rgb = enforce_foreground_contrast(base_fg, surface_rgb, min_ratio=MIN_WCAG_CONTRAST)
    on_accent_rgb = enforce_foreground_contrast(
        (255, 255, 255) if relative_luminance(accent_rgb) < 0.3 else (15, 15, 20),
        accent_rgb,
        min_ratio=MIN_WCAG_CONTRAST,
    )

    palette = Palette(
        accent=rgb_to_hex(accent_rgb),
        secondary=rgb_to_hex(secondary_rgb),
        surface=rgb_to_hex(surface_rgb),
        foreground=rgb_to_hex(fg_rgb),
        on_accent=rgb_to_hex(on_accent_rgb),
        mode=mode,
        avg_lightness=round(avg_l, 4),
        clusters=clusters,
    )
    palette.assert_valid()
    return palette


def extract_palette(path: Path, k: int = 8) -> Palette:
    """Extract a validated Palette from an image file."""
    arr = preprocess_image_rgb(path)
    return extract_palette_from_array(arr, k=k)
