"""Stubbed macOS desktop backend behind the shared DesktopBackend interface."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from aurora.backends.base import DesktopBackend


class MacOSBackend(DesktopBackend):
    """Stubbed macOS backend (planned via NSWorkspace / AppleScript)."""

    def supports(self, feature: str) -> bool:
        return False

    def set_wallpaper(self, path: Path, monitor_id: str | None = None) -> None:
        raise NotImplementedError("macOS backend is stubbed in this build.")

    def get_wallpaper(self, monitor_id: str | None = None) -> Path | None:
        raise NotImplementedError("macOS backend is stubbed in this build.")

    def get_monitors(self) -> list[str]:
        raise NotImplementedError("macOS backend is stubbed in this build.")

    def set_accent(self, hex_color: str) -> None:
        raise NotImplementedError("macOS backend is stubbed in this build.")

    def set_theme_mode(self, mode: Literal["light", "dark"]) -> None:
        raise NotImplementedError("macOS backend is stubbed in this build.")
