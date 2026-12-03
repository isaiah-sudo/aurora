"""Incremental mtime-based wallpaper folder indexer."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from aurora.db import AuroraDB

SUPPORTED_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".webp"})

# Optional analyzer callback: path -> (palette_dict, aesthetic_score, aesthetic_details_dict, mood_tags_list)
ImageAnalyzer = Callable[[Path], tuple[dict[str, Any], float, dict[str, Any], list[str]]]


@dataclass
class IndexStats:
    scanned_files: int = 0
    added: int = 0
    updated: int = 0
    skipped_unchanged: int = 0
    marked_missing: int = 0
    errors: int = 0


def scan_folders(
    db: AuroraDB,
    folders: list[Path],
    *,
    analyzer: ImageAnalyzer | None = None,
    force: bool = False,
) -> IndexStats:
    """Walk configured folders and incrementally update the SQLite image index."""
    stats = IndexStats()
    seen_paths: set[str] = set()

    existing_rows = {row["path"]: row for row in db.list_active_images()}

    for folder in folders:
        root = Path(folder)
        if not root.exists():
            continue
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in SUPPORTED_EXTENSIONS:
                continue
            resolved = str(p.resolve())
            seen_paths.add(resolved)
            stats.scanned_files += 1

            try:
                st = p.stat()
            except OSError:
                stats.errors += 1
                continue

            prev = existing_rows.get(resolved)
            needs_analysis = analyzer is not None and (
                prev is None or prev.get("palette_json") is None or prev.get("aesthetic_score") is None
            )
            if (
                not force
                and prev is not None
                and abs(float(prev["mtime"]) - st.st_mtime) < 1e-6
                and int(prev["size_bytes"]) == st.st_size
                and not needs_analysis
            ):
                stats.skipped_unchanged += 1
                continue

            try:
                with Image.open(p) as im:
                    width, height = im.size
            except Exception:
                stats.errors += 1
                continue

            palette_json = None
            aesthetic_score = None
            aesthetic_details_json = None
            mood_tags_json = None

            if analyzer is not None:
                try:
                    pal_dict, score, details, moods = analyzer(p)
                    palette_json = json.dumps(pal_dict)
                    aesthetic_score = float(score)
                    aesthetic_details_json = json.dumps(details)
                    mood_tags_json = json.dumps(moods)
                except Exception:
                    stats.errors += 1
                    continue

            db.upsert_image(
                path=resolved,
                mtime=st.st_mtime,
                size_bytes=st.st_size,
                width=width,
                height=height,
                palette_json=palette_json,
                aesthetic_score=aesthetic_score,
                aesthetic_details_json=aesthetic_details_json,
                mood_tags_json=mood_tags_json,
            )
            if prev is None:
                stats.added += 1
            else:
                stats.updated += 1

    missing_paths = set(existing_rows.keys()) - seen_paths
    if missing_paths:
        stats.marked_missing = db.mark_missing(missing_paths)

    return stats


def index_single_image(
    db: AuroraDB,
    path: Path,
    *,
    analyzer: ImageAnalyzer | None = None,
) -> dict[str, Any]:
    """Index (or return cached metadata for) a single image file on disk."""
    p = Path(path).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Image file not found: {p}")
    if p.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported image extension: {p.suffix}")

    st = p.stat()
    resolved = str(p)
    prev = db.get_image_by_path(resolved)
    needs_analysis = analyzer is not None and (
        prev is None or prev.get("palette_json") is None or prev.get("aesthetic_score") is None
    )
    if (
        prev is not None
        and abs(float(prev["mtime"]) - st.st_mtime) < 1e-6
        and int(prev["size_bytes"]) == st.st_size
        and not needs_analysis
    ):
        if prev.get("missing"):
            img_id = db.upsert_image(
                path=resolved,
                mtime=st.st_mtime,
                size_bytes=st.st_size,
                width=int(prev["width"]),
                height=int(prev["height"]),
            )
            return db.get_image_by_id(img_id) or prev
        return prev

    with Image.open(p) as im:
        width, height = im.size

    palette_json: str | None = None
    aesthetic_score: float | None = None
    aesthetic_details_json: str | None = None
    mood_tags_json: str | None = None

    if analyzer is not None:
        pal, score, details, moods = analyzer(p)
        palette_json = json.dumps(pal)
        aesthetic_score = float(score)
        aesthetic_details_json = json.dumps(details)
        mood_tags_json = json.dumps(moods)

    img_id = db.upsert_image(
        path=resolved,
        mtime=st.st_mtime,
        size_bytes=st.st_size,
        width=width,
        height=height,
        palette_json=palette_json,
        aesthetic_score=aesthetic_score,
        aesthetic_details_json=aesthetic_details_json,
        mood_tags_json=mood_tags_json,
    )
    row = db.get_image_by_id(img_id)
    if row is None:
        raise RuntimeError(f"Failed to load indexed image {img_id}")
    return row
