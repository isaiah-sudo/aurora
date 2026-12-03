"""First-class aesthetic scoring and mood tagging for wallpaper selection."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from aurora.palette import (
    ClusterColor,
    Palette,
    extract_palette_from_array,
    preprocess_image_rgb,
)


@dataclass
class AestheticReport:
    score: float
    harmony_score: float
    contrast_score: float
    saliency_score: float
    detail_score: float
    monochrome_penalty: float
    muddy_penalty: float
    mood_tags: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _hue_dist(h1: float, h2: float) -> float:
    d = abs(h1 - h2) % 360.0
    return 360.0 - d if d > 180.0 else d


def _compute_harmony_score(clusters: list[ClusterColor]) -> float:
    """Reward analogous (12-45 deg) or complementary/split-complementary (125-180 deg) hue relationships."""
    vivid = [c for c in clusters if c.s >= 0.16 and c.population >= 0.03]
    if len(vivid) < 2:
        # Single dominant vivid color still gets moderate harmony if saturated
        return 0.52 if vivid and vivid[0].s >= 0.30 else 0.25

    top = vivid[:4]
    max_comp = 0.0
    weighted_dists: list[tuple[float, float]] = []
    for i in range(len(top)):
        for j in range(i + 1, len(top)):
            d = _hue_dist(top[i].h, top[j].h)
            w = (top[i].population * top[i].s) * (top[j].population * top[j].s)
            weighted_dists.append((d, w))
            # Complementary (150-180) or split-complementary (120-150)
            if 145.0 <= d <= 180.0:
                max_comp = max(max_comp, 1.0)
            elif 115.0 <= d < 145.0:
                max_comp = max(max_comp, 0.85)

    total_w = sum(w for _, w in weighted_dists) + 1e-8
    mean_d = sum(d * w for d, w in weighted_dists) / total_w

    # Analogous curve centered around ~28 deg
    analogous = math.exp(-((mean_d - 28.0) / 24.0) ** 2)
    harmony = max(analogous * 0.92, max_comp * 0.96)
    return float(max(0.0, min(1.0, harmony)))


def _compute_contrast_and_detail(lum: np.ndarray) -> tuple[float, float, float]:
    """Return (contrast_score, detail_score, dynamic_range)."""
    p05, p95 = np.percentile(lum, [5, 95])
    dyn_range = float(p95 - p05)
    std_l = float(lum.std())

    # Favor crisp dynamic range around 0.45..0.85
    range_score = min(1.0, dyn_range / 0.55)
    std_score = min(1.0, std_l / 0.22)
    contrast_score = float(0.65 * range_score + 0.35 * std_score)

    # Gradient / Laplacian detail energy
    gx = np.abs(np.diff(lum, axis=1, prepend=lum[:, :1]))
    gy = np.abs(np.diff(lum, axis=0, prepend=lum[:1, :]))
    grad = np.sqrt(gx * gx + gy * gy)
    mean_grad = float(grad.mean())
    p90_grad = float(np.percentile(grad, 90))
    detail_score = float(min(1.0, 0.55 * (mean_grad / 0.06) + 0.45 * (p90_grad / 0.16)))
    return contrast_score, detail_score, dyn_range


def _compute_saliency_center_score(rgb_norm: np.ndarray, lum: np.ndarray) -> float:
    """Measure fraction of visual saliency (gradient + color contrast from mean) in central 60%x60%."""
    mean_rgb = rgb_norm.mean(axis=(0, 1), keepdims=True)
    color_sal = np.linalg.norm(rgb_norm - mean_rgb, axis=2)

    gx = np.abs(np.diff(lum, axis=1, prepend=lum[:, :1]))
    gy = np.abs(np.diff(lum, axis=0, prepend=lum[:1, :]))
    grad_sal = np.sqrt(gx * gx + gy * gy)

    sal = 0.5 * (color_sal / (color_sal.max() + 1e-6)) + 0.5 * (grad_sal / (grad_sal.max() + 1e-6))
    h, w = sal.shape
    y0, y1 = int(h * 0.20), int(h * 0.80)
    x0, x1 = int(w * 0.20), int(w * 0.80)
    total_mass = float(sal.sum()) + 1e-6
    center_mass = float(sal[y0:y1, x0:x1].sum())
    ratio = center_mass / total_mass
    # Central 60%x60% is 36% of area; ratio > 0.45 indicates strong center saliency
    return float(max(0.0, min(1.0, (ratio - 0.22) / 0.42)))


def _compute_penalties(rgb_norm: np.ndarray, lum: np.ndarray, dyn_range: float) -> tuple[float, float, float]:
    """Return (monochrome_penalty, muddy_penalty, mean_saturation)."""
    cmax = rgb_norm.max(axis=2)
    cmin = rgb_norm.min(axis=2)
    delta = cmax - cmin
    l_map = (cmax + cmin) * 0.5
    denom = 1.0 - np.abs(2.0 * l_map - 1.0)
    sat_map = np.where(delta > 1e-5, delta / np.maximum(denom, 1e-5), 0.0)

    mean_sat = float(sat_map.mean())
    p90_sat = float(np.percentile(sat_map, 90))

    # Monochrome: very low saturation across the whole image
    if mean_sat < 0.08 and p90_sat < 0.16:
        mono_pen = 0.35 * (1.0 - mean_sat / 0.08)
    else:
        mono_pen = 0.0

    # Muddy: low-to-mid saturation, mid-dark lightness, compressed dynamic range
    muddy_mask = (sat_map >= 0.05) & (sat_map <= 0.34) & (lum >= 0.15) & (lum <= 0.52)
    muddy_frac = float(muddy_mask.mean())
    if muddy_frac > 0.55 and dyn_range < 0.42:
        muddy_pen = 0.28 * min(1.0, (muddy_frac - 0.55) / 0.45) * (1.0 - dyn_range / 0.42)
    else:
        muddy_pen = 0.0

    return float(mono_pen), float(muddy_pen), mean_sat


def derive_mood_tags(palette: Palette, contrast_score: float, mean_sat: float) -> list[str]:
    """Derive mood tags from weighted cluster hue, saturation, lightness, and contrast."""
    tags: list[str] = []
    if palette.clusters:
        dom = palette.clusters[0]
        h, s = dom.h, dom.s
    else:
        h, s = 210.0, mean_sat

    is_cool = 150.0 <= h <= 275.0
    is_warm = (h < 75.0) or (h >= 305.0)

    if is_cool and s <= 0.70:
        tags.append("cool-calm")
    if is_warm and (s >= 0.45 or mean_sat >= 0.35):
        tags.append("warm-vivid")
    if mean_sat < 0.30 and contrast_score < 0.70:
        tags.append("muted-soft")
    if contrast_score >= 0.72 and (palette.avg_lightness < 0.45 or mean_sat >= 0.35):
        tags.append("high-contrast-dramatic")

    if not tags:
        tags.append("cool-calm" if is_cool else ("warm-vivid" if is_warm else "muted-soft"))

    return tags


def analyze_image(path: Path) -> tuple[Palette, AestheticReport]:
    """Extract palette and compute aesthetic score + mood tags in one pass."""
    pixels = preprocess_image_rgb(path)
    palette = extract_palette_from_array(pixels, k=8)

    rgb_norm = pixels.astype(np.float32) / 255.0
    lum = 0.2126 * rgb_norm[:, :, 0] + 0.7152 * rgb_norm[:, :, 1] + 0.0722 * rgb_norm[:, :, 2]

    harmony = _compute_harmony_score(palette.clusters)
    contrast, detail, dyn_range = _compute_contrast_and_detail(lum)
    saliency = _compute_saliency_center_score(rgb_norm, lum)
    mono_pen, muddy_pen, mean_sat = _compute_penalties(rgb_norm, lum, dyn_range)

    raw_score = 0.30 * harmony + 0.25 * contrast + 0.25 * saliency + 0.20 * detail
    final_score = max(0.0, min(1.0, raw_score - mono_pen - muddy_pen))

    moods = derive_mood_tags(palette, contrast, mean_sat)
    report = AestheticReport(
        score=round(final_score, 4),
        harmony_score=round(harmony, 4),
        contrast_score=round(contrast, 4),
        saliency_score=round(saliency, 4),
        detail_score=round(detail, 4),
        monochrome_penalty=round(mono_pen, 4),
        muddy_penalty=round(muddy_pen, 4),
        mood_tags=moods,
    )
    return palette, report


def index_analyzer(path: Path) -> tuple[dict[str, Any], float, dict[str, Any], list[str]]:
    """Adapter for aurora.indexer.scan_folders(analyzer=...)."""
    palette, report = analyze_image(path)
    return palette.to_dict(), report.score, report.to_dict(), report.mood_tags
