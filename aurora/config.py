"""Configuration models and TOML loader for Aurora."""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class RotationConfig(BaseModel):
    min_interval_minutes: float = Field(default=30.0, gt=0)
    max_interval_minutes: float = Field(default=90.0, gt=0)
    no_repeat_window: int = Field(default=10, ge=0)
    hotkey: str = "ctrl+alt+right"
    debounce_seconds: float = Field(default=2.0, ge=0.0)
    skip_fullscreen: bool = True

    @field_validator("max_interval_minutes")
    @classmethod
    def _validate_interval(cls, v: float, info) -> float:
        min_v = info.data.get("min_interval_minutes", 30.0)
        if v < min_v:
            raise ValueError("max_interval_minutes must be >= min_interval_minutes")
        return v


class SelectionConfig(BaseModel):
    mode: Literal["curated", "random"] = "curated"
    curated_threshold: float = Field(default=0.55, ge=0.0, le=1.0)
    favorite_weight: float = Field(default=2.5, gt=0.0)
    recent_weight: float = Field(default=1.5, gt=0.0)
    recent_days: int = Field(default=7, ge=1)
    long_unseen_max_weight: float = Field(default=2.0, ge=1.0)
    long_unseen_days: int = Field(default=30, ge=1)


class MoodsConfig(BaseModel):
    time_of_day_enabled: bool = True
    preferred: dict[str, float] = Field(
        default_factory=lambda: {
            "cool-calm": 1.0,
            "warm-vivid": 1.0,
            "muted-soft": 1.0,
            "high-contrast-dramatic": 1.0,
        }
    )


class TargetsConfig(BaseModel):
    taskbar: bool = True
    windows_terminal: bool = True
    editor: bool = True
    windows_terminal_settings_path: Path | None = None
    editor_colors_path: Path | None = None


class WidgetsConfig(BaseModel):
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=17842, ge=1, le=65535)
    grid_size: int = Field(default=16, ge=4, le=128)
    weather_location: str = "Seattle"
    weather_lat: float = 47.6062
    weather_lon: float = -122.3321


class AuroraConfig(BaseModel):
    folders: list[Path] = Field(default_factory=list)
    state_dir: Path = Field(default=Path("./state"))
    dry_run: bool = False
    rotation: RotationConfig = Field(default_factory=RotationConfig)
    selection: SelectionConfig = Field(default_factory=SelectionConfig)
    moods: MoodsConfig = Field(default_factory=MoodsConfig)
    targets: TargetsConfig = Field(default_factory=TargetsConfig)
    widgets: WidgetsConfig = Field(default_factory=WidgetsConfig)

    def resolved_editor_colors_path(self) -> Path:
        if self.targets.editor_colors_path is not None:
            return self.targets.editor_colors_path
        return self.state_dir / "targets" / "colors.json"

    @property
    def db_path(self) -> Path:
        return self.state_dir / "aurora.db"

    @property
    def snapshots_dir(self) -> Path:
        return self.state_dir / "snapshots"

    @property
    def lockfile_path(self) -> Path:
        return self.state_dir / "aurora.lock"

    @property
    def daemon_lockfile_path(self) -> Path:
        return self.state_dir / "daemon.lock"


def load_config(path: Path | str | None = None, *, dry_run: bool | None = None) -> AuroraConfig:
    """Load AuroraConfig from a TOML file, or return defaults if no path is given."""
    data: dict = {}
    base_dir = Path.cwd()
    if path is not None:
        cfg_path = Path(path).expanduser().resolve()
        base_dir = cfg_path.parent
        with cfg_path.open("rb") as f:
            data = tomllib.loads(f.read().decode("utf-8-sig"))

    cfg = AuroraConfig.model_validate(data)
    if not cfg.state_dir.is_absolute():
        cfg.state_dir = (base_dir / cfg.state_dir).resolve()
    cfg.folders = [
        (base_dir / p).resolve() if not p.is_absolute() else p.resolve()
        for p in cfg.folders
    ]
    if cfg.targets.editor_colors_path is not None and not cfg.targets.editor_colors_path.is_absolute():
        cfg.targets.editor_colors_path = (base_dir / cfg.targets.editor_colors_path).resolve()
    if (
        cfg.targets.windows_terminal_settings_path is not None
        and not cfg.targets.windows_terminal_settings_path.is_absolute()
    ):
        cfg.targets.windows_terminal_settings_path = (
            base_dir / cfg.targets.windows_terminal_settings_path
        ).resolve()

    if dry_run is not None:
        cfg.dry_run = dry_run
    return cfg


IS_FROZEN = bool(getattr(sys, "frozen", False))


def repo_root() -> Path:
    """Return the Aurora repository/project root directory."""
    return Path(__file__).resolve().parent.parent


def bundle_root() -> Path:
    """Return PyInstaller _MEIPASS bundle dir when frozen, else repo_root()."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return repo_root()


def user_data_dir() -> Path:
    """Return per-user writable data directory when frozen, else repo_root()."""
    if IS_FROZEN:
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else (Path.home() / "AppData" / "Local")
        d = base / "Aurora"
        d.mkdir(parents=True, exist_ok=True)
        return d
    return repo_root()


def default_config_path() -> Path:
    env_cfg = os.environ.get("AURORA_CONFIG_PATH")
    if env_cfg:
        return Path(env_cfg).expanduser().resolve()
    return user_data_dir() / "config.toml"


def _has_image_files(folder: Path) -> bool:
    exts = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
    try:
        for p in folder.rglob("*"):
            if p.is_file() and p.suffix.lower() in exts:
                return True
    except OSError:
        return False
    return False


def detect_starter_folders(base_dir: Path | None = None) -> list[Path]:
    """Detect sensible starter wallpaper folders for first-run config bootstrap."""
    user_walls = Path.home() / "Pictures" / "Wallpapers"
    if user_walls.is_dir() and _has_image_files(user_walls):
        return [user_walls.resolve()]

    if sys.platform == "win32":
        win_walls = Path(r"C:\Windows\Web\Wallpaper")
        if win_walls.is_dir() and _has_image_files(win_walls):
            return [win_walls.resolve()]

    fallback = (base_dir or repo_root()) / "wallpapers"
    fallback.mkdir(parents=True, exist_ok=True)
    return [fallback.resolve()]


def _format_folders_toml(folders: list[Path]) -> str:
    if not folders:
        return "folders = []"
    lines = ["folders = ["]
    for p in folders:
        lines.append(f"    {json.dumps(Path(p).resolve().as_posix())},")
    lines.append("]")
    return "\n".join(lines)


def ensure_default_config(
    config_path: Path | str | None = None,
    *,
    starter_folders: list[Path] | None = None,
) -> Path:
    """Create a starter config.toml if missing; return its path untouched if already present."""
    cfg_path = Path(config_path).expanduser().resolve() if config_path is not None else default_config_path()
    if cfg_path.exists():
        return cfg_path

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    folders = starter_folders if starter_folders is not None else detect_starter_folders(cfg_path.parent)
    folders_block = _format_folders_toml(folders)

    example_path = bundle_root() / "config.example.toml"
    if example_path.exists():
        template = example_path.read_text(encoding="utf-8")
        content = re.sub(r"folders\s*=\s*\[.*?\]", folders_block, template, count=1, flags=re.DOTALL)
    else:
        content = f'{folders_block}\n\nstate_dir = "./state"\ndry_run = false\n'

    cfg_path.write_text(content, encoding="utf-8")
    return cfg_path


def save_folders_to_config(config_path: Path | str, folders: list[Path]) -> None:
    """Update the folders list in an existing config.toml while preserving all other settings."""
    cfg_path = ensure_default_config(config_path)
    raw = cfg_path.read_text(encoding="utf-8-sig")
    folders_block = _format_folders_toml(folders)
    new_raw, count = re.subn(r"folders\s*=\s*\[.*?\]", folders_block, raw, count=1, flags=re.DOTALL)
    if count == 0:
        new_raw = f"{folders_block}\n\n{raw}"
    cfg_path.write_text(new_raw, encoding="utf-8")


def prune_default_wallpaper_fallback(folders: list[Path]) -> list[Path]:
    """Remove C:\\Windows\\Web\\Wallpaper fallback when user-owned folders with images exist."""
    if sys.platform != "win32" or len(folders) <= 1:
        return list(folders)
    win_default = Path(r"C:\Windows\Web\Wallpaper").resolve()
    non_default = [Path(p).resolve() for p in folders if Path(p).resolve() != win_default]
    if non_default and any(p.is_dir() and _has_image_files(p) for p in non_default):
        return non_default
    return list(folders)


def find_electron_binary(widgets_dir: Path | None = None) -> Path | None:
    """Locate the direct electron executable (avoiding .cmd console wrapper on Windows)."""
    wdir = Path(widgets_dir) if widgets_dir is not None else (repo_root() / "widgets")
    if os.name == "nt":
        direct_exe = wdir / "node_modules" / "electron" / "dist" / "electron.exe"
        if direct_exe.exists():
            return direct_exe
        fallback_cmd = wdir / "node_modules" / ".bin" / "electron.cmd"
        return fallback_cmd if fallback_cmd.exists() else None
    posix_bin = wdir / "node_modules" / ".bin" / "electron"
    return posix_bin if posix_bin.exists() else None


def gui_python_executable() -> str:
    """Return pythonw.exe on Windows when available so background/GUI spawns create no console."""
    if os.name == "nt":
        py_exe = Path(sys.executable)
        pyw = py_exe.with_name("pythonw.exe")
        if pyw.exists():
            return str(pyw)
    return sys.executable


