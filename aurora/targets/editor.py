"""Target 3: Editor colors.json target rendered via Jinja2."""

from __future__ import annotations

from pathlib import Path

from aurora.backends.base import DesktopBackend
from aurora.palette import Palette
from aurora.snapshot import atomic_write_text
from aurora.targets.base import ThemeTarget, get_template_env


class EditorColorsTarget(ThemeTarget):
    """Renders editor colors.json from the active Aurora palette."""

    name = "editor"

    def __init__(self, colors_path: Path) -> None:
        self.colors_path = Path(colors_path)

    def target_files(self) -> list[Path]:
        return [self.colors_path]

    def render(self, palette: Palette) -> str:
        tmpl = get_template_env().get_template("editor_colors.json.j2")
        return tmpl.render(
            surface=palette.surface,
            foreground=palette.foreground,
            accent=palette.accent,
            secondary=palette.secondary,
            on_accent=palette.on_accent,
            selection=f"{palette.accent}55",
            mode=palette.mode,
        )

    def apply(self, palette: Palette, backend: DesktopBackend) -> None:
        atomic_write_text(self.colors_path, self.render(palette))
