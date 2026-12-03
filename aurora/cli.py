"""Command-line interface for Aurora."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from aurora.aesthetics import index_analyzer
from aurora.backends import get_backend
from aurora.config import (
    default_config_path,
    ensure_default_config,
    find_electron_binary,
    load_config,
    prune_default_wallpaper_fallback,
    save_folders_to_config,
    user_data_dir,
)
from aurora.db import AuroraDB
from aurora.engine import AuroraEngine
from aurora.indexer import scan_folders
from aurora.safety import FileLock
from aurora.snapshot import SnapshotManager
from aurora.targets import all_target_files, build_targets


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aurora",
        description="Aurora: desktop wallpaper & palette-driven theme rotator.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to Aurora TOML configuration file.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=None,
        help="Simulate actions without modifying wallpaper, registry, or theme files.",
    )

    sub = parser.add_subparsers(dest="command", required=False)
    sub.add_parser("index", help="Scan configured folders and update the SQLite index.")

    next_p = sub.add_parser("next", help="Select and apply the next wallpaper and theme.")
    next_p.add_argument("--mode", choices=["curated", "random"], default=None)

    rev_p = sub.add_parser("revert", help="Restore a previous snapshot atomically.")
    rev_group = rev_p.add_mutually_exclusive_group(required=True)
    rev_group.add_argument("--latest", action="store_true", help="Restore the newest snapshot.")
    rev_group.add_argument("--baseline", action="store_true", help="Restore the first-run baseline snapshot.")

    sub.add_parser("status", help="Show current Aurora index and snapshot status.")
    sub.add_parser("backup", help="Capture (if missing) and verify the baseline snapshot of your current setup.")
    sub.add_parser("keep", help="Mark the current wallpaper as a favorite.")
    sub.add_parser("tray", help="Run Aurora background scheduler, hotkey, and system tray.")

    serve_p = sub.add_parser("serve", help="Run the local Aurora widgets HTTP API server.")
    serve_p.add_argument("--port", type=int, default=None, help="Port to bind the API server.")
    serve_p.add_argument("--with-scheduler", action="store_true", help="Run background rotation scheduler in-process.")

    sub.add_parser("widgets", help="Launch the Electron transparent widgets overlay + API server.")

    start_p = sub.add_parser(
        "start",
        help="Start the full Aurora experience (auto-index, API server, widgets overlay, and tray).",
    )
    start_p.add_argument("--no-widgets", action="store_true", help="Do not launch the Electron widgets overlay.")
    start_p.add_argument("--no-tray", action="store_true", help="Run API/widgets without the system tray.")
    start_p.add_argument("--no-initial-apply", action="store_true", help="Do not apply a wallpaper immediately on start.")
    start_p.add_argument("--reindex", action="store_true", help="Force incremental folder rescan on startup.")

    sub.add_parser("panel", help="Open the Aurora Control Center GUI.")
    return parser


def _resolve_config_path(explicit: Path | None, *, auto_bootstrap: bool) -> Path | None:
    if explicit is not None:
        return explicit
    if auto_bootstrap:
        return ensure_default_config()
    dflt = default_config_path()
    return dflt if dflt.exists() else None


def _ensure_stdio() -> None:
    if sys.stdout is None or sys.stderr is None:
        log_path = user_data_dir() / "aurora.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = log_path.open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = fh
        if sys.stderr is None:
            sys.stderr = fh


def main(argv: list[str] | None = None) -> int:
    _ensure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0

    cfg_path = _resolve_config_path(args.config, auto_bootstrap=args.command in {"start", "panel", "backup", "serve"})
    cfg = load_config(cfg_path, dry_run=True if args.dry_run else None)
    cfg.state_dir.mkdir(parents=True, exist_ok=True)

    # Guarantee current setup is backed up FIRST before any index/apply/UI command
    if not cfg.dry_run and args.command in {"backup", "index", "next", "start", "panel", "tray", "serve", "widgets"}:
        backend = get_backend()
        if backend.supports("wallpaper"):
            with FileLock(cfg.lockfile_path, timeout=10.0):
                snap_mgr = SnapshotManager(cfg.state_dir, backend)
                base_dir = snap_mgr.ensure_baseline(all_target_files(cfg))
                if args.command == "backup":
                    issues = snap_mgr.verify_snapshot_integrity(base_dir)
                    if issues:
                        print("Baseline integrity check FAILED:")
                        for iss in issues:
                            print(f" - {iss}")
                        return 1
                    print(f"Baseline verified: {base_dir}")
                    return 0

    if args.command == "index":
        with FileLock(cfg.lockfile_path, timeout=10.0), AuroraDB(cfg.db_path) as db:
            stats = scan_folders(db, cfg.folders, analyzer=index_analyzer)
            print(
                f"Indexed: scanned={stats.scanned_files} added={stats.added} "
                f"updated={stats.updated} skipped={stats.skipped_unchanged} "
                f"missing={stats.marked_missing} errors={stats.errors}"
            )
        return 0

    if args.command == "status":
        with AuroraDB(cfg.db_path) as db:
            active = db.list_active_images()
            cur_id = db.get_kv("current_image_id")
            snap_mgr = SnapshotManager(cfg.state_dir, get_backend())
            latest = snap_mgr.latest_snapshot_dir()
            print(
                f"Images: {len(active)} | Current ID: {cur_id or 'none'} | "
                f"Baseline: {snap_mgr.has_baseline()} | Latest snapshot: {latest.name if latest else 'none'}"
            )
        return 0

    if args.command == "keep":
        with FileLock(cfg.lockfile_path, timeout=10.0), AuroraDB(cfg.db_path) as db:
            cur_id = db.get_kv("current_image_id")
            if not cur_id:
                print("No current wallpaper recorded.")
                return 1
            db.set_favorite(int(cur_id), True)
            print(f"Marked image {cur_id} as favorite.")
        return 0

    if args.command == "next":
        with FileLock(cfg.lockfile_path, timeout=10.0), AuroraDB(cfg.db_path) as db:
            engine = AuroraEngine(cfg, db, get_backend(), targets=build_targets(cfg))
            res = engine.apply_next(mode=args.mode)
            if res is None:
                print("Skipped or no indexed images available.")
                return 0
            prefix = "[dry-run] Would apply" if res.dry_run else "Applied"
            print(
                f"{prefix}: {res.image_path} (accent={res.palette.accent}, "
                f"mode={res.palette.mode}, snapshot={res.snapshot_id})"
            )
        return 0

    if args.command == "revert":
        which = "baseline" if args.baseline else "latest"
        with FileLock(cfg.lockfile_path, timeout=10.0):
            backend = get_backend()
            snap_mgr = SnapshotManager(cfg.state_dir, backend)
            report = snap_mgr.revert(which=which, dry_run=cfg.dry_run)
            if which == "baseline" and not cfg.dry_run:
                with AuroraDB(cfg.db_path) as db:
                    db.set_kv("paused", "1")
            print(
                f"Reverted ({which}) snapshot={report.snapshot_id} dry_run={cfg.dry_run} "
                f"wallpapers={report.restored_wallpapers} files={report.restored_files} "
                f"deleted={report.deleted_files} verified={report.verified}"
            )
        return 0

    if args.command == "tray":
        from aurora.tray import AuroraTrayApp

        with FileLock(cfg.daemon_lockfile_path), AuroraDB(cfg.db_path) as db:
            engine = AuroraEngine(cfg, db, get_backend(), targets=build_targets(cfg))
            AuroraTrayApp(engine, config_path=cfg_path).run()
        return 0

    if args.command == "serve":
        from aurora.api_server import AuroraAPIServer

        if cfg_path is not None:
            pruned = prune_default_wallpaper_fallback(cfg.folders)
            if pruned != cfg.folders:
                save_folders_to_config(cfg_path, pruned)
                cfg = load_config(cfg_path, dry_run=True if args.dry_run else None)

        with AuroraDB(cfg.db_path) as db:
            if args.with_scheduler:
                with FileLock(cfg.lockfile_path, timeout=10.0):
                    scan_folders(db, cfg.folders, analyzer=index_analyzer)
            engine = AuroraEngine(cfg, db, get_backend(), targets=build_targets(cfg))
            srv = AuroraAPIServer(cfg, engine=engine, config_path=cfg_path, port=args.port)
            engine.on_theme_applied = srv.publish_theme_event
            srv.start(start_scheduler=bool(args.with_scheduler))
            print(f"Aurora API server listening on http://{srv.host}:{srv.bound_port}")
            try:
                while True:
                    time.sleep(1.0)
            except KeyboardInterrupt:
                pass
            finally:
                srv.stop()
        return 0

    if args.command == "widgets":
        from aurora.api_server import AuroraAPIServer

        widgets_dir = Path(__file__).resolve().parent.parent / "widgets"
        electron_bin = find_electron_binary(widgets_dir)
        if electron_bin is None:
            print(f"Electron not found in {widgets_dir}. Run `npm install` in {widgets_dir}.")
            return 1
        with AuroraDB(cfg.db_path) as db:
            engine = AuroraEngine(cfg, db, get_backend(), targets=build_targets(cfg))
            srv = AuroraAPIServer(cfg, engine=engine)
            engine.on_theme_applied = srv.publish_theme_event
            srv.start()
            env = dict(os.environ)
            env["AURORA_API_URL"] = f"http://{srv.host}:{srv.bound_port}"
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            try:
                subprocess.run(
                    [str(electron_bin), ".", "--overlay-only"],
                    cwd=str(widgets_dir),
                    env=env,
                    creationflags=creationflags,
                    check=False,
                )
            finally:
                srv.stop()
        return 0

    if args.command == "panel":
        from aurora.launcher import AuroraControlCenter, LauncherController

        ctrl = LauncherController(cfg_path)
        AuroraControlCenter(ctrl).run()
        return 0

    if args.command == "start":
        from aurora.api_server import AuroraAPIServer
        from aurora.tray import AuroraTrayApp

        if cfg_path is not None:
            pruned = prune_default_wallpaper_fallback(cfg.folders)
            if pruned != cfg.folders:
                save_folders_to_config(cfg_path, pruned)
                cfg = load_config(cfg_path, dry_run=True if args.dry_run else None)

        with FileLock(cfg.daemon_lockfile_path), AuroraDB(cfg.db_path) as db:
            with FileLock(cfg.lockfile_path, timeout=10.0):
                stats = scan_folders(db, cfg.folders, analyzer=index_analyzer, force=args.reindex)
                print(
                    f"Indexed: scanned={stats.scanned_files} added={stats.added} "
                    f"updated={stats.updated} errors={stats.errors}"
                )
                db.set_kv("paused", "0")

            engine = AuroraEngine(cfg, db, get_backend(), targets=build_targets(cfg))
            srv = AuroraAPIServer(cfg, engine=engine)
            engine.on_theme_applied = srv.publish_theme_event
            srv.start()

            if not args.no_initial_apply:
                with FileLock(cfg.lockfile_path, timeout=10.0):
                    try:
                        engine.apply_next(respect_debounce=False, respect_fullscreen=False)
                    except Exception as exc:
                        print(f"Initial apply skipped: {exc}")

            widgets_proc: subprocess.Popen | None = None
            if not args.no_widgets:
                widgets_dir = Path(__file__).resolve().parent.parent / "widgets"
                electron_bin = find_electron_binary(widgets_dir)
                if electron_bin is not None:
                    env = dict(os.environ)
                    env["AURORA_API_URL"] = f"http://{srv.host}:{srv.bound_port}"
                    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
                    widgets_proc = subprocess.Popen(
                        [str(electron_bin), ".", "--overlay-only"],
                        cwd=str(widgets_dir),
                        env=env,
                        creationflags=creationflags,
                    )
                else:
                    print(f"Note: Electron not found in {widgets_dir}; running without widgets overlay.")

            try:
                if args.no_tray:
                    print(f"Aurora running (API http://{srv.host}:{srv.bound_port}). Press Ctrl+C to stop.")
                    while True:
                        time.sleep(1.0)
                else:
                    AuroraTrayApp(engine, config_path=cfg_path).run()
            except KeyboardInterrupt:
                pass
            finally:
                if widgets_proc is not None and widgets_proc.poll() is None:
                    widgets_proc.terminate()
                    try:
                        widgets_proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        widgets_proc.kill()
                srv.stop()
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
