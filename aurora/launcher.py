"""Interactive Aurora Control Center GUI and testable headless controller."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from aurora.aesthetics import index_analyzer
from aurora.backends import get_backend
from aurora.backends.base import DesktopBackend
from aurora.config import (
    AuroraConfig,
    ensure_default_config,
    find_electron_binary,
    gui_python_executable,
    load_config,
    prune_default_wallpaper_fallback,
    repo_root,
    save_folders_to_config,
)
from aurora.db import AuroraDB
from aurora.engine import ApplyResult, AuroraEngine
from aurora.indexer import IndexStats, scan_folders
from aurora.safety import FileLock
from aurora.snapshot import RegistryStore, RevertReport, SnapshotManager
from aurora.targets import all_target_files, build_targets


class LauncherController:
    """Headless controller backing AuroraControlCenter for clean testing and UI separation."""

    def __init__(
        self,
        config_path: Path | None = None,
        *,
        backend: DesktopBackend | None = None,
        registry_store: RegistryStore | None = None,
    ) -> None:
        self.config_path = ensure_default_config(config_path)
        self.cfg: AuroraConfig = load_config(self.config_path)
        self.reload_config()
        self._backend = backend
        self._registry_store = registry_store
        self._daemon_proc: subprocess.Popen | None = None
        self._widgets_proc: subprocess.Popen | None = None
        # Save current desktop state as baseline immediately before anything else
        b = self._get_backend()
        if not self.cfg.dry_run and b.supports("wallpaper"):
            target_files = build_targets(self.cfg)
            tfiles = []
            for t in target_files:
                tfiles.extend(t.target_files())
            if self._backend is None:
                tfiles = all_target_files(self.cfg)
            SnapshotManager(self.cfg.state_dir, b, registry_store=self._registry_store).ensure_baseline(tfiles)

    def reload_config(self) -> AuroraConfig:
        self.cfg = load_config(self.config_path)
        pruned = prune_default_wallpaper_fallback(self.cfg.folders)
        if pruned != self.cfg.folders:
            save_folders_to_config(self.config_path, pruned)
            self.cfg = load_config(self.config_path)
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        return self.cfg

    def _get_backend(self) -> DesktopBackend:
        return self._backend or get_backend()

    def _make_engine(self, db: AuroraDB, *, dry_run: bool | None = None) -> AuroraEngine:
        cfg = self.cfg.model_copy(deep=True)
        if dry_run is not None:
            cfg.dry_run = dry_run
        return AuroraEngine(
            cfg,
            db,
            self._get_backend(),
            registry_store=self._registry_store,
            targets=build_targets(cfg),
        )

    def get_status(self) -> dict[str, Any]:
        with AuroraDB(self.cfg.db_path) as db:
            active = db.list_active_images()
            cur_id = db.get_kv("current_image_id")
            snap_mgr = SnapshotManager(self.cfg.state_dir, self._get_backend(), registry_store=self._registry_store)
            latest = snap_mgr.latest_snapshot_dir()

            current_theme = None
            theme_p = self.cfg.state_dir / "current_theme.json"
            if theme_p.exists():
                try:
                    current_theme = json.loads(theme_p.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    pass

            pending = None
            pend_p = self.cfg.state_dir / "pending_candidate.json"
            if pend_p.exists():
                try:
                    pending = json.loads(pend_p.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    pass

            return {
                "config_path": str(self.config_path),
                "folders": [str(f) for f in self.cfg.folders],
                "image_count": len(active),
                "mode": self.cfg.selection.mode,
                "current_image_id": cur_id,
                "has_baseline": snap_mgr.has_baseline(),
                "latest_snapshot": latest.name if latest else None,
                "current_theme": current_theme,
                "pending_candidate": pending,
                "daemon_running": self.is_daemon_running(),
                "widgets_running": self.is_widgets_running(),
            }

    def reindex(self) -> IndexStats:
        with FileLock(self.cfg.lockfile_path, timeout=10.0), AuroraDB(self.cfg.db_path) as db:
            return scan_folders(db, self.cfg.folders, analyzer=index_analyzer)

    def add_folder(self, folder: Path) -> IndexStats:
        resolved = Path(folder).resolve()
        folders = list(self.cfg.folders)
        if resolved not in folders:
            folders.append(resolved)
        pruned = prune_default_wallpaper_fallback(folders)
        if pruned != self.cfg.folders:
            save_folders_to_config(self.config_path, pruned)
            self.reload_config()
        stats = self.reindex()
        (self.cfg.state_dir / "pending_candidate.json").unlink(missing_ok=True)
        self.prepare_candidate()
        return stats

    def prepare_candidate(self) -> dict[str, Any] | None:
        with AuroraDB(self.cfg.db_path) as db:
            engine = self._make_engine(db)
            return engine.prepare_candidate()

    def veto_candidate(self) -> dict[str, Any] | None:
        with AuroraDB(self.cfg.db_path) as db:
            engine = self._make_engine(db)
            return engine.veto_candidate()

    def apply_next(self, *, dry_run: bool = False) -> ApplyResult | None:
        with FileLock(self.cfg.lockfile_path, timeout=10.0), AuroraDB(self.cfg.db_path) as db:
            engine = self._make_engine(db, dry_run=dry_run)
            return engine.apply_next(respect_debounce=False, respect_fullscreen=False)

    def keep_current(self) -> bool:
        with FileLock(self.cfg.lockfile_path, timeout=10.0), AuroraDB(self.cfg.db_path) as db:
            cur_id = db.get_kv("current_image_id")
            if not cur_id:
                return False
            db.set_favorite(int(cur_id), True)
            return True

    def revert(self, which: str = "latest", *, dry_run: bool = False) -> RevertReport:
        with FileLock(self.cfg.lockfile_path, timeout=10.0):
            snap_mgr = SnapshotManager(self.cfg.state_dir, self._get_backend(), registry_store=self._registry_store)
            rep = snap_mgr.revert(which=which, dry_run=dry_run)
            if which == "baseline" and not dry_run:
                with AuroraDB(self.cfg.db_path) as db:
                    db.set_kv("paused", "1")
            return rep

    def is_daemon_running(self) -> bool:
        return self._daemon_proc is not None and self._daemon_proc.poll() is None

    def is_widgets_running(self) -> bool:
        return self._widgets_proc is not None and self._widgets_proc.poll() is None

    def start_full_experience(self) -> bool:
        if self.is_daemon_running():
            return False
        cmd = [gui_python_executable(), "-m", "aurora.cli", "--config", str(self.config_path), "start"]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self._daemon_proc = subprocess.Popen(cmd, cwd=str(repo_root()), creationflags=creationflags)
        return True

    def stop_full_experience(self) -> None:
        if self._daemon_proc is not None and self._daemon_proc.poll() is None:
            self._daemon_proc.terminate()
            try:
                self._daemon_proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                self._daemon_proc.kill()
        self._daemon_proc = None

    def toggle_widgets(self) -> bool:
        if self.is_widgets_running():
            assert self._widgets_proc is not None
            self._widgets_proc.terminate()
            try:
                self._widgets_proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                self._widgets_proc.kill()
            self._widgets_proc = None
            return False
        cmd = [gui_python_executable(), "-m", "aurora.cli", "--config", str(self.config_path), "widgets"]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self._widgets_proc = subprocess.Popen(cmd, cwd=str(repo_root()), creationflags=creationflags)
        return True

    def shutdown_children(self) -> None:
        self.stop_full_experience()
        if self.is_widgets_running():
            self.toggle_widgets()


class AuroraControlCenter:
    """Dark-themed tkinter Control Center for one-click Aurora control."""

    def __init__(self, controller: LauncherController) -> None:
        import tkinter as tk
        from tkinter import filedialog, messagebox

        self.tk = tk
        self.filedialog = filedialog
        self.messagebox = messagebox
        self.ctrl = controller

        self.root = tk.Tk()
        self.root.title("Aurora Control Center")
        self.root.geometry("560x540")
        self.root.configure(bg="#0f172a")
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.dry_run_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="Ready")
        self.folders_var = tk.StringVar(value="")
        self.meta_var = tk.StringVar(value="")
        self.baseline_badge_var = tk.StringVar(value="")
        self.cand_var = tk.StringVar(value="No candidate prepared")

        self._swatch_labels: list[tuple[Any, Any]] = []
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        tk = self.tk
        bg = "#0f172a"
        card_bg = "#1e293b"
        fg = "#f8fafc"
        muted = "#94a3b8"
        accent = "#38bdf8"

        header = tk.Frame(self.root, bg=bg, padx=16, pady=12)
        header.pack(fill=tk.X)
        tk.Label(header, text="Aurora", bg=bg, fg=accent, font=("Segoe UI", 18, "bold")).pack(side=tk.LEFT)
        tk.Label(
            header,
            text="Wallpaper + Palette Theme Rotator",
            bg=bg,
            fg=muted,
            font=("Segoe UI", 10),
            padx=10,
        ).pack(side=tk.LEFT, pady=(6, 0))

        # Status card
        info = tk.Frame(self.root, bg=card_bg, padx=14, pady=10)
        info.pack(fill=tk.X, padx=16, pady=(0, 10))
        self.badge_lbl = tk.Label(info, textvariable=self.baseline_badge_var, bg=card_bg, fg="#4ade80", font=("Segoe UI", 8, "bold"), anchor="w")
        self.badge_lbl.pack(fill=tk.X, pady=(0, 3))
        tk.Label(info, textvariable=self.meta_var, bg=card_bg, fg=fg, font=("Segoe UI", 9, "bold"), anchor="w").pack(fill=tk.X)
        tk.Label(info, textvariable=self.folders_var, bg=card_bg, fg=muted, font=("Segoe UI", 8), anchor="w", wraplength=500, justify=tk.LEFT).pack(fill=tk.X, pady=(4, 0))

        # Candidate / Active Palette swatches
        pal_card = tk.Frame(self.root, bg=card_bg, padx=14, pady=10)
        pal_card.pack(fill=tk.X, padx=16, pady=(0, 10))
        tk.Label(pal_card, textvariable=self.cand_var, bg=card_bg, fg=fg, font=("Segoe UI", 9), anchor="w").pack(fill=tk.X, pady=(0, 8))

        sw_row = tk.Frame(pal_card, bg=card_bg)
        sw_row.pack(fill=tk.X)
        for name in ("Accent", "Secondary", "Surface", "Foreground"):
            col = tk.Frame(sw_row, bg=card_bg, padx=6)
            col.pack(side=tk.LEFT, expand=True, fill=tk.X)
            box = tk.Label(col, bg="#334155", height=2, relief="flat")
            box.pack(fill=tk.X)
            lbl = tk.Label(col, text=name, bg=card_bg, fg=muted, font=("Consolas", 8))
            lbl.pack(pady=(3, 0))
            self._swatch_labels.append((box, lbl))

        # Primary launch actions
        launch_frame = tk.Frame(self.root, bg=bg, padx=16, pady=4)
        launch_frame.pack(fill=tk.X)
        self.start_btn = tk.Button(
            launch_frame,
            text="Start Full Experience (Tray + Widgets)",
            command=self._on_toggle_daemon,
            bg="#0284c7",
            fg="#ffffff",
            font=("Segoe UI", 10, "bold"),
            relief="flat",
            pady=8,
        )
        self.start_btn.pack(fill=tk.X, pady=(0, 6))

        row2 = tk.Frame(launch_frame, bg=bg)
        row2.pack(fill=tk.X, pady=(0, 6))
        self.widgets_btn = tk.Button(
            row2,
            text="Toggle Widgets Only",
            command=self._on_toggle_widgets,
            bg=card_bg,
            fg=fg,
            relief="flat",
            pady=6,
        )
        self.widgets_btn.pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 4))
        tk.Button(
            row2,
            text="Choose Wallpaper Folder...",
            command=self._on_choose_folder,
            bg=card_bg,
            fg=fg,
            relief="flat",
            pady=6,
        ).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(4, 0))

        # Candidate & Rotation actions
        row3 = tk.Frame(launch_frame, bg=bg)
        row3.pack(fill=tk.X, pady=(0, 6))
        tk.Button(row3, text="Preview Candidate", command=self._on_preview, bg=card_bg, fg=fg, relief="flat", pady=6).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 4))
        tk.Button(row3, text="Veto & Re-pick", command=self._on_veto, bg=card_bg, fg=fg, relief="flat", pady=6).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=4)
        tk.Button(row3, text="Next Wallpaper Now", command=self._on_next, bg="#0d9488", fg="#ffffff", relief="flat", pady=6).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(4, 0))

        # Revert & Safety row
        row4 = tk.Frame(launch_frame, bg=bg)
        row4.pack(fill=tk.X, pady=(0, 6))
        tk.Button(row4, text="Keep (Favorite)", command=self._on_keep, bg=card_bg, fg=fg, relief="flat", pady=6).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 4))
        tk.Button(row4, text="Revert Latest", command=lambda: self._on_revert("latest"), bg="#b45309", fg="#ffffff", relief="flat", pady=6).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=4)
        tk.Button(row4, text="Revert Baseline", command=lambda: self._on_revert("baseline"), bg="#991b1b", fg="#ffffff", relief="flat", pady=6).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(4, 0))

        opts = tk.Frame(self.root, bg=bg, padx=16, pady=4)
        opts.pack(fill=tk.X)
        tk.Checkbutton(
            opts,
            text="Dry-Run (simulate without changing desktop)",
            variable=self.dry_run_var,
            bg=bg,
            fg=muted,
            selectcolor=card_bg,
            activebackground=bg,
            activeforeground=fg,
        ).pack(side=tk.LEFT)

        tk.Label(self.root, textvariable=self.status_var, bg="#020617", fg=muted, font=("Consolas", 8), anchor="w", padx=12, pady=6).pack(side=tk.BOTTOM, fill=tk.X)

    def refresh(self) -> None:
        st = self.ctrl.get_status()
        if st["has_baseline"]:
            self.baseline_badge_var.set("Protected: Original desktop saved to baseline (revert any time)")
            self.badge_lbl.configure(fg="#4ade80")
        else:
            self.baseline_badge_var.set("Warning: Baseline snapshot not yet captured")
            self.badge_lbl.configure(fg="#fbbf24")
        self.meta_var.set(
            f"Indexed: {st['image_count']} images  |  Mode: {st['mode']}  |  "
            f"Baseline: {'yes' if st['has_baseline'] else 'no'}  |  Latest snap: {st['latest_snapshot'] or 'none'}"
        )
        self.folders_var.set("Folders: " + (", ".join(st["folders"]) or "(none)"))

        preview = st["pending_candidate"] or st["current_theme"]
        if preview and "palette" in preview:
            pal = preview["palette"]
            kind = "Candidate" if st["pending_candidate"] else "Active"
            name = Path(preview["path"]).name if preview.get("path") else ""
            moods = ", ".join(preview.get("mood_tags") or [])
            self.cand_var.set(f"{kind}: {name}  |  {pal.get('mode', '')}  |  {moods}")
            vals = [pal.get("accent"), pal.get("secondary"), pal.get("surface"), pal.get("foreground")]
            names = ["Accent", "Secondary", "Surface", "Foreground"]
            for (box, lbl), nm, hx in zip(self._swatch_labels, names, vals):
                if hx:
                    box.configure(bg=hx)
                    lbl.configure(text=f"{nm} {hx}")
        else:
            self.cand_var.set("Click 'Preview Candidate' or 'Next Wallpaper Now' to generate a palette.")

        if st["daemon_running"]:
            self.start_btn.configure(text="Stop Background Daemon (Tray + Widgets)", bg="#dc2626")
        else:
            self.start_btn.configure(text="Start Full Experience (Tray + Widgets)", bg="#0284c7")

        self.widgets_btn.configure(text="Stop Widgets Overlay" if st["widgets_running"] else "Toggle Widgets Only")

    def _run_bg(self, label: str, fn) -> None:
        self.status_var.set(f"{label}...")

        def _worker() -> None:
            try:
                msg = fn()
                self.root.after(0, lambda: (self.status_var.set(msg or "Done"), self.refresh()))
            except Exception as exc:
                self.root.after(0, lambda e=exc: (self.status_var.set(f"Error: {e}"), self.messagebox.showerror("Aurora Error", str(e))))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_toggle_daemon(self) -> None:
        if self.ctrl.is_daemon_running():
            self.ctrl.stop_full_experience()
            self.status_var.set("Stopped background daemon.")
        else:
            self.ctrl.start_full_experience()
            self.status_var.set("Started Aurora Tray + Widgets Overlay.")
        self.refresh()

    def _on_toggle_widgets(self) -> None:
        running = self.ctrl.toggle_widgets()
        self.status_var.set("Widgets overlay started." if running else "Widgets overlay stopped.")
        self.refresh()

    def _on_choose_folder(self) -> None:
        chosen = self.filedialog.askdirectory(title="Select Wallpaper Folder")
        if not chosen:
            return
        self._run_bg(
            "Indexing folder",
            lambda: (
                lambda s: f"Indexed {s.scanned_files} files (added={s.added}, skipped={s.skipped_unchanged})"
            )(self.ctrl.add_folder(Path(chosen))),
        )

    def _on_preview(self) -> None:
        def _work() -> str:
            if self.ctrl.get_status()["image_count"] == 0:
                self.ctrl.reindex()
            cand = self.ctrl.prepare_candidate()
            return f"Prepared candidate: {Path(cand['path']).name}" if cand else "No images found in configured folders."

        self._run_bg("Preparing candidate", _work)

    def _on_veto(self) -> None:
        def _work() -> str:
            cand = self.ctrl.veto_candidate()
            return f"Vetoed; next candidate: {Path(cand['path']).name}" if cand else "No alternative candidate available."

        self._run_bg("Vetoing candidate", _work)

    def _on_next(self) -> None:
        dry = bool(self.dry_run_var.get())

        def _work() -> str:
            if self.ctrl.get_status()["image_count"] == 0:
                self.ctrl.reindex()
            res = self.ctrl.apply_next(dry_run=dry)
            if res is None:
                return "No indexed images found."
            tag = "[dry-run] " if res.dry_run else ""
            return f"{tag}Applied {res.image_path.name} (accent={res.palette.accent}, mode={res.palette.mode})"

        self._run_bg("Applying next wallpaper", _work)

    def _on_keep(self) -> None:
        ok = self.ctrl.keep_current()
        self.status_var.set("Marked current wallpaper as favorite." if ok else "No active wallpaper yet.")
        self.refresh()

    def _on_revert(self, which: str) -> None:
        dry = bool(self.dry_run_var.get())

        def _work() -> str:
            rep = self.ctrl.revert(which, dry_run=dry)
            return f"Reverted ({which}) snapshot={rep.snapshot_id} verified={rep.verified}"

        self._run_bg(f"Reverting ({which})", _work)

    def _on_close(self) -> None:
        self.ctrl.shutdown_children()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()
