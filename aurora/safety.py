"""Safety primitives: PID lockfile, debouncer, fullscreen app detector, and contrast assertions."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

import psutil


class AuroraLockError(RuntimeError):
    """Raised when another live Aurora instance holds the lockfile."""


class ContrastAssertionError(ValueError):
    """Raised when a generated palette violates WCAG or lightness separation invariants."""


class FileLock:
    """Exclusive PID lockfile with stale-PID recovery and optional wait timeout."""

    def __init__(self, lock_path: Path, *, timeout: float = 0.0, poll_interval: float = 0.1) -> None:
        self.lock_path = Path(lock_path)
        self.timeout = max(0.0, float(timeout))
        self.poll_interval = max(0.01, float(poll_interval))
        self._acquired = False

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, f"{os.getpid()}\n".encode("ascii"))
                finally:
                    os.close(fd)
                self._acquired = True
                return
            except FileExistsError:
                if self._is_stale():
                    try:
                        self.lock_path.unlink(missing_ok=True)
                    except OSError as exc:
                        raise AuroraLockError(f"Failed to clear stale lockfile {self.lock_path}: {exc}") from exc
                    continue
                holder = self._read_pid()
                if holder != os.getpid() and time.monotonic() < deadline:
                    time.sleep(self.poll_interval)
                    continue
                raise AuroraLockError(f"Aurora lockfile already held by live PID {holder} ({self.lock_path})")

    def _read_pid(self) -> int | None:
        try:
            raw = self.lock_path.read_text(encoding="ascii").strip()
            return int(raw) if raw else None
        except (OSError, ValueError):
            return None

    def _is_stale(self) -> bool:
        pid = self._read_pid()
        if pid is None:
            return True
        if pid == os.getpid():
            return False
        return not psutil.pid_exists(pid)

    def release(self) -> None:
        if self._acquired:
            try:
                if self._read_pid() == os.getpid():
                    self.lock_path.unlink(missing_ok=True)
            finally:
                self._acquired = False

    def __enter__(self) -> FileLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.release()


class Debouncer:
    """Disk-backed and in-memory debounce guard for rapid trigger protection."""

    def __init__(self, state_dir: Path, min_interval_seconds: float) -> None:
        self.stamp_path = Path(state_dir) / "last_apply.ts"
        self.min_interval_seconds = float(min_interval_seconds)
        self._last_ts: float | None = None

    def _read_last_ts(self) -> float | None:
        if self._last_ts is not None:
            return self._last_ts
        try:
            raw = self.stamp_path.read_text(encoding="ascii").strip()
            return float(raw) if raw else None
        except (OSError, ValueError):
            return None

    def allow(self, now: float | None = None) -> bool:
        """Return True if enough time has elapsed since the last recorded trigger."""
        if self.min_interval_seconds <= 0:
            return True
        current = time.monotonic() if now is None else now
        # Use wall clock when persisted across processes if now is None
        wall_now = time.time() if now is None else now
        last = self._read_last_ts()
        if last is None:
            return True
        return (wall_now - last) >= self.min_interval_seconds

    def record(self, now: float | None = None) -> None:
        wall_now = time.time() if now is None else now
        self._last_ts = wall_now
        self.stamp_path.parent.mkdir(parents=True, exist_ok=True)
        self.stamp_path.write_text(f"{wall_now:.6f}\n", encoding="ascii")

    def check_and_record(self, now: float | None = None) -> bool:
        if not self.allow(now=now):
            return False
        self.record(now=now)
        return True


def is_fullscreen_app_active() -> bool:
    """Return True if a non-desktop foreground window covers its entire monitor on Windows."""
    if sys.platform != "win32":
        return False

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False

    class_buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, class_buf, 256)
    if class_buf.value in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
        return False

    if user32.IsIconic(hwnd):
        return False

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    win_rect = RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(win_rect)):
        return False

    MONITOR_DEFAULTTONEAREST = 2
    hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if not hmon:
        return False

    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return False

    mon = mi.rcMonitor
    if (mon.right - mon.left) <= 0 or (mon.bottom - mon.top) <= 0:
        return False

    return (
        win_rect.left <= mon.left
        and win_rect.top <= mon.top
        and win_rect.right >= mon.right
        and win_rect.bottom >= mon.bottom
    )


def assert_palette_contrast(palette: Any) -> None:
    """Validate palette contrast and clamping invariants. Implemented fully with Palette in Phase 3."""
    if hasattr(palette, "assert_valid"):
        palette.assert_valid()
