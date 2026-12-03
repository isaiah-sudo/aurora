"""Target 1: Windows taskbar/DWM accent color and light/dark mode."""

from __future__ import annotations

from pathlib import Path

from aurora.backends.base import DesktopBackend
from aurora.palette import Palette, hex_to_rgb
from aurora.snapshot import atomic_write_text
from aurora.targets.base import ThemeTarget, get_template_env


class TaskbarTarget(ThemeTarget):
    """Renders taskbar_accent.reg via Jinja2 and applies OS accent + theme mode."""

    name = "taskbar"

    def __init__(self, state_dir: Path) -> None:
        self.rendered_reg_path = Path(state_dir) / "rendered" / "taskbar_accent.reg"

    def target_files(self) -> list[Path]:
        return [self.rendered_reg_path]

    def render(self, palette: Palette) -> str:
        r, g, b = hex_to_rgb(palette.accent)
        abgr_dword = (0xFF << 24) | (b << 16) | (g << 8) | r
        light_dword = "00000001" if palette.mode == "light" else "00000000"
        tmpl = get_template_env().get_template("taskbar_accent.reg.j2")
        return tmpl.render(
            mode=palette.mode,
            abgr_hex=f"{abgr_dword:08x}",
            light_dword=light_dword,
        )

    def apply(self, palette: Palette, backend: DesktopBackend) -> None:
        rendered = self.render(palette)
        atomic_write_text(self.rendered_reg_path, rendered)
        if backend.supports("theme_mode"):
            backend.set_theme_mode(palette.mode)
        if backend.supports("accent"):
            backend.set_accent(palette.accent)
