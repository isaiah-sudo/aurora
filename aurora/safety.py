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


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", _RECT),
            ("rcWork", _RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    _USER32 = ctypes.WinDLL("user32", use_last_error=True)
    _SET_WINDOW_POS = _USER32.SetWindowPos
    _SET_WINDOW_POS.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _SET_WINDOW_POS.restype = wintypes.BOOL
    _HWND_BOTTOM = wintypes.HWND(1)
    _SWP_BOTTOM_FLAGS = 0x0001 | 0x0002 | 0x0010 | 0x0200 | 0x0400
    _DESKTOP_WINDOW_CLASSES = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"})
else:
    _USER32 = None
    _SET_WINDOW_POS = None


def get_foreground_window_state(exclude_hwnd: int | None = None) -> dict[str, bool]:
    """Return foreground window fullscreen and primary-monitor maximized state on Windows."""
    default_state = {
        "fullscreen": False,
        "maximized_primary": False,
        "background_overlay": False,
    }
    if sys.platform != "win32" or _USER32 is None:
        return default_state

    hwnd = _USER32.GetForegroundWindow()
    if not hwnd:
        return default_state
    if exclude_hwnd is not None and hwnd == exclude_hwnd:
        return default_state
    if not _USER32.IsWindowVisible(hwnd) or _USER32.IsIconic(hwnd):
        return default_state

    class_buf = ctypes.create_unicode_buffer(256)
    _USER32.GetClassNameW(hwnd, class_buf, 256)
    if class_buf.value in _DESKTOP_WINDOW_CLASSES:
        return default_state

    win_rect = _RECT()
    if not _USER32.GetWindowRect(hwnd, ctypes.byref(win_rect)):
        return default_state

    MONITOR_DEFAULTTONEAREST = 2
    MONITORINFOF_PRIMARY = 0x1
    hmon = _USER32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if not hmon:
        return default_state

    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if not _USER32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return default_state

    mon = mi.rcMonitor
    work = mi.rcWork
    if (mon.right - mon.left) <= 0 or (mon.bottom - mon.top) <= 0:
        return default_state

    is_primary = bool(mi.dwFlags & MONITORINFOF_PRIMARY)
    is_fullscreen = (
        win_rect.left <= mon.left
        and win_rect.top <= mon.top
        and win_rect.right >= mon.right
        and win_rect.bottom >= mon.bottom
    )
    covers_work = (
        win_rect.left <= work.left
        and win_rect.top <= work.top
        and win_rect.right >= work.right
        and win_rect.bottom >= work.bottom
    )
    maximized_primary = is_primary and (bool(_USER32.IsZoomed(hwnd)) or covers_work)
    return {
        "fullscreen": is_fullscreen,
        "maximized_primary": maximized_primary,
        "background_overlay": is_fullscreen or maximized_primary,
    }


def is_fullscreen_app_active() -> bool:
    """Return True if a non-desktop foreground window covers its entire monitor on Windows."""
    return get_foreground_window_state()["fullscreen"]


def send_window_to_bottom(hwnd: int) -> bool:
    """Push a window to the bottom of the Z-order without activating or resizing it."""
    if sys.platform != "win32" or _SET_WINDOW_POS is None or not hwnd or hwnd <= 0:
        return False
    return bool(_SET_WINDOW_POS(wintypes.HWND(hwnd), _HWND_BOTTOM, 0, 0, 0, 0, _SWP_BOTTOM_FLAGS))


def assert_palette_contrast(palette: Any) -> None:
    """Validate palette contrast and clamping invariants. Implemented fully with Palette in Phase 3."""
    if hasattr(palette, "assert_valid"):
        palette.assert_valid()
