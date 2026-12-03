"""Abstract desktop backend interface shared by Windows and macOS."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Literal


class DesktopBackend(ABC):
    """Cross-platform desktop wallpaper and theme backend interface."""

    @abstractmethod
    def set_wallpaper(self, path: Path, monitor_id: str | None = None) -> None:
        """Set desktop wallpaper for a specific monitor_id or all monitors (None)."""

    @abstractmethod
    def get_wallpaper(self, monitor_id: str | None = None) -> Path | None:
        """Get current wallpaper path for a specific monitor_id or global (None)."""

    @abstractmethod
    def get_monitors(self) -> list[str]:
        """Return a list of attached monitor identifiers."""

    @abstractmethod
    def set_accent(self, hex_color: str) -> None:
        """Set the OS accent / colorization color from a '#RRGGBB' hex string."""

    @abstractmethod
    def set_theme_mode(self, mode: Literal["light", "dark"]) -> None:
        """Set OS light/dark theme mode."""

    @abstractmethod
    def supports(self, feature: str) -> bool:
        """Return True if this backend supports the named feature."""

    def broadcast_setting_change(self) -> None:
        """Notify shell/windows of theme or wallpaper setting changes."""
