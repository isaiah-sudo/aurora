"""Tests for first-run config bootstrap, LauncherController, and Aurora.bat launcher."""

from __future__ import annotations

import subprocess
from pathlib import Path

from aurora.config import ensure_default_config, load_config, save_folders_to_config
from aurora.launcher import LauncherController
from aurora.snapshot import JsonFileRegistryStore
from tests.conftest import FakeBackend, make_test_image


def test_ensure_default_config_and_save_folders(tmp_path: Path) -> None:
    walls = tmp_path / "walls"
    make_test_image(walls / "a.png", bg_rgb=(20, 40, 80), center_rgb=(200, 120, 40))

    cfg_path = tmp_path / "config.toml"
    created = ensure_default_config(cfg_path, starter_folders=[walls])
    assert created == cfg_path.resolve()
    assert cfg_path.exists()

    # Calling again does not overwrite existing content
    cfg_path.write_text(cfg_path.read_text(encoding="utf-8") + "\n# keep-me\n", encoding="utf-8")
    ensure_default_config(cfg_path, starter_folders=[tmp_path / "other"])
    assert "# keep-me" in cfg_path.read_text(encoding="utf-8")

    # Round-trip save_folders_to_config
    extra = tmp_path / "more_walls"
    extra.mkdir()
    save_folders_to_config(cfg_path, [walls, extra])
    loaded = load_config(cfg_path)
    assert loaded.folders == [walls.resolve(), extra.resolve()]


def test_launcher_controller_index_preview_veto_and_dry_run(tmp_path: Path) -> None:
    walls1 = tmp_path / "walls1"
    walls2 = tmp_path / "walls2"
    make_test_image(walls1 / "w1.png", bg_rgb=(15, 45, 95), center_rgb=(45, 140, 195))
    make_test_image(walls2 / "w2.png", bg_rgb=(75, 25, 20), center_rgb=(235, 125, 35))

    cfg_path = tmp_path / "config.toml"
    ensure_default_config(cfg_path, starter_folders=[walls1])

    wp_orig = make_test_image(tmp_path / "orig.png", bg_rgb=(10, 10, 10))
    backend = FakeBackend(initial_wallpaper=wp_orig)
    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")

    ctrl = LauncherController(cfg_path, backend=backend, registry_store=reg_store)
    # Baseline is captured immediately on init before any index/apply
    assert ctrl.get_status()["has_baseline"] is True
    stats = ctrl.reindex()
    assert stats.added == 1

    # Add second folder via controller
    stats2 = ctrl.add_folder(walls2)
    assert stats2.added == 1
    status = ctrl.get_status()
    assert status["image_count"] == 2

    # Prepare & veto candidate
    c1 = ctrl.prepare_candidate()
    assert c1 is not None
    c2 = ctrl.veto_candidate()
    assert c2 is not None
    assert c2["image_id"] != c1["image_id"]

    # Dry-run apply does not change backend wallpaper
    res = ctrl.apply_next(dry_run=True)
    assert res is not None and res.dry_run is True
    assert backend.get_wallpaper() == wp_orig.resolve()


def test_aurora_bat_help_and_status(tmp_path: Path) -> None:
    bat = Path(__file__).resolve().parent.parent / "Aurora.bat"
    assert bat.exists()

    res_help = subprocess.run(["cmd.exe", "/c", str(bat), "--help"], capture_output=True, text=True, check=False)
    assert res_help.returncode == 0
    assert "start" in res_help.stdout
    assert "panel" in res_help.stdout

    cfg_path = tmp_path / "config.toml"
    ensure_default_config(cfg_path, starter_folders=[tmp_path / "empty_walls"])
    res_status = subprocess.run(
        ["cmd.exe", "/c", str(bat), "--config", str(cfg_path), "status"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_status.returncode == 0
    assert "Images: 0" in res_status.stdout


def test_revert_works_while_daemon_lock_held_and_pauses_rotation(tmp_path: Path) -> None:
    from aurora.db import AuroraDB
    from aurora.safety import FileLock

    walls = tmp_path / "walls"
    make_test_image(walls / "w1.png", bg_rgb=(20, 60, 120), center_rgb=(220, 130, 40))
    wp_orig = make_test_image(tmp_path / "orig.png", bg_rgb=(10, 10, 10))
    cfg_path = tmp_path / "config.toml"
    ensure_default_config(cfg_path, starter_folders=[walls])

    backend = FakeBackend(initial_wallpaper=wp_orig)
    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")
    ctrl = LauncherController(cfg_path, backend=backend, registry_store=reg_store)
    ctrl.reindex()

    # Hold daemon.lock (simulating running tray/widgets daemon)
    with FileLock(ctrl.cfg.daemon_lockfile_path):
        ctrl.apply_next(dry_run=False)
        assert backend.get_wallpaper() != wp_orig.resolve()

        # Revert to baseline succeeds even while daemon.lock is held and pauses rotation
        rep = ctrl.revert("baseline")
        assert rep.verified is True
        assert backend.get_wallpaper() == wp_orig.resolve()
        with AuroraDB(ctrl.cfg.db_path) as db:
            assert db.get_kv("paused") == "1"

    rev_bat = Path(__file__).resolve().parent.parent / "Revert-Aurora.bat"
    assert rev_bat.exists()
    res_rev_help = subprocess.run(["cmd.exe", "/c", str(rev_bat), "--help"], capture_output=True, text=True, check=False)
    assert res_rev_help.returncode == 0


def test_find_electron_binary_prefers_direct_exe() -> None:
    from aurora.config import find_electron_binary

    ebin = find_electron_binary()
    assert ebin is not None
    assert ebin.name.lower() == "electron.exe"
    assert ebin.exists()


def test_prune_default_wallpaper_fallback_keeps_user_folders(tmp_path: Path) -> None:
    from aurora.config import prune_default_wallpaper_fallback

    user_dir = tmp_path / "my_walls"
    make_test_image(user_dir / "pic.png", bg_rgb=(10, 40, 90))
    win_default = Path(r"C:\Windows\Web\Wallpaper")
    pruned = prune_default_wallpaper_fallback([win_default, user_dir])
    assert pruned == [user_dir.resolve()]


