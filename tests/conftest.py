"""Shared test fixtures: synthetic images, FakeBackend, and JsonFileRegistryStore."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image

from aurora.backends.base import DesktopBackend


def make_test_image(
    path: Path,
    *,
    width: int = 120,
    height: int = 80,
    bg_rgb: tuple[int, int, int] = (20, 40, 80),
    center_rgb: tuple[int, int, int] | None = (220, 120, 40),
    border_rgb: tuple[int, int, int] | None = None,
) -> Path:
    """Create a deterministic synthetic PNG image for tests."""
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    arr[:, :] = bg_rgb
    if center_rgb is not None:
        y0, y1 = height // 4, (3 * height) // 4
        x0, x1 = width // 4, (3 * width) // 4
        arr[y0:y1, x0:x1] = center_rgb
    if border_rgb is not None:
        b = max(2, min(width, height) // 16)
        arr[:b, :] = border_rgb
        arr[-b:, :] = border_rgb
        arr[:, :b] = border_rgb
        arr[:, -b:] = border_rgb
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


class FakeBackend(DesktopBackend):
    """In-memory DesktopBackend for safe, isolated testing without touching OS settings."""

    def __init__(self, initial_wallpaper: Path | None = None, monitors: list[str] | None = None) -> None:
        self.monitors = monitors or ["MON-1"]
        self.wallpapers: dict[str | None, Path | None] = {m: initial_wallpaper for m in self.monitors}
        self.wallpapers[None] = initial_wallpaper
        self.accent: str | None = None
        self.theme_mode: Literal["light", "dark"] | None = None
        self.broadcast_count: int = 0
        self.fail_on_get_wallpaper: bool = False

    def supports(self, feature: str) -> bool:
        return feature in {"wallpaper", "per_monitor_wallpaper", "accent", "theme_mode", "setting_change_broadcast"}

    def get_monitors(self) -> list[str]:
        return list(self.monitors)

    def get_wallpaper(self, monitor_id: str | None = None) -> Path | None:
        if self.fail_on_get_wallpaper:
            return None
        if monitor_id is None:
            return self.wallpapers.get(self.monitors[0]) if self.monitors else self.wallpapers.get(None)
        return self.wallpapers.get(monitor_id)

    def set_wallpaper(self, path: Path, monitor_id: str | None = None) -> None:
        resolved = Path(path).resolve()
        if monitor_id is None:
            for m in self.monitors:
                self.wallpapers[m] = resolved
            self.wallpapers[None] = resolved
        else:
            self.wallpapers[monitor_id] = resolved

    def set_accent(self, hex_color: str) -> None:
        self.accent = hex_color

    def set_theme_mode(self, mode: Literal["light", "dark"]) -> None:
        self.theme_mode = mode

    def broadcast_setting_change(self) -> None:
        self.broadcast_count += 1
