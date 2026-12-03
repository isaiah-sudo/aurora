"""Base interface and Jinja2 template loader for Aurora theme targets."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from aurora.backends.base import DesktopBackend
from aurora.config import bundle_root
from aurora.palette import Palette

TEMPLATES_DIR = bundle_root() / "aurora" / "templates"


def get_template_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=False,
        keep_trailing_newline=True,
    )


class ThemeTarget(ABC):
    """Template-driven theme target."""

    name: str

    @abstractmethod
    def target_files(self) -> list[Path]:
        """Return files that must be snapshotted before applying this target."""

    @abstractmethod
    def apply(self, palette: Palette, backend: DesktopBackend) -> None:
        """Render and apply this target from the validated palette."""
