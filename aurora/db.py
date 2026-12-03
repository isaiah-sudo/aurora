"""SQLite persistence layer for Aurora."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    mtime REAL NOT NULL,
    size_bytes INTEGER NOT NULL,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL,
    last_shown_at TEXT NULL,
    show_count INTEGER NOT NULL DEFAULT 0,
    favorite INTEGER NOT NULL DEFAULT 0,
    palette_json TEXT NULL,
    aesthetic_score REAL NULL,
    aesthetic_details_json TEXT NULL,
    mood_tags_json TEXT NULL,
    missing INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_images_missing ON images(missing);
CREATE INDEX IF NOT EXISTS idx_images_score ON images(aesthetic_score);

CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
    applied_at TEXT NOT NULL,
    snapshot_id TEXT NULL,
    mode TEXT NOT NULL DEFAULT 'curated',
    vetoed INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_history_applied ON history(id DESC);

CREATE TABLE IF NOT EXISTS kv_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class AuroraDB:
    """Thin SQLite wrapper for image index, rotation history, and persisted state."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> AuroraDB:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def get_image_by_path(self, path: str | Path) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM images WHERE path = ?", (str(path),)).fetchone()
        return dict(row) if row else None

    def get_image_by_id(self, image_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM images WHERE id = ?", (image_id,)).fetchone()
        return dict(row) if row else None

    def list_active_images(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM images WHERE missing = 0 ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def upsert_image(
        self,
        *,
        path: str,
        mtime: float,
        size_bytes: int,
        width: int,
        height: int,
        palette_json: str | None = None,
        aesthetic_score: float | None = None,
        aesthetic_details_json: str | None = None,
        mood_tags_json: str | None = None,
    ) -> int:
        now = utcnow_iso()
        existing = self.get_image_by_path(path)
        if existing is None:
            cur = self.conn.execute(
                """
                INSERT INTO images (
                    path, mtime, size_bytes, width, height, added_at,
                    palette_json, aesthetic_score, aesthetic_details_json, mood_tags_json, missing
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    path,
                    mtime,
                    size_bytes,
                    width,
                    height,
                    now,
                    palette_json,
                    aesthetic_score,
                    aesthetic_details_json,
                    mood_tags_json,
                ),
            )
            self.conn.commit()
            return int(cur.lastrowid)

        self.conn.execute(
            """
            UPDATE images
            SET mtime = ?, size_bytes = ?, width = ?, height = ?,
                palette_json = COALESCE(?, palette_json),
                aesthetic_score = COALESCE(?, aesthetic_score),
                aesthetic_details_json = COALESCE(?, aesthetic_details_json),
                mood_tags_json = COALESCE(?, mood_tags_json),
                missing = 0
            WHERE id = ?
            """,
            (
                mtime,
                size_bytes,
                width,
                height,
                palette_json,
                aesthetic_score,
                aesthetic_details_json,
                mood_tags_json,
                existing["id"],
            ),
        )
        self.conn.commit()
        return int(existing["id"])

    def mark_missing(self, paths: set[str]) -> int:
        if not paths:
            return 0
        placeholders = ",".join("?" for _ in paths)
        cur = self.conn.execute(
            f"UPDATE images SET missing = 1 WHERE path IN ({placeholders}) AND missing = 0",
            tuple(paths),
        )
        self.conn.commit()
        return cur.rowcount

    def set_favorite(self, image_id: int, favorite: bool = True) -> None:
        self.conn.execute("UPDATE images SET favorite = ? WHERE id = ?", (1 if favorite else 0, image_id))
        self.conn.commit()

    def record_history(
        self,
        *,
        image_id: int,
        snapshot_id: str | None,
        mode: str,
        vetoed: bool = False,
        applied_at: str | None = None,
    ) -> int:
        ts = applied_at or utcnow_iso()
        cur = self.conn.execute(
            "INSERT INTO history (image_id, applied_at, snapshot_id, mode, vetoed) VALUES (?, ?, ?, ?, ?)",
            (image_id, ts, snapshot_id, mode, 1 if vetoed else 0),
        )
        if not vetoed:
            self.conn.execute(
                "UPDATE images SET last_shown_at = ?, show_count = show_count + 1 WHERE id = ?",
                (ts, image_id),
            )
        self.conn.commit()
        return int(cur.lastrowid)

    def recent_history_image_ids(self, limit: int) -> list[int]:
        if limit <= 0:
            return []
        rows = self.conn.execute(
            "SELECT image_id FROM history ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [int(r["image_id"]) for r in rows]

    def set_kv(self, key: str, value: Any) -> None:
        raw = json.dumps(value) if not isinstance(value, str) else value
        self.conn.execute(
            "INSERT INTO kv_state(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, raw),
        )
        self.conn.commit()

    def get_kv(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM kv_state WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default
