"""Tests for Phase 1 config and safety primitives."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from aurora.cli import build_parser
from aurora.config import load_config
from aurora.safety import (
    AuroraLockError,
    Debouncer,
    FileLock,
    get_foreground_window_state,
    is_fullscreen_app_active,
    send_window_to_bottom,
)


def test_file_lock_contention_and_release(tmp_path: Path) -> None:
    lock_path = tmp_path / "aurora.lock"
    lock1 = FileLock(lock_path)
    lock2 = FileLock(lock_path)

    with lock1:
        assert lock_path.exists()
        with pytest.raises(AuroraLockError):
            lock2.acquire()

    assert not lock_path.exists()
    with lock2:
        assert lock_path.exists()


def test_file_lock_stale_pid_recovery(tmp_path: Path) -> None:
    lock_path = tmp_path / "aurora.lock"
    # Use a bogus high PID that does not exist
    lock_path.write_text("99999999\n", encoding="ascii")

    lock = FileLock(lock_path)
    with lock:
        assert int(lock_path.read_text(encoding="ascii").strip()) == os.getpid()
    assert not lock_path.exists()


def test_debouncer_enforces_interval(tmp_path: Path) -> None:
    deb = Debouncer(tmp_path, min_interval_seconds=2.0)
    assert deb.check_and_record(now=100.0) is True
    assert deb.check_and_record(now=101.0) is False
    assert deb.check_and_record(now=101.99) is False
    assert deb.check_and_record(now=102.0) is True

    # New instance picks up persisted timestamp
    deb2 = Debouncer(tmp_path, min_interval_seconds=2.0)
    assert deb2.allow(now=103.0) is False
    assert deb2.allow(now=104.0) is True


def test_config_loads_toml_and_dry_run_override(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        'folders = ["./walls"]\n'
        'state_dir = "./my_state"\n'
        "[rotation]\n"
        "min_interval_minutes = 30\n"
        "max_interval_minutes = 90\n",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file, dry_run=True)
    assert cfg.dry_run is True
    assert cfg.folders == [(tmp_path / "walls").resolve()]
    assert cfg.state_dir == (tmp_path / "my_state").resolve()


def test_cli_dry_run_and_help_flags() -> None:
    parser = build_parser()
    args = parser.parse_args(["--dry-run", "next"])
    assert args.dry_run is True
    assert args.command == "next"


def test_fullscreen_detector_smoke() -> None:
    result = is_fullscreen_app_active()
    assert isinstance(result, bool)


def test_foreground_window_state_and_send_to_bottom() -> None:
    state = get_foreground_window_state()
    assert set(state.keys()) == {"fullscreen", "maximized_primary", "background_overlay"}
    assert all(isinstance(v, bool) for v in state.values())
    assert state["background_overlay"] == (state["fullscreen"] or state["maximized_primary"])
    assert send_window_to_bottom(0) is False
