"""End-to-end lifecycle test for Aurora (Phase 7)."""

from __future__ import annotations

import json
import random
from pathlib import Path

from aurora.aesthetics import index_analyzer
from aurora.config import AuroraConfig
from aurora.db import AuroraDB
from aurora.engine import AuroraEngine
from aurora.indexer import scan_folders
from aurora.snapshot import JsonFileRegistryStore, sha256_file
from aurora.targets import build_targets
from tests.conftest import FakeBackend, make_test_image


def test_full_aurora_lifecycle_apply_revert_baseline_and_dry_run(tmp_path: Path) -> None:
    walls = tmp_path / "walls"
    wp_initial = make_test_image(tmp_path / "initial.png", bg_rgb=(15, 15, 20), center_rgb=(60, 80, 120))
    wp1 = make_test_image(walls / "cool_ocean.png", bg_rgb=(12, 42, 95), center_rgb=(45, 135, 185))
    wp2 = make_test_image(walls / "warm_sunset.png", bg_rgb=(75, 22, 18), center_rgb=(235, 115, 40))

    wt_settings = tmp_path / "wt_settings.json"
    wt_orig = json.dumps(
        {"profiles": {"defaults": {"colorScheme": "Campbell"}}, "schemes": []},
        indent=2,
    )
    wt_settings.write_text(wt_orig, encoding="utf-8")
    editor_colors = tmp_path / "editor_colors.json"

    cfg = AuroraConfig(folders=[walls], state_dir=tmp_path / "state")
    cfg.rotation.no_repeat_window = 2
    cfg.selection.curated_threshold = 0.25
    cfg.targets.windows_terminal_settings_path = wt_settings
    cfg.targets.editor_colors_path = editor_colors

    backend = FakeBackend(initial_wallpaper=wp_initial)
    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")
    targets = build_targets(cfg)
    events: list[dict] = []

    with AuroraDB(cfg.db_path) as db:
        stats = scan_folders(db, cfg.folders, analyzer=index_analyzer)
        assert stats.added == 2

        engine = AuroraEngine(
            cfg,
            db,
            backend,
            registry_store=reg_store,
            targets=targets,
            on_theme_applied=events.append,
        )

        # Dry-run makes zero mutations
        cfg.dry_run = True
        dry_res = engine.apply_next(rng=random.Random(1), respect_debounce=False, respect_fullscreen=False)
        assert dry_res is not None and dry_res.dry_run is True
        assert backend.get_wallpaper() == wp_initial.resolve()
        assert not editor_colors.exists()
        assert len(events) == 0

        # Real Apply #1
        cfg.dry_run = False
        res1 = engine.apply_next(rng=random.Random(1), respect_debounce=False, respect_fullscreen=False)
        assert res1 is not None and res1.dry_run is False
        assert len(events) == 1
        assert editor_colors.exists()
        assert json.loads(wt_settings.read_text(encoding="utf-8"))["profiles"]["defaults"]["colorScheme"] == "Aurora"
        snap1_wp_hash = sha256_file(backend.get_wallpaper())

        # Real Apply #2
        res2 = engine.apply_next(rng=random.Random(2), respect_debounce=False, respect_fullscreen=False)
        assert res2 is not None and res2.image_id != res1.image_id
        assert len(events) == 2

        # Revert --latest restores Apply #1 state
        rep_latest = engine.snapshots.revert("latest")
        assert rep_latest.verified is True
        assert sha256_file(backend.get_wallpaper()) == snap1_wp_hash

        # Revert --baseline restores original pre-Aurora setup
        rep_base = engine.snapshots.revert("baseline")
        assert rep_base.verified is True
        assert sha256_file(backend.get_wallpaper()) == sha256_file(wp_initial)
        assert wt_settings.read_text(encoding="utf-8") == wt_orig
        assert not editor_colors.exists()
