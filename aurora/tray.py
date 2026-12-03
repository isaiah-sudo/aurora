"""System tray controller, candidate swatch preview/veto dialog, and jittered rotation scheduler."""

from __future__ import annotations

import random
import threading
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
import pystray

from aurora.engine import AuroraEngine
from aurora.hotkey import HotkeyListener
from aurora.safety import FileLock, is_fullscreen_app_active


def build_tray_icon_image(colors: list[str] | None = None) -> Image.Image:
    """Render a 64x64 4-swatch tray icon from active or candidate palette hex colors."""
    swatches = colors or ["#3b82f6", "#8b5cf6", "#111827", "#f8fafc"]
    while len(swatches) < 4:
        swatches.append(swatches[-1])

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    coords = [(4, 4, 31, 31), (33, 4, 60, 31), (4, 33, 31, 60), (33, 33, 60, 60)]
    for box, color in zip(coords, swatches[:4]):
        draw.rounded_rectangle(box, radius=6, fill=color)
    return img


def show_candidate_swatch_window(
    candidate: dict[str, Any],
    *,
    on_apply: Any,
    on_veto: Any,
) -> None:
    """Open a lightweight always-on-top tkinter swatch preview window so the user can apply or veto."""
    import tkinter as tk

    pal = candidate["palette"]
    root = tk.Tk()
    root.title("Aurora Candidate Preview")
    root.attributes("-topmost", True)
    root.configure(bg=pal["surface"])
    root.resizable(False, False)

    title = Path(candidate["path"]).name
    score = candidate.get("aesthetic_score")
    moods = ", ".join(candidate.get("mood_tags") or [])
    header = f"{title}  |  score={score if score is not None else 'n/a'}  |  {moods}"
    tk.Label(root, text=header, bg=pal["surface"], fg=pal["foreground"], font=("Segoe UI", 10, "bold"), padx=12, pady=8).pack()

    swatch_frame = tk.Frame(root, bg=pal["surface"], padx=12, pady=4)
    swatch_frame.pack()
    for label, hex_val in [
        ("Accent", pal["accent"]),
        ("Secondary", pal["secondary"]),
        ("Surface", pal["surface"]),
        ("Foreground", pal["foreground"]),
    ]:
        col = tk.Frame(swatch_frame, bg=pal["surface"], padx=6)
        col.pack(side=tk.LEFT)
        tk.Label(col, bg=hex_val, width=10, height=3, relief="solid", bd=1).pack()
        tk.Label(col, text=f"{label}\n{hex_val}", bg=pal["surface"], fg=pal["foreground"], font=("Consolas", 8)).pack()

    btn_frame = tk.Frame(root, bg=pal["surface"], padx=12, pady=10)
    btn_frame.pack()

    def _apply() -> None:
        root.destroy()
        on_apply()

    def _veto() -> None:
        root.destroy()
        on_veto()

    tk.Button(btn_frame, text="Apply Theme", command=_apply, bg=pal["accent"], fg=pal["on_accent"], padx=12).pack(side=tk.LEFT, padx=6)
    tk.Button(btn_frame, text="Veto & Re-pick", command=_veto, padx=12).pack(side=tk.LEFT, padx=6)
    tk.Button(btn_frame, text="Close", command=root.destroy, padx=10).pack(side=tk.LEFT, padx=6)
    root.mainloop()


class AuroraTrayApp:
    """Runs the tray menu, jittered rotation timer (30-90 min), and global hotkey."""

    def __init__(self, engine: AuroraEngine, *, config_path: Path | None = None) -> None:
        self.engine = engine
        self.config_path = config_path
        self.paused = False
        self.candidate: dict[str, Any] | None = None
        self._stop_event = threading.Event()
        self._wakeup_event = threading.Event()
        self._lock = threading.Lock()
        self._icon: pystray.Icon | None = None
        self._hotkey = HotkeyListener(engine.cfg.rotation.hotkey, self._on_next_triggered)

    def _refresh_candidate(self) -> None:
        with self._lock:
            self.candidate = self.engine.prepare_candidate()
            self._update_icon()

    def _update_icon(self) -> None:
        if self._icon is None:
            return
        if self.candidate:
            p = self.candidate["palette"]
            self._icon.icon = build_tray_icon_image([p["accent"], p["secondary"], p["surface"], p["foreground"]])
        else:
            self._icon.icon = build_tray_icon_image()
        self._icon.update_menu()

    def _on_next_triggered(self) -> None:
        with self._lock, FileLock(self.engine.cfg.lockfile_path, timeout=10.0):
            self.paused = False
            self.engine.apply_next()
            self.candidate = self.engine.prepare_candidate()
            self._update_icon()

    def _on_apply_candidate(self) -> None:
        self._on_next_triggered()

    def _on_veto_candidate(self) -> None:
        with self._lock:
            self.candidate = self.engine.veto_candidate()
            self._update_icon()

    def _on_preview_swatches(self) -> None:
        if self.candidate is None:
            self._refresh_candidate()
        if self.candidate is not None:
            threading.Thread(
                target=show_candidate_swatch_window,
                args=(self.candidate,),
                kwargs={"on_apply": self._on_apply_candidate, "on_veto": self._on_veto_candidate},
                daemon=True,
            ).start()

    def _on_toggle_pause(self) -> None:
        self.paused = not self.paused
        self.engine.db.set_kv("paused", "1" if self.paused else "0")
        self._update_icon()

    def _on_keep(self) -> None:
        cur_id = self.engine.db.get_kv("current_image_id")
        if cur_id:
            self.engine.db.set_favorite(int(cur_id), True)

    def _on_toggle_mode(self) -> None:
        cur = self.engine.cfg.selection.mode
        self.engine.cfg.selection.mode = "random" if cur == "curated" else "curated"
        self._refresh_candidate()

    def _on_revert_latest(self) -> None:
        with self._lock, FileLock(self.engine.cfg.lockfile_path, timeout=10.0):
            self.engine.snapshots.revert("latest", dry_run=self.engine.cfg.dry_run)

    def _on_revert_baseline(self) -> None:
        with self._lock, FileLock(self.engine.cfg.lockfile_path, timeout=10.0):
            self.engine.snapshots.revert("baseline", dry_run=self.engine.cfg.dry_run)
            if not self.engine.cfg.dry_run:
                self.paused = True
                self.engine.db.set_kv("paused", "1")
                self._update_icon()

    def _on_quit(self) -> None:
        self._stop_event.set()
        self._wakeup_event.set()
        self._hotkey.stop()
        if self._icon is not None:
            self._icon.stop()

    def _on_open_panel(self) -> None:
        import subprocess
        from aurora.config import gui_python_executable

        cmd = [gui_python_executable(), "-m", "aurora.cli"]
        if self.config_path is not None:
            cmd.extend(["--config", str(self.config_path)])
        cmd.append("panel")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(cmd, creationflags=creationflags)

    def _scheduler_loop(self) -> None:
        rot = self.engine.cfg.rotation
        while not self._stop_event.is_set():
            wait_sec = random.uniform(rot.min_interval_minutes * 60.0, rot.max_interval_minutes * 60.0)
            if self._wakeup_event.wait(timeout=wait_sec):
                self._wakeup_event.clear()
                continue
            if self._stop_event.is_set():
                break
            if self.paused or self.engine.db.get_kv("paused") == "1":
                self.paused = True
                continue
            if rot.skip_fullscreen and is_fullscreen_app_active():
                continue
            try:
                self._on_next_triggered()
            except Exception:
                pass

    def _candidate_label(self) -> str:
        if not self.candidate:
            return "Candidate: (none)"
        p = self.candidate["palette"]
        name = Path(self.candidate["path"]).name
        return f"Candidate: {name} [{p['accent']} / {p['secondary']}]"

    def run(self) -> None:
        self._refresh_candidate()
        self._hotkey.start()
        sched = threading.Thread(target=self._scheduler_loop, daemon=True)
        sched.start()

        menu = pystray.Menu(
            pystray.MenuItem(lambda item: self._candidate_label(), None, enabled=False),
            pystray.MenuItem("Show Candidate Swatches", lambda icon, item: self._on_preview_swatches()),
            pystray.MenuItem("Apply Candidate", lambda icon, item: self._on_apply_candidate()),
            pystray.MenuItem("Veto Candidate", lambda icon, item: self._on_veto_candidate()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Next Wallpaper", lambda icon, item: self._on_next_triggered()),
            pystray.MenuItem(
                lambda item: "Resume Rotation" if self.paused else "Pause Rotation",
                lambda icon, item: self._on_toggle_pause(),
            ),
            pystray.MenuItem("Keep (Favorite)", lambda icon, item: self._on_keep()),
            pystray.MenuItem(
                lambda item: f"Mode: {self.engine.cfg.selection.mode} (switch)",
                lambda icon, item: self._on_toggle_mode(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open Control Center", lambda icon, item: self._on_open_panel()),
            pystray.MenuItem("Revert Latest", lambda icon, item: self._on_revert_latest()),
            pystray.MenuItem("Revert Baseline", lambda icon, item: self._on_revert_baseline()),
            pystray.MenuItem("Quit", lambda icon, item: self._on_quit()),
        )

        self._icon = pystray.Icon("aurora", build_tray_icon_image(), "Aurora Theme Rotator", menu)
        self._update_icon()
        self._icon.run()
