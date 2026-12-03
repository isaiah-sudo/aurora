"""Target 2: Windows Terminal color scheme target.

Verified Microsoft Learn API References:
- Color schemes schema & required/optional keys:
  https://learn.microsoft.com/en-us/windows/terminal/customize-settings/color-schemes
- Profile appearance (profiles.defaults.colorScheme):
  https://learn.microsoft.com/en-us/windows/terminal/customize-settings/profile-appearance
- Standard settings.json locations (Store stable, Store preview, Unpackaged):
  https://learn.microsoft.com/en-us/windows/terminal/install
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from aurora.backends.base import DesktopBackend
from aurora.palette import (
    Palette,
    enforce_foreground_contrast,
    hex_to_rgb,
    hsl_to_rgb,
    rgb_to_hex,
)
from aurora.snapshot import atomic_write_text
from aurora.targets.base import ThemeTarget, get_template_env

SCHEME_NAME = "Aurora"


def discover_windows_terminal_settings(explicit_path: Path | None = None) -> Path | None:
    """Locate Windows Terminal settings.json across Store stable, Store preview, and Unpackaged paths."""
    if explicit_path is not None:
        return Path(explicit_path)

    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None

    base = Path(local_app_data)
    candidates = [
        base / "Packages" / "Microsoft.WindowsTerminal_8wekyb3d8bbwe" / "LocalState" / "settings.json",
        base / "Packages" / "Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe" / "LocalState" / "settings.json",
        base / "Microsoft" / "Windows Terminal" / "settings.json",
    ]
    for p in candidates:
        if p.exists():
            return p
    return None


def _strip_json_comments(raw: str) -> str:
    """Strip // line comments and /* */ block comments outside JSON string literals."""
    pattern = re.compile(r'("(?:\\.|[^"\\])*")|//[^\r\n]*|/\*.*?\*/', re.DOTALL)
    return pattern.sub(lambda m: m.group(1) if m.group(1) else "", raw)


def _ansi_color(hue: float, surface_rgb: tuple[int, int, int], *, bright: bool, is_dark: bool) -> str:
    if is_dark:
        lightness = 0.68 if bright else 0.54
        sat = 0.72 if bright else 0.62
    else:
        lightness = 0.44 if bright else 0.34
        sat = 0.72 if bright else 0.65
    rgb = enforce_foreground_contrast(hsl_to_rgb(hue, sat, lightness), surface_rgb, min_ratio=3.5)
    return rgb_to_hex(rgb)


class WindowsTerminalTarget(ThemeTarget):
    """Upserts the 'Aurora' color scheme into Windows Terminal settings.json via Jinja2."""

    name = "windows_terminal"

    def __init__(self, settings_path: Path | None = None) -> None:
        self.settings_path = discover_windows_terminal_settings(settings_path)

    def target_files(self) -> list[Path]:
        if self.settings_path is not None:
            return [self.settings_path]
        return []

    def render_scheme(self, palette: Palette) -> dict[str, str]:
        surf_rgb = hex_to_rgb(palette.surface)
        is_dark = palette.mode == "dark"

        black = rgb_to_hex(hsl_to_rgb(0, 0.05, 0.12 if is_dark else 0.18))
        bright_black = rgb_to_hex(hsl_to_rgb(0, 0.05, 0.38 if is_dark else 0.42))
        white = rgb_to_hex(hsl_to_rgb(0, 0.05, 0.84 if is_dark else 0.78))
        bright_white = rgb_to_hex(hsl_to_rgb(0, 0.05, 0.96 if is_dark else 0.92))

        selection_bg = rgb_to_hex(
            hsl_to_rgb(
                palette.clusters[0].h if palette.clusters else 210.0,
                0.35,
                0.28 if is_dark else 0.80,
            )
        )

        ctx: dict[str, Any] = {
            "name": SCHEME_NAME,
            "background": palette.surface,
            "foreground": palette.foreground,
            "cursorColor": palette.accent,
            "selectionBackground": selection_bg,
            "black": black,
            "red": _ansi_color(4.0, surf_rgb, bright=False, is_dark=is_dark),
            "green": _ansi_color(135.0, surf_rgb, bright=False, is_dark=is_dark),
            "yellow": _ansi_color(45.0, surf_rgb, bright=False, is_dark=is_dark),
            "blue": _ansi_color(215.0, surf_rgb, bright=False, is_dark=is_dark),
            "purple": _ansi_color(285.0, surf_rgb, bright=False, is_dark=is_dark),
            "cyan": _ansi_color(185.0, surf_rgb, bright=False, is_dark=is_dark),
            "white": white,
            "brightBlack": bright_black,
            "brightRed": _ansi_color(4.0, surf_rgb, bright=True, is_dark=is_dark),
            "brightGreen": _ansi_color(135.0, surf_rgb, bright=True, is_dark=is_dark),
            "brightYellow": _ansi_color(45.0, surf_rgb, bright=True, is_dark=is_dark),
            "brightBlue": _ansi_color(215.0, surf_rgb, bright=True, is_dark=is_dark),
            "brightPurple": _ansi_color(285.0, surf_rgb, bright=True, is_dark=is_dark),
            "brightCyan": _ansi_color(185.0, surf_rgb, bright=True, is_dark=is_dark),
            "brightWhite": bright_white,
        }
        tmpl = get_template_env().get_template("windows_terminal_scheme.json.j2")
        return json.loads(tmpl.render(**ctx))

    def apply(self, palette: Palette, backend: DesktopBackend) -> None:
        if self.settings_path is None or not self.settings_path.exists():
            return

        raw = self.settings_path.read_text(encoding="utf-8")
        data = json.loads(_strip_json_comments(raw)) if raw.strip() else {}

        scheme = self.render_scheme(palette)
        schemes = data.setdefault("schemes", [])
        if not isinstance(schemes, list):
            schemes = []
            data["schemes"] = schemes

        replaced = False
        for idx, existing in enumerate(schemes):
            if isinstance(existing, dict) and existing.get("name") == SCHEME_NAME:
                schemes[idx] = scheme
                replaced = True
                break
        if not replaced:
            schemes.append(scheme)

        profiles = data.setdefault("profiles", {})
        defaults = profiles.setdefault("defaults", {})
        defaults["colorScheme"] = SCHEME_NAME

        atomic_write_text(self.settings_path, json.dumps(data, indent=4) + "\n")
