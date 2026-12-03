"""Tests for Phase 4 aesthetic scoring, mood tagging, curated vs random, time-of-day, and veto."""

from __future__ import annotations

import json
import random
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PIL import Image

from aurora.aesthetics import analyze_image, index_analyzer
from aurora.config import AuroraConfig
from aurora.db import AuroraDB
from aurora.engine import AuroraEngine
from aurora.hotkey import MOD_ALT, MOD_CONTROL, parse_hotkey
from aurora.indexer import scan_folders
from aurora.selector import select_next_image
from aurora.snapshot import JsonFileRegistryStore
from tests.conftest import FakeBackend, make_test_image


def _make_rich_complementary_image(path: Path) -> Path:
    """Create a high-detail centered complementary blue+orange artwork."""
    w, h = 160, 120
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    # Deep navy gradient background
    y_idx = np.linspace(0, 1, h)[:, None]
    arr[:, :, 0] = (15 + 20 * y_idx).astype(np.uint8)
    arr[:, :, 1] = (35 + 40 * y_idx).astype(np.uint8)
    arr[:, :, 2] = (90 + 70 * y_idx).astype(np.uint8)
    # Crisp centered complementary warm-orange geometric motif with fine stripes
    for y in range(25, 95):
        for x in range(40, 120):
            if (x + y) % 4 == 0:
                arr[y, x] = (240, 145, 40)
            else:
                arr[y, x] = (200, 95, 25)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


def _make_monochrome_flat_image(path: Path) -> Path:
    arr = np.full((120, 160, 3), 120, dtype=np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


def _make_muddy_image(path: Path) -> Path:
    rng = np.random.default_rng(7)
    # Low-chroma murky brown-gray noise
    base = np.full((120, 160, 3), [78, 70, 58], dtype=np.int16)
    noise = rng.integers(-6, 7, size=(120, 160, 3))
    arr = np.clip(base + noise, 0, 255).astype(np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGB").save(path, format="PNG")
    return path


def test_aesthetic_scoring_favors_rich_centered_over_monochrome_and_muddy(tmp_path: Path) -> None:
    rich_p = _make_rich_complementary_image(tmp_path / "rich.png")
    mono_p = _make_monochrome_flat_image(tmp_path / "mono.png")
    muddy_p = _make_muddy_image(tmp_path / "muddy.png")

    _, rich_rep = analyze_image(rich_p)
    _, mono_rep = analyze_image(mono_p)
    _, muddy_rep = analyze_image(muddy_p)

    assert rich_rep.score > 0.55
    assert rich_rep.harmony_score > 0.65
    assert mono_rep.monochrome_penalty > 0.0
    assert muddy_rep.muddy_penalty > 0.0
    assert rich_rep.score > muddy_rep.score + 0.25
    assert rich_rep.score > mono_rep.score + 0.35


def test_mood_tags_and_index_time_precomputation(tmp_path: Path) -> None:
    walls = tmp_path / "walls"
    cool_p = make_test_image(walls / "cool.png", bg_rgb=(20, 60, 120), center_rgb=(45, 115, 165))
    warm_p = make_test_image(walls / "warm.png", bg_rgb=(90, 25, 15), center_rgb=(245, 110, 30))

    cfg = AuroraConfig(folders=[walls], state_dir=tmp_path / "state")
    with AuroraDB(cfg.db_path) as db:
        stats = scan_folders(db, cfg.folders, analyzer=index_analyzer)
        assert stats.added == 2
        r_cool = db.get_image_by_path(cool_p.resolve())
        r_warm = db.get_image_by_path(warm_p.resolve())
        assert r_cool and r_warm
        assert r_cool["palette_json"] is not None
        assert r_cool["aesthetic_score"] is not None
        assert "cool-calm" in json.loads(r_cool["mood_tags_json"])
        assert "warm-vivid" in json.loads(r_warm["mood_tags_json"])


def test_curated_vs_random_and_evening_time_of_day_bias(tmp_path: Path) -> None:
    walls = tmp_path / "walls"
    rich_cool = make_test_image(walls / "cool.png", bg_rgb=(15, 50, 110), center_rgb=(40, 120, 175))
    rich_warm = make_test_image(walls / "warm.png", bg_rgb=(80, 20, 15), center_rgb=(240, 120, 30))
    ugly_mono = _make_monochrome_flat_image(walls / "ugly.png")

    cfg = AuroraConfig(folders=[walls], state_dir=tmp_path / "state")
    cfg.rotation.no_repeat_window = 0
    cfg.selection.curated_threshold = 0.35

    with AuroraDB(cfg.db_path) as db:
        scan_folders(db, cfg.folders, analyzer=index_analyzer)
        r_cool = db.get_image_by_path(rich_cool.resolve())
        r_warm = db.get_image_by_path(rich_warm.resolve())
        r_ugly = db.get_image_by_path(ugly_mono.resolve())
        assert r_cool and r_warm and r_ugly

        # Force equal scores on cool and warm so evening bias is isolated
        db.conn.execute("UPDATE images SET aesthetic_score = 0.80 WHERE id IN (?, ?)", (r_cool["id"], r_warm["id"]))
        db.conn.execute("UPDATE images SET aesthetic_score = 0.10 WHERE id = ?", (r_ugly["id"],))
        db.conn.commit()

        rng = random.Random(99)
        evening = datetime(2026, 6, 1, 21, 0, tzinfo=timezone.utc)
        curated_counts: Counter[int] = Counter()
        for _ in range(300):
            pick = select_next_image(db, cfg, mode="curated", rng=rng, now=evening)
            assert pick is not None
            curated_counts[int(pick["id"])] += 1

        # Curated excludes ugly_mono completely and evening boosts cool-calm over warm-vivid
        assert curated_counts[int(r_ugly["id"])] == 0
        assert curated_counts[int(r_cool["id"])] > curated_counts[int(r_warm["id"])]

        # Raw random still picks ugly_mono
        random_counts: Counter[int] = Counter()
        for _ in range(150):
            pick = select_next_image(db, cfg, mode="random", rng=rng)
            assert pick is not None
            random_counts[int(pick["id"])] += 1
        assert random_counts[int(r_ugly["id"])] > 0


def test_candidate_prepare_and_veto_excludes_vetoed_image(tmp_path: Path) -> None:
    walls = tmp_path / "walls"
    make_test_image(walls / "a.png", bg_rgb=(20, 60, 120), center_rgb=(45, 115, 175))
    make_test_image(walls / "b.png", bg_rgb=(25, 70, 130), center_rgb=(60, 140, 190))

    cfg = AuroraConfig(folders=[walls], state_dir=tmp_path / "state")
    cfg.selection.mode = "random"
    cfg.rotation.no_repeat_window = 5
    backend = FakeBackend()
    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")

    with AuroraDB(cfg.db_path) as db:
        scan_folders(db, cfg.folders, analyzer=index_analyzer)
        engine = AuroraEngine(cfg, db, backend, registry_store=reg_store)
        c1 = engine.prepare_candidate(rng=random.Random(1))
        assert c1 is not None
        c2 = engine.veto_candidate()
        assert c2 is not None
        assert c2["image_id"] != c1["image_id"]


def test_hotkey_parser() -> None:
    mods, vk = parse_hotkey("ctrl+alt+right")
    assert mods & MOD_CONTROL
    assert mods & MOD_ALT
    assert vk == 0x27
