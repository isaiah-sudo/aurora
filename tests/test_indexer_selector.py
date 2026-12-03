"""Tests for Phase 2 SQLite indexer and weighted selector."""

from __future__ import annotations

import os
import random
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aurora.config import AuroraConfig
from aurora.db import AuroraDB
from aurora.indexer import scan_folders
from aurora.selector import select_next_image
from tests.conftest import make_test_image


def test_indexer_mtime_incremental_and_missing(tmp_path: Path) -> None:
    walls = tmp_path / "walls"
    img1 = make_test_image(walls / "a.png")
    img2 = make_test_image(walls / "sub" / "b.png")
    (walls / "notes.txt").write_text("ignore", encoding="utf-8")

    with AuroraDB(tmp_path / "aurora.db") as db:
        s1 = scan_folders(db, [walls])
        assert s1.scanned_files == 2
        assert s1.added == 2
        assert s1.skipped_unchanged == 0

        # Second scan with no changes skips both
        s2 = scan_folders(db, [walls])
        assert s2.scanned_files == 2
        assert s2.added == 0
        assert s2.skipped_unchanged == 2

        # Modify img1 mtime & size
        make_test_image(img1, width=160, height=100, center_rgb=(10, 200, 30))
        os.utime(img1, (img1.stat().st_atime, img1.stat().st_mtime + 5.0))
        s3 = scan_folders(db, [walls])
        assert s3.updated == 1
        assert s3.skipped_unchanged == 1

        # Remove img2
        img2.unlink()
        s4 = scan_folders(db, [walls])
        assert s4.marked_missing == 1
        active = db.list_active_images()
        assert len(active) == 1
        assert Path(active[0]["path"]) == img1.resolve()


def test_selector_no_repeat_window(tmp_path: Path) -> None:
    walls = tmp_path / "walls"
    for i in range(5):
        make_test_image(walls / f"w{i}.png")

    cfg = AuroraConfig(folders=[walls], state_dir=tmp_path / "state")
    cfg.rotation.no_repeat_window = 3
    cfg.selection.mode = "random"

    with AuroraDB(cfg.db_path) as db:
        scan_folders(db, cfg.folders)
        rng = random.Random(42)
        seen: list[int] = []
        for _ in range(12):
            pick = select_next_image(db, cfg, rng=rng)
            assert pick is not None
            pid = int(pick["id"])
            assert pid not in seen[-3:]
            seen.append(pid)
            db.record_history(image_id=pid, snapshot_id=None, mode="random")


def test_selector_weighted_preferences(tmp_path: Path) -> None:
    walls = tmp_path / "walls"
    p_fav = make_test_image(walls / "fav.png")
    p_norm = make_test_image(walls / "norm.png")
    p_recent_shown = make_test_image(walls / "recent_shown.png")

    cfg = AuroraConfig(folders=[walls], state_dir=tmp_path / "state")
    cfg.rotation.no_repeat_window = 0
    cfg.selection.mode = "curated"
    cfg.moods.time_of_day_enabled = False

    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    old_iso = (now - timedelta(days=45)).isoformat()
    just_shown_iso = (now - timedelta(minutes=5)).isoformat()

    with AuroraDB(cfg.db_path) as db:
        scan_folders(db, cfg.folders)
        r_fav = db.get_image_by_path(p_fav.resolve())
        r_norm = db.get_image_by_path(p_norm.resolve())
        r_shown = db.get_image_by_path(p_recent_shown.resolve())
        assert r_fav and r_norm and r_shown

        db.set_favorite(int(r_fav["id"]), True)
        # Age all added_at beyond recent_days so only favorite & unseen differ
        db.conn.execute("UPDATE images SET added_at = ?", (old_iso,))
        db.conn.execute("UPDATE images SET last_shown_at = ? WHERE id = ?", (just_shown_iso, r_shown["id"]))
        db.conn.commit()

        rng = random.Random(123)
        counts: Counter[int] = Counter()
        for _ in range(600):
            pick = select_next_image(db, cfg, rng=rng, now=now)
            assert pick is not None
            counts[int(pick["id"])] += 1

        assert counts[int(r_fav["id"])] > counts[int(r_norm["id"])]
        assert counts[int(r_norm["id"])] > counts[int(r_shown["id"])]
