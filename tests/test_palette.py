"""Tests for Phase 3 palette extraction, clamping, ΔL rejection, WCAG contrast, and abort-revert."""

from __future__ import annotations

from pathlib import Path

import pytest

from aurora.config import AuroraConfig
from aurora.db import AuroraDB
from aurora.engine import AuroraEngine
from aurora.indexer import scan_folders
from aurora.palette import (
    ClusterColor,
    Palette,
    clamp_accent_hsl,
    contrast_ratio,
    extract_palette,
    hex_to_rgb,
    hsl_to_rgb,
    rgb_to_hsl,
    select_accent_cluster,
)
from aurora.safety import ContrastAssertionError
from aurora.snapshot import JsonFileRegistryStore
from tests.conftest import FakeBackend, make_test_image


def test_clamp_accent_hsl_bounds() -> None:
    _, s_low, l_low = clamp_accent_hsl(120.0, 0.05, 0.10)
    assert s_low == pytest.approx(0.35)
    assert l_low == pytest.approx(0.40)

    _, s_high, l_high = clamp_accent_hsl(240.0, 0.99, 0.95)
    assert s_high == pytest.approx(0.75)
    assert l_high == pytest.approx(0.65)


def test_border_crop_ignores_neon_frame(tmp_path: Path) -> None:
    # 8% border crop should strip the thin bright-green border and pick the deep blue/teal interior
    img = make_test_image(
        tmp_path / "framed.png",
        width=200,
        height=200,
        bg_rgb=(20, 60, 140),
        center_rgb=(40, 110, 190),
        border_rgb=(0, 255, 0),
    )
    pal = extract_palette(img)
    acc_h, _, _ = rgb_to_hsl(hex_to_rgb(pal.accent))
    # Blue hue is around 200-240 deg, definitely not pure green (~120 deg)
    assert 185.0 <= acc_h <= 255.0


def test_select_accent_cluster_rejects_low_delta_l() -> None:
    # Mid-dark surface at L=0.40 -> cluster #1 has L=0.50 (ΔL=0.10 < 0.20, must be rejected!)
    # Cluster #2 has L=0.65 (ΔL=0.25 >= 0.20, should be picked!)
    surface_rgb = hsl_to_rgb(200.0, 0.1, 0.40)
    c1_rgb = hsl_to_rgb(10.0, 0.7, 0.50)
    c2_rgb = hsl_to_rgb(210.0, 0.6, 0.65)

    c1 = ClusterColor(rgb=c1_rgb, hex="#aa4433", h=10.0, s=0.7, l=0.50, population=0.5, score=0.35)
    c2 = ClusterColor(rgb=c2_rgb, hex="#6699cc", h=210.0, s=0.6, l=0.65, population=0.3, score=0.18)

    picked_cluster, picked_rgb = select_accent_cluster([c1, c2], surface_rgb, min_delta_l=0.20)
    assert picked_cluster is c2
    _, _, picked_l = rgb_to_hsl(picked_rgb)
    _, _, surf_l = rgb_to_hsl(surface_rgb)
    assert abs(picked_l - surf_l) >= 0.20 - 0.01


def test_light_and_dark_mode_forced_from_image_lightness(tmp_path: Path) -> None:
    dark_img = make_test_image(tmp_path / "dark.png", bg_rgb=(12, 16, 28), center_rgb=(35, 90, 170))
    light_img = make_test_image(tmp_path / "light.png", bg_rgb=(238, 242, 248), center_rgb=(190, 210, 240))

    pal_dark = extract_palette(dark_img)
    pal_light = extract_palette(light_img)

    assert pal_dark.mode == "dark"
    assert pal_dark.avg_lightness < 0.5
    assert pal_light.mode == "light"
    assert pal_light.avg_lightness >= 0.5


@pytest.mark.parametrize(
    "bg,center",
    [
        ((0, 0, 0), (255, 0, 0)),
        ((255, 255, 255), (255, 255, 0)),
        ((120, 120, 120), (130, 130, 130)),
        ((10, 25, 40), (240, 180, 60)),
        ((245, 235, 220), (80, 140, 90)),
        ((255, 0, 255), (0, 255, 255)),
        ((15, 15, 15), (45, 45, 50)),
        ((230, 230, 230), (200, 200, 205)),
    ],
)
def test_palette_clamping_and_wcag_contrast_across_diverse_images(
    tmp_path: Path, bg: tuple[int, int, int], center: tuple[int, int, int]
) -> None:
    img = make_test_image(tmp_path / "sample.png", bg_rgb=bg, center_rgb=center)
    pal = extract_palette(img)
    pal.assert_valid()

    fg_ratio = contrast_ratio(hex_to_rgb(pal.foreground), hex_to_rgb(pal.surface))
    oa_ratio = contrast_ratio(hex_to_rgb(pal.on_accent), hex_to_rgb(pal.accent))
    assert fg_ratio >= 4.5
    assert oa_ratio >= 4.5


def test_engine_aborts_on_invalid_palette_and_reverts_on_target_failure(tmp_path: Path) -> None:
    walls = tmp_path / "walls"
    wp_orig = make_test_image(tmp_path / "orig.png", bg_rgb=(20, 20, 20), center_rgb=(40, 80, 160))
    wp_cand = make_test_image(walls / "cand.png", bg_rgb=(15, 30, 60), center_rgb=(200, 90, 40))

    cfg = AuroraConfig(folders=[walls], state_dir=tmp_path / "state")
    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")
    backend = FakeBackend(initial_wallpaper=wp_orig)

    class FailingTarget:
        def target_files(self) -> list[Path]:
            return []

        def apply(self, palette: Palette, backend_obj) -> None:
            raise RuntimeError("Simulated target write failure")

    with AuroraDB(cfg.db_path) as db:
        scan_folders(db, cfg.folders)
        row = db.list_active_images()[0]
        engine = AuroraEngine(cfg, db, backend, registry_store=reg_store, targets=[FailingTarget()])

        # 1. Invalid palette raises ContrastAssertionError BEFORE touching wallpaper
        bad_pal = Palette(
            accent="#777777",
            secondary="#888888",
            surface="#707070",
            foreground="#757575",
            on_accent="#777777",
            mode="dark",
            avg_lightness=0.2,
            clusters=[],
        )
        with pytest.raises(ContrastAssertionError):
            engine.apply_image(row, palette=bad_pal, respect_debounce=False, respect_fullscreen=False)
        assert backend.get_wallpaper() == wp_orig.resolve()

        # 2. Valid palette but target fails mid-apply -> automatically reverts to orig wallpaper
        with pytest.raises(RuntimeError, match="Simulated target write failure"):
            engine.apply_image(row, respect_debounce=False, respect_fullscreen=False)
        assert backend.get_wallpaper() != wp_cand.resolve()
        assert backend.broadcast_count >= 1
