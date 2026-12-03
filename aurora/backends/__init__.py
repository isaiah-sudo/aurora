"""Desktop backend factory."""

from __future__ import annotations

import sys

from aurora.backends.base import DesktopBackend
from aurora.backends.macos import MacOSBackend
from aurora.backends.windows import WindowsBackend


def get_backend() -> DesktopBackend:
    if sys.platform == "win32":
        return WindowsBackend()
    if sys.platform == "darwin":
        return MacOSBackend()
    raise RuntimeError(f"Unsupported platform: {sys.platform}")


__all__ = ["DesktopBackend", "WindowsBackend", "MacOSBackend", "get_backend"]
