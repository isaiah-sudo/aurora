"""Aurora orchestration engine with pre-commit contrast assertions and abort-to-previous safety."""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from aurora.backends.base import DesktopBackend
from aurora.config import AuroraConfig
from aurora.db import AuroraDB, utcnow_iso
from aurora.palette import Palette, extract_palette
from aurora.safety import ContrastAssertionError, Debouncer, assert_palette_contrast, is_fullscreen_app_active
from aurora.selector import select_next_image
from aurora.snapshot import RegistryStore, SnapshotManager, atomic_write_text


@dataclass
class ApplyResult:
    image_id: int
    image_path: Path
    palette: Palette
    snapshot_id: str | None
    dry_run: bool


class AuroraEngine:
    """Coordinates selection, palette validation, snapshots, targets, and abort-on-failure revert."""

    def __init__(
        self,
        cfg: AuroraConfig,
        db: AuroraDB,
        backend: DesktopBackend,
        *,
        registry_store: RegistryStore | None = None,
        targets: list[Any] | None = None,
        on_theme_applied: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.backend = backend
        self.snapshots = SnapshotManager(cfg.state_dir, backend, registry_store=registry_store)
        self.targets = targets or []
        self._explicit_targets = targets is not None
        self.debouncer = Debouncer(cfg.state_dir, cfg.rotation.debounce_seconds)
        self.on_theme_applied = on_theme_applied
        if not cfg.dry_run and backend.supports("wallpaper"):
            self.snapshots.ensure_baseline(self.baseline_target_files())

    def target_files(self) -> list[Path]:
        files: list[Path] = []
        for t in self.targets:
            files.extend(t.target_files())
        return files

    def baseline_target_files(self) -> list[Path]:
        if self._explicit_targets:
            return self.target_files()
        from aurora.targets import all_target_files

        return all_target_files(self.cfg)

    def current_theme_path(self) -> Path:
        return self.cfg.state_dir / "current_theme.json"

    def pending_candidate_path(self) -> Path:
        return self.cfg.state_dir / "pending_candidate.json"

    def _load_or_extract_palette(self, row: dict[str, Any]) -> Palette:
        raw = row.get("palette_json")
        if raw:
            try:
                return Palette.from_dict(json.loads(raw))
            except Exception:
                pass
        return extract_palette(Path(row["path"]))

    def prepare_candidate(
        self,
        *,
        mode: str | None = None,
        rng: random.Random | None = None,
        now: datetime | None = None,
        extra_exclude_ids: set[int] | None = None,
    ) -> dict[str, Any] | None:
        """Pick next candidate and persist its palette preview for tray/overlay inspection."""
        picked = select_next_image(
            self.db,
            self.cfg,
            mode=mode,
            rng=rng,
            now=now,
            extra_exclude_ids=extra_exclude_ids,
        )
        if picked is None:
            return None
        palette = self._load_or_extract_palette(picked)
        moods = json.loads(picked["mood_tags_json"]) if picked.get("mood_tags_json") else []
        candidate = {
            "image_id": int(picked["id"]),
            "path": picked["path"],
            "palette": palette.to_dict(),
            "aesthetic_score": picked.get("aesthetic_score"),
            "mood_tags": moods,
            "mode": mode or self.cfg.selection.mode,
            "prepared_at": utcnow_iso(),
        }
        atomic_write_text(self.pending_candidate_path(), json.dumps(candidate, indent=2))
        return candidate

    def veto_candidate(self) -> dict[str, Any] | None:
        """Mark the pending candidate vetoed in history and prepare a new candidate."""
        p = self.pending_candidate_path()
        vetoed_id: int | None = None
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            vetoed_id = int(data["image_id"])
            self.db.record_history(
                image_id=vetoed_id,
                snapshot_id=None,
                mode=data.get("mode", self.cfg.selection.mode),
                vetoed=True,
            )
            p.unlink(missing_ok=True)
        return self.prepare_candidate(extra_exclude_ids={vetoed_id} if vetoed_id else None)

    def apply_image(
        self,
        row: dict[str, Any],
        *,
        palette: Palette | None = None,
        mode: str | None = None,
        respect_fullscreen: bool = True,
        respect_debounce: bool = True,
    ) -> ApplyResult | None:
        """Validate palette, snapshot state, apply wallpaper & targets; abort to previous on failure."""
        if respect_fullscreen and self.cfg.rotation.skip_fullscreen and is_fullscreen_app_active():
            return None
        if respect_debounce and not self.debouncer.check_and_record():
            return None

        pal = palette or self._load_or_extract_palette(row)
        # Pre-commit contrast & clamping assertion
        assert_palette_contrast(pal)

        if self.cfg.dry_run:
            return ApplyResult(
                image_id=int(row["id"]),
                image_path=Path(row["path"]),
                palette=pal,
                snapshot_id=None,
                dry_run=True,
            )

        tfiles = self.target_files()
        self.snapshots.ensure_baseline(tfiles)
        snap_dir = self.snapshots.capture_snapshot(tfiles, label=f"img_{row['id']}")

        try:
            self.backend.set_wallpaper(Path(row["path"]))
            for target in self.targets:
                target.apply(pal, self.backend)
            self.backend.broadcast_setting_change()
        except Exception as exc:
            # Abort-to-previous on any failure during commit
            try:
                self.snapshots.revert(snap_dir.name)
            except Exception as rev_exc:
                raise RuntimeError(f"Apply failed ({exc}) AND abort-revert failed ({rev_exc})") from exc
            raise

        eff_mode = mode or self.cfg.selection.mode
        self.db.record_history(image_id=int(row["id"]), snapshot_id=snap_dir.name, mode=eff_mode)
        self.db.set_kv("current_image_id", str(row["id"]))
        self.db.set_kv("current_snapshot_id", snap_dir.name)
        self.db.set_kv("paused", "0")

        moods = json.loads(row["mood_tags_json"]) if row.get("mood_tags_json") else []
        theme_payload = {
            "image_id": int(row["id"]),
            "path": row["path"],
            "palette": pal.to_dict(),
            "aesthetic_score": row.get("aesthetic_score"),
            "mood_tags": moods,
            "snapshot_id": snap_dir.name,
            "applied_at": utcnow_iso(),
        }
        atomic_write_text(self.current_theme_path(), json.dumps(theme_payload, indent=2))
        self.pending_candidate_path().unlink(missing_ok=True)
        if self.on_theme_applied is not None:
            self.on_theme_applied(theme_payload)

        return ApplyResult(
            image_id=int(row["id"]),
            image_path=Path(row["path"]),
            palette=pal,
            snapshot_id=snap_dir.name,
            dry_run=False,
        )

    def apply_next(
        self,
        *,
        mode: str | None = None,
        rng: random.Random | None = None,
        now: datetime | None = None,
        respect_fullscreen: bool = True,
        respect_debounce: bool = True,
    ) -> ApplyResult | None:
        p = self.pending_candidate_path()
        if p.exists():
            cand = json.loads(p.read_text(encoding="utf-8"))
            row = self.db.get_image_by_id(int(cand["image_id"]))
            if row and not row.get("missing"):
                pal = Palette.from_dict(cand["palette"])
                return self.apply_image(
                    row,
                    palette=pal,
                    mode=mode or cand.get("mode"),
                    respect_fullscreen=respect_fullscreen,
                    respect_debounce=respect_debounce,
                )

        picked = select_next_image(self.db, self.cfg, mode=mode, rng=rng, now=now)
        if picked is None:
            return None
        return self.apply_image(
            picked,
            mode=mode,
            respect_fullscreen=respect_fullscreen,
            respect_debounce=respect_debounce,
        )
