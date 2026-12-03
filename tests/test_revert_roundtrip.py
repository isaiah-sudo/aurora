"""Tests for Phase 2 crash-safe snapshot capture, verified revert, and backend smoke checks."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from aurora.backends.macos import MacOSBackend
from aurora.backends.windows import WindowsBackend
from aurora.snapshot import (
    JsonFileRegistryStore,
    RevertVerificationError,
    SnapshotManager,
    sha256_file,
)
from tests.conftest import FakeBackend, make_test_image


def test_snapshot_and_revert_latest_roundtrip(tmp_path: Path) -> None:
    wp_orig = make_test_image(tmp_path / "orig_wp.png", bg_rgb=(10, 20, 30))
    wp_new = make_test_image(tmp_path / "new_wp.png", bg_rgb=(200, 50, 60))
    orig_hash = sha256_file(wp_orig)

    target_existing = tmp_path / "targets" / "terminal.json"
    target_existing.parent.mkdir(parents=True, exist_ok=True)
    target_existing.write_text('{"scheme": "Original"}', encoding="utf-8")
    target_new = tmp_path / "targets" / "colors.json"  # did not exist initially

    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")
    backend = FakeBackend(initial_wallpaper=wp_orig)
    mgr = SnapshotManager(tmp_path / "state", backend, reg_store)

    targets = [target_existing, target_new]
    baseline_dir = mgr.ensure_baseline(targets)
    assert (baseline_dir / "manifest.json").exists()
    assert (baseline_dir / "registry" / "dwm_colorization.reg").exists()

    snap_dir = mgr.capture_snapshot(targets, label="before_apply_1")
    assert snap_dir.name != "baseline"

    # Simulate applying a new wallpaper, mutating files, mutating registry, AND deleting original wallpaper file
    backend.set_wallpaper(wp_new)
    target_existing.write_text('{"scheme": "Aurora"}', encoding="utf-8")
    target_new.write_text('{"editor.background": "#111111"}', encoding="utf-8")
    reg_state = reg_store.read_tracked()
    reg_state[r"HKEY_CURRENT_USER\Software\Microsoft\Windows\DWM"]["AccentColor"] = {
        "type": "DWORD",
        "value": 0xFF112233,
    }
    reg_store.write_tracked(reg_state)
    wp_orig.unlink()  # proves snapshot copied the wallpaper rather than referencing it!

    # Simulate crash recovery: brand-new SnapshotManager instance with zero in-memory state
    fresh_mgr = SnapshotManager(tmp_path / "state", backend, reg_store)
    report = fresh_mgr.revert("latest")

    assert report.verified is True
    assert report.restored_files == 1
    assert report.deleted_files == 1
    assert report.restored_wallpapers == 1
    assert backend.broadcast_count == 1
    assert target_existing.read_text(encoding="utf-8") == '{"scheme": "Original"}'
    assert not target_new.exists()
    restored_wp = backend.get_wallpaper()
    assert restored_wp is not None and restored_wp.exists()
    assert sha256_file(restored_wp) == orig_hash
    assert reg_store.read_tracked()[r"HKEY_CURRENT_USER\Software\Microsoft\Windows\DWM"]["AccentColor"] is None


def test_baseline_never_overwritten_and_restores_across_multiple_applies(tmp_path: Path) -> None:
    wp0 = make_test_image(tmp_path / "wp0.png", bg_rgb=(1, 2, 3))
    wp1 = make_test_image(tmp_path / "wp1.png", bg_rgb=(10, 20, 30))
    wp2 = make_test_image(tmp_path / "wp2.png", bg_rgb=(100, 120, 140))
    wp0_hash = sha256_file(wp0)

    cfg_file = tmp_path / "colors.json"
    cfg_file.write_text("baseline-content", encoding="utf-8")

    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")
    backend = FakeBackend(initial_wallpaper=wp0)
    mgr = SnapshotManager(tmp_path / "state", backend, reg_store)

    mgr.ensure_baseline([cfg_file])

    # Apply #1
    mgr.capture_snapshot([cfg_file], label="s1")
    backend.set_wallpaper(wp1)
    cfg_file.write_text("theme-1", encoding="utf-8")
    # Calling ensure_baseline again must NOT overwrite baseline
    mgr.ensure_baseline([cfg_file])

    # Apply #2
    mgr.capture_snapshot([cfg_file], label="s2")
    backend.set_wallpaper(wp2)
    cfg_file.write_text("theme-2", encoding="utf-8")

    report = mgr.revert("baseline")
    assert report.verified is True
    assert cfg_file.read_text(encoding="utf-8") == "baseline-content"
    assert sha256_file(backend.get_wallpaper()) == wp0_hash


def test_revert_fails_loudly_on_verification_mismatch(tmp_path: Path) -> None:
    wp0 = make_test_image(tmp_path / "wp0.png", bg_rgb=(5, 5, 5))
    wp1 = make_test_image(tmp_path / "wp1.png", bg_rgb=(50, 50, 50))
    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")
    backend = FakeBackend(initial_wallpaper=wp0)
    mgr = SnapshotManager(tmp_path / "state", backend, reg_store)

    mgr.capture_snapshot([], label="s1")
    backend.set_wallpaper(wp1)
    # Force backend to return None on get_wallpaper so verification detects mismatch
    backend.fail_on_get_wallpaper = True

    with pytest.raises(RevertVerificationError) as exc_info:
        mgr.revert("latest")
    assert "Wallpaper missing" in str(exc_info.value)


def test_macos_backend_stub() -> None:
    mac = MacOSBackend()
    assert mac.supports("wallpaper") is False
    assert mac.supports("accent") is False
    with pytest.raises(NotImplementedError):
        mac.set_wallpaper(Path("x.png"))
    with pytest.raises(NotImplementedError):
        mac.set_theme_mode("dark")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows COM smoke test only on win32")
def test_windows_backend_readonly_com_smoke() -> None:
    wb = WindowsBackend()
    assert wb.supports("wallpaper") is True
    assert wb.supports("per_monitor_wallpaper") is True
    monitors = wb.get_monitors()
    assert isinstance(monitors, list)
    # Read-only query must not crash
    _ = wb.get_wallpaper(None)


def test_revert_latest_falls_back_to_baseline_and_integrity_check(tmp_path: Path) -> None:
    wp0 = make_test_image(tmp_path / "wp0.png", bg_rgb=(12, 24, 36))
    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")
    backend = FakeBackend(initial_wallpaper=wp0)
    mgr = SnapshotManager(tmp_path / "state", backend, reg_store)

    base = mgr.ensure_baseline([])
    assert mgr.verify_snapshot_integrity(base) == []

    # Even with zero apply snapshots, revert("latest") resolves to baseline
    rep = mgr.revert("latest")
    assert rep.snapshot_id == "baseline"
    assert rep.verified is True
    # Original path is intact, so backend receives original path directly
    assert backend.get_wallpaper() == wp0.resolve()

    # Corrupting a snapshot file is caught by verify_snapshot_integrity
    copied_wp = list((base / "wallpaper").iterdir())[0]
    copied_wp.unlink()
    issues = mgr.verify_snapshot_integrity(base)
    assert len(issues) == 1

