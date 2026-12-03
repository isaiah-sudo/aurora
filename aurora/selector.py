"""Weighted wallpaper selection with no-repeat window, curated aesthetic bias, and mood/time-of-day weights."""

from __future__ import annotations

import json
import random
from datetime import datetime, timezone
from typing import Any

from aurora.config import AuroraConfig
from aurora.db import AuroraDB


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def time_of_day_mood_multiplier(mood_tags: list[str], now: datetime) -> float:
    """Apply time-of-day mood preference: cooler/calmer in evening & night, brighter/vivid in daytime."""
    hour = now.hour
    tags = set(mood_tags)
    mult = 1.0
    if 18 <= hour <= 23 or 0 <= hour <= 5:
        if "cool-calm" in tags:
            mult *= 1.45
        if "muted-soft" in tags:
            mult *= 1.25
        if "warm-vivid" in tags:
            mult *= 0.75
    elif 8 <= hour <= 16:
        if "warm-vivid" in tags:
            mult *= 1.25
        if "cool-calm" in tags:
            mult *= 1.0
    return mult


def compute_image_weight(
    row: dict[str, Any],
    cfg: AuroraConfig,
    *,
    now: datetime | None = None,
    mode: str | None = None,
) -> float:
    """Compute selection weight for an image row."""
    effective_mode = mode or cfg.selection.mode
    if effective_mode == "random":
        return 1.0

    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)

    weight = 1.0

    if row.get("favorite"):
        weight *= cfg.selection.favorite_weight

    added_dt = _parse_iso(row.get("added_at"))
    if added_dt is not None:
        age_days = max(0.0, (current_time - added_dt).total_seconds() / 86400.0)
        if age_days <= cfg.selection.recent_days:
            weight *= cfg.selection.recent_weight

    last_shown_dt = _parse_iso(row.get("last_shown_at"))
    if last_shown_dt is None:
        weight *= cfg.selection.long_unseen_max_weight
    else:
        unseen_days = max(0.0, (current_time - last_shown_dt).total_seconds() / 86400.0)
        frac = min(1.0, unseen_days / float(cfg.selection.long_unseen_days))
        weight *= 1.0 + frac * (cfg.selection.long_unseen_max_weight - 1.0)

    score = row.get("aesthetic_score")
    if score is not None:
        # Scale up higher-scoring aesthetic images smoothly (0.5x to 2.0x)
        weight *= 0.5 + 1.5 * max(0.0, min(1.0, float(score)))

    mood_raw = row.get("mood_tags_json")
    if mood_raw:
        try:
            moods = json.loads(mood_raw)
        except json.JSONDecodeError:
            moods = []
        if isinstance(moods, list) and moods:
            for tag in moods:
                pref = cfg.moods.preferred.get(tag)
                if pref is not None:
                    weight *= max(0.1, float(pref))
            if cfg.moods.time_of_day_enabled:
                weight *= time_of_day_mood_multiplier(moods, current_time)

    return max(0.001, weight)


def select_next_image(
    db: AuroraDB,
    cfg: AuroraConfig,
    *,
    mode: str | None = None,
    rng: random.Random | None = None,
    now: datetime | None = None,
    extra_exclude_ids: set[int] | None = None,
) -> dict[str, Any] | None:
    """Pick the next image respecting no-repeat window, curated threshold, and weights."""
    images = db.list_active_images()
    if not images:
        return None

    effective_mode = mode or cfg.selection.mode
    candidates = images

    if effective_mode == "curated":
        scored = [
            r for r in images
            if r.get("aesthetic_score") is None or float(r["aesthetic_score"]) >= cfg.selection.curated_threshold
        ]
        if scored:
            candidates = scored

    exclude_ids = set(db.recent_history_image_ids(cfg.rotation.no_repeat_window))
    if extra_exclude_ids:
        exclude_ids |= extra_exclude_ids

    filtered = [r for r in candidates if int(r["id"]) not in exclude_ids]
    if not filtered:
        # Graceful relaxation if library is smaller than no_repeat_window
        filtered = candidates

    chooser = rng or random.Random()
    if effective_mode == "random":
        return chooser.choice(filtered)

    weights = [compute_image_weight(r, cfg, now=now, mode=effective_mode) for r in filtered]
    return chooser.choices(filtered, weights=weights, k=1)[0]
