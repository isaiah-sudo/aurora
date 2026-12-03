"""Windows desktop backend using IDesktopWallpaper COM + SystemParametersInfoW + winreg.

Verified API References:
- IDesktopWallpaper COM interface:
  https://learn.microsoft.com/en-us/windows/win32/api/shobjidl_core/nn-shobjidl_core-idesktopwallpaper
- CoInitializeEx:
  https://learn.microsoft.com/en-us/windows/win32/api/combaseapi/nf-combaseapi-coinitializeex
- DESKTOP_WALLPAPER_POSITION:
  https://learn.microsoft.com/en-us/windows/win32/api/shobjidl_core/ne-shobjidl_core-desktop_wallpaper_position
  (DWPOS_CENTER=0, DWPOS_TILE=1, DWPOS_STRETCH=2, DWPOS_FIT=3, DWPOS_FILL=4, DWPOS_SPAN=5)

GUIDs and vtable indices verified against Windows SDK ShObjIdl_core.h:
- CLSID_DesktopWallpaper = {C2CF3110-460E-4FC1-B9D0-8A1C0C9CC4BD}
- IID_IDesktopWallpaper    = {B92B56A9-8B55-4E14-9A89-0199BBB6F93B}
- Vtable slots (0-indexed, inheriting IUnknown):
  0: QueryInterface
  1: AddRef
  2: Release
  3: SetWallpaper(LPCWSTR monitorID, LPCWSTR wallpaper)
  4: GetWallpaper(LPCWSTR monitorID, LPWSTR *wallpaper)
  5: GetMonitorDevicePathAt(UINT monitorIndex, LPWSTR *monitorID)
  6: GetMonitorDevicePathCount(UINT *count)
  7: GetMonitorRECT(LPCWSTR monitorID, RECT *displayRect)
  8: SetBackgroundColor(COLORREF color)
  9: GetBackgroundColor(COLORREF *color)
  10: SetPosition(DESKTOP_WALLPAPER_POSITION position)
  11: GetPosition(DESKTOP_WALLPAPER_POSITION *position)
  18: Enable(BOOL enable)
"""

from __future__ import annotations

import ctypes
import sys
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Literal

from aurora.backends.base import DesktopBackend

if sys.platform == "win32":
    import winreg


CLSID_DESKTOP_WALLPAPER_STR = "{C2CF3110-460E-4FC1-B9D0-8A1C0C9CC4BD}"
IID_IDESKTOP_WALLPAPER_STR = "{B92B56A9-8B55-4E14-9A89-0199BBB6F93B}"

SPI_SETDESKWALLPAPER = 0x0014
SPI_GETDESKWALLPAPER = 0x0073
SPIF_UPDATEINIFILE = 0x0001
SPIF_SENDCHANGE = 0x0002

HWND_BROADCAST = 0xFFFF
WM_SETTINGCHANGE = 0x001A
SMTO_ABORTIFHUNG = 0x0002

COINIT_APARTMENTTHREADED = 0x2
CLSCTX_ALL = 0x17
S_OK = 0
S_FALSE = 1
RPC_E_CHANGED_MODE = -2147417850  # 0x80010106


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_uuid(cls, u: uuid.UUID) -> _GUID:
        b = u.bytes_le
        g = cls()
        ctypes.memmove(ctypes.byref(g), b, 16)
        return g


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def _parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        raise ValueError(f"Expected #RRGGBB hex color, got {hex_color!r}")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _hex_to_abgr_dword(hex_color: str) -> int:
    """Convert '#RRGGBB' to Windows ABGR DWORD (0xFFBBGGRR)."""
    r, g, b = _parse_hex_rgb(hex_color)
    return (0xFF << 24) | (b << 16) | (g << 8) | r


def _hex_to_argb_dword(hex_color: str) -> int:
    """Convert '#RRGGBB' to Windows ARGB DWORD (0xC4RRGGBB)."""
    r, g, b = _parse_hex_rgb(hex_color)
    return (0xC4 << 24) | (r << 16) | (g << 8) | b


def _scale_rgb(rgb: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    if factor >= 1.0:
        t = min(1.0, factor - 1.0)
        return tuple(int(round(c + (255 - c) * t)) for c in rgb)  # type: ignore[return-value]
    return tuple(max(0, int(round(c * factor))) for c in rgb)  # type: ignore[return-value]


def _build_accent_palette(hex_color: str) -> bytes:
    """Build 32-byte Windows Explorer AccentPalette (8 RGBA 4-byte entries)."""
    base = _parse_hex_rgb(hex_color)
    factors = (1.55, 1.35, 1.18, 1.0, 0.80, 0.60, 0.40, 0.25)
    buf = bytearray()
    for f in factors:
        r, g, b = _scale_rgb(base, f)
        buf.extend((r, g, b, 0x00))
    return bytes(buf)


class DesktopWallpaperCOM:
    """Context-managed ctypes wrapper around IDesktopWallpaper."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("IDesktopWallpaper is only supported on Windows.")
        self._ole32 = ctypes.OleDLL("ole32")
        self._ptr = ctypes.c_void_p()
        self._com_initialized = False

    def __enter__(self) -> DesktopWallpaperCOM:
        hr = self._ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
        if hr in (S_OK, S_FALSE):
            self._com_initialized = True
        elif hr != RPC_E_CHANGED_MODE:
            raise OSError(f"CoInitializeEx failed with HRESULT {hr:#x}")

        clsid = _GUID.from_uuid(uuid.UUID(CLSID_DESKTOP_WALLPAPER_STR))
        iid = _GUID.from_uuid(uuid.UUID(IID_IDESKTOP_WALLPAPER_STR))
        hr = self._ole32.CoCreateInstance(
            ctypes.byref(clsid),
            None,
            CLSCTX_ALL,
            ctypes.byref(iid),
            ctypes.byref(self._ptr),
        )
        if hr < 0 or not self._ptr.value:
            self.__exit__(None, None, None)
            raise OSError(f"CoCreateInstance(CLSID_DesktopWallpaper) failed with HRESULT {hr:#x}")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._ptr.value:
            release_fn = self._vtable_func(2, ctypes.c_ulong)
            release_fn(self._ptr)
            self._ptr = ctypes.c_void_p()
        if self._com_initialized:
            self._ole32.CoUninitialize()
            self._com_initialized = False

    def _vtable_func(self, index: int, restype, *argtypes):
        vtbl = ctypes.cast(self._ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
        return proto(vtbl[index])

    def get_monitor_ids(self) -> list[str]:
        get_count = self._vtable_func(6, ctypes.HRESULT, ctypes.POINTER(wintypes.UINT))
        get_at = self._vtable_func(5, ctypes.HRESULT, wintypes.UINT, ctypes.POINTER(wintypes.LPWSTR))
        get_rect = self._vtable_func(7, ctypes.HRESULT, wintypes.LPCWSTR, ctypes.POINTER(_RECT))

        count = wintypes.UINT(0)
        hr = get_count(self._ptr, ctypes.byref(count))
        if hr < 0:
            raise OSError(f"GetMonitorDevicePathCount failed: {hr:#x}")

        monitors: list[str] = []
        for idx in range(count.value):
            mon_ptr = wintypes.LPWSTR()
            hr = get_at(self._ptr, idx, ctypes.byref(mon_ptr))
            if hr >= 0 and mon_ptr.value:
                try:
                    mon_id = mon_ptr.value
                    rect = _RECT()
                    rect_hr = get_rect(self._ptr, mon_id, ctypes.byref(rect))
                    # S_OK (0) indicates an attached monitor; S_FALSE (1) is detached.
                    if rect_hr == S_OK:
                        monitors.append(mon_id)
                finally:
                    self._ole32.CoTaskMemFree(mon_ptr)
        return monitors

    def get_wallpaper(self, monitor_id: str | None = None) -> Path | None:
        fn = self._vtable_func(4, ctypes.HRESULT, wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPWSTR))
        wp_ptr = wintypes.LPWSTR()
        hr = fn(self._ptr, monitor_id, ctypes.byref(wp_ptr))
        if wp_ptr.value:
            try:
                val = wp_ptr.value
                return Path(val) if val else None
            finally:
                self._ole32.CoTaskMemFree(wp_ptr)
        if hr < 0:
            raise OSError(f"GetWallpaper failed: {hr:#x}")
        return None

    def set_wallpaper(self, path: Path, monitor_id: str | None = None) -> None:
        fn = self._vtable_func(3, ctypes.HRESULT, wintypes.LPCWSTR, wintypes.LPCWSTR)
        hr = fn(self._ptr, monitor_id, str(Path(path).resolve()))
        if hr < 0:
            raise OSError(f"SetWallpaper failed: {hr:#x}")


class WindowsBackend(DesktopBackend):
    """Windows implementation using IDesktopWallpaper COM, SystemParametersInfoW, and winreg."""

    SUPPORTED_FEATURES = frozenset(
        {"wallpaper", "per_monitor_wallpaper", "accent", "theme_mode", "setting_change_broadcast"}
    )

    def supports(self, feature: str) -> bool:
        return feature in self.SUPPORTED_FEATURES

    def get_monitors(self) -> list[str]:
        with DesktopWallpaperCOM() as com:
            return com.get_monitor_ids()

    def get_wallpaper(self, monitor_id: str | None = None) -> Path | None:
        try:
            with DesktopWallpaperCOM() as com:
                wp = com.get_wallpaper(monitor_id)
                if wp is not None:
                    return wp
                # If monitor_id is None and monitors have distinct wallpapers, S_FALSE yields empty string.
                if monitor_id is None:
                    mons = com.get_monitor_ids()
                    if mons:
                        wp0 = com.get_wallpaper(mons[0])
                        if wp0 is not None:
                            return wp0
        except OSError:
            pass

        # Fallback to SystemParametersInfoW(SPI_GETDESKWALLPAPER)
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.user32.SystemParametersInfoW(SPI_GETDESKWALLPAPER, len(buf), buf, 0):
            if buf.value:
                return Path(buf.value)
        return None

    def set_wallpaper(self, path: Path, monitor_id: str | None = None) -> None:
        resolved = Path(path).resolve()
        if not resolved.exists():
            raise FileNotFoundError(f"Wallpaper file does not exist: {resolved}")

        try:
            with DesktopWallpaperCOM() as com:
                com.set_wallpaper(resolved, monitor_id)
                return
        except OSError:
            if monitor_id is not None:
                raise

        ok = ctypes.windll.user32.SystemParametersInfoW(
            SPI_SETDESKWALLPAPER,
            0,
            str(resolved),
            SPIF_UPDATEINIFILE | SPIF_SENDCHANGE,
        )
        if not ok:
            raise ctypes.WinError()

    def set_accent(self, hex_color: str) -> None:
        abgr = _hex_to_abgr_dword(hex_color)
        argb = _hex_to_argb_dword(hex_color)
        darker = _scale_rgb(_parse_hex_rgb(hex_color), 0.80)
        start_abgr = (0xFF << 24) | (darker[2] << 16) | (darker[1] << 8) | darker[0]
        palette_bytes = _build_accent_palette(hex_color)

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "AccentColor", 0, winreg.REG_DWORD, abgr)
            winreg.SetValueEx(k, "ColorizationColor", 0, winreg.REG_DWORD, argb)
            winreg.SetValueEx(k, "ColorizationAfterglow", 0, winreg.REG_DWORD, argb)
            winreg.SetValueEx(k, "ColorPrevalence", 0, winreg.REG_DWORD, 1)

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent",
            0,
            winreg.KEY_SET_VALUE,
        ) as k:
            winreg.SetValueEx(k, "AccentColorMenu", 0, winreg.REG_DWORD, abgr)
            winreg.SetValueEx(k, "StartColorMenu", 0, winreg.REG_DWORD, start_abgr)
            winreg.SetValueEx(k, "AccentPalette", 0, winreg.REG_BINARY, palette_bytes)

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            0,
            winreg.KEY_SET_VALUE,
        ) as k:
            winreg.SetValueEx(k, "ColorPrevalence", 0, winreg.REG_DWORD, 1)
            # Windows requires SystemUsesLightTheme=0 for taskbar accent coloring to take effect
            winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, 0)

        self.broadcast_setting_change(dwm_argb=argb)

    def set_theme_mode(self, mode: Literal["light", "dark"]) -> None:
        val = 1 if mode == "light" else 0
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            0,
            winreg.KEY_SET_VALUE,
        ) as k:
            winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, val)
            winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, val)

        self.broadcast_setting_change()

    def broadcast_setting_change(self, *, dwm_argb: int | None = None) -> None:
        user32 = ctypes.windll.user32
        result = wintypes.DWORD(0)
        for param in ("ImmersiveColorSet", "WindowsThemeElement"):
            user32.SendMessageTimeoutW(
                HWND_BROADCAST,
                WM_SETTINGCHANGE,
                0,
                param,
                SMTO_ABORTIFHUNG,
                3000,
                ctypes.byref(result),
            )
        if dwm_argb is not None:
            WM_DWMCOLORIZATIONCOLORCHANGED = 0x0320
            user32.SendMessageTimeoutW(
                HWND_BROADCAST,
                WM_DWMCOLORIZATIONCOLORCHANGED,
                dwm_argb,
                1,
                SMTO_ABORTIFHUNG,
                3000,
                ctypes.byref(result),
            )
