"""Template-driven theme target registry."""

from __future__ import annotations

from pathlib import Path

from aurora.config import AuroraConfig
from aurora.targets.base import ThemeTarget
from aurora.targets.editor import EditorColorsTarget
from aurora.targets.taskbar import TaskbarTarget
from aurora.targets.windows_terminal import WindowsTerminalTarget


def build_targets(cfg: AuroraConfig) -> list[ThemeTarget]:
    """Instantiate enabled theme targets from configuration."""
    targets: list[ThemeTarget] = []
    if cfg.targets.taskbar:
        targets.append(TaskbarTarget(cfg.state_dir))
    if cfg.targets.windows_terminal:
        targets.append(WindowsTerminalTarget(cfg.targets.windows_terminal_settings_path))
    if cfg.targets.editor:
        targets.append(EditorColorsTarget(cfg.resolved_editor_colors_path()))
    return targets


def all_target_files(cfg: AuroraConfig) -> list[Path]:
    """Return all potentially touched target files for baseline backup."""
    files: list[Path] = []
    for t in (
        TaskbarTarget(cfg.state_dir),
        WindowsTerminalTarget(cfg.targets.windows_terminal_settings_path),
        EditorColorsTarget(cfg.resolved_editor_colors_path()),
    ):
        files.extend(t.target_files())
    return files


__all__ = [
    "ThemeTarget",
    "TaskbarTarget",
    "WindowsTerminalTarget",
    "EditorColorsTarget",
    "build_targets",
    "all_target_files",
]
