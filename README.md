# Aurora

**Aurora** is a Windows-primary desktop wallpaper and palette-driven theme rotator (with a stubbed macOS backend behind the same `DesktopBackend` interface), featuring first-class aesthetic scoring, a transparent always-on-top Electron widget overlay, Jinja2 template-driven theme targets, and crash-safe one-click full revert.

## Run It in One Click / One Command

- **Windows Installer**: Run [`dist\Aurora Setup 1.0.0.exe`](dist/Aurora%20Setup%201.0.0.exe) to install Aurora with Desktop & Start Menu shortcuts and an uninstaller, or run [`dist\win-unpacked\Aurora.exe`](dist/win-unpacked/Aurora.exe) directly.
- **Double-click [`Aurora.bat`](Aurora.bat)** in Explorer — launches `Aurora.exe` if built, or the Electron Control Center + desktop widgets directly in dev mode.
- **Build the Installer Yourself**:
  ```powershell
  powershell -ExecutionPolicy Bypass -File scripts/build_installer.ps1
  ```
- **Quick CLI & Emergency Revert shortcuts**:
  ```powershell
  .\Aurora.bat backup             # Save & verify baseline backup of your current desktop first
  .\Aurora.bat --dry-run next     # Preview what would be applied without modifying desktop
  .\Aurora.bat next               # Apply next wallpaper + theme immediately
  .\Revert-Aurora.bat             # One-click revert to your original baseline setup (any time)
  .\Aurora.bat revert --latest    # Atomically restore previous snapshot & verify diff
  .\Aurora.bat revert --baseline  # Restore pre-Aurora setup captured at first run
  .\Aurora.bat status             # Show indexed images and snapshot status
  ```

## Architecture

- **Backends (`aurora/backends/`)**:
  - `DesktopBackend` (`base.py`): unified interface (`set_wallpaper`, `get_wallpaper`, `get_monitors`, `set_accent`, `set_theme_mode`, `supports`, `broadcast_setting_change`).
  - `WindowsBackend` (`windows.py`): pure `ctypes` `IDesktopWallpaper` COM for per-monitor wallpaper, `SystemParametersInfoW` fallback, `winreg` DWM/Personalize accent & light/dark mode, and `SendMessageTimeoutW(WM_SETTINGCHANGE)`.
  - `MacOSBackend` (`macos.py`): stubbed behind the same interface.
- **Indexing & Aesthetic Bias (`aurora/db.py`, `aurora/indexer.py`, `aurora/aesthetics.py`, `aurora/selector.py`)**:
  - SQLite index with `mtime` + size incremental rescan.
  - Precomputed k-means (`k=8`) palette + aesthetic score at index time: color harmony (analogous/complementary), dynamic contrast, central saliency, detail energy, and monochrome/muddy penalties.
  - Mood tags (`cool-calm`, `warm-vivid`, `muted-soft`, `high-contrast-dramatic`) with preferred mood weights and time-of-day bias (cooler/calmer in evening/night).
  - Curated mode (thresholded + weighted by favorites, recent, long-unseen, mood) and raw random mode, with a no-repeat window.
- **Palette & Contrast Safety (`aurora/palette.py`, `aurora/safety.py`)**:
  - 8% border-cropped, downscaled k-means (`k=8`) scored by `population * saturation`.
  - Saturation clamped to `[0.35, 0.75]`, lightness clamped to `[0.40, 0.65]`, accent/surface `ΔL >= 0.2` (reject & re-pick if violated), WCAG `>= 4.5:1` foreground contrast, and automatic light/dark mode from average image lightness.
  - PID lockfile, debouncer, fullscreen foreground app detection, `--dry-run`, and pre-commit contrast assertions with abort-to-previous on failure.
- **Crash-Safe Snapshots & Revert (`aurora/snapshot.py`)**:
  - Before every apply, atomically snapshots copied wallpaper file(s), target config files, DWM/Personalize registry `.reg` export + values JSON, and `manifest.json` to `state/snapshots/<timestamp>/` (and captures `state/snapshots/baseline/` once on first run).
  - `aurora revert --latest` and `aurora revert --baseline` restore atomically from disk with zero in-memory state required, re-broadcast `WM_SETTINGCHANGE`, and diff post-revert state against the manifest (failing loudly on mismatch).
- **Theme Targets (`aurora/targets/`, `aurora/templates/`)**:
  - Jinja2-rendered `taskbar_accent.reg`, Windows Terminal `"Aurora"` color scheme (`settings.json`), and editor `colors.json`.
- **Tray, Hotkey & Widgets (`aurora/tray.py`, `aurora/hotkey.py`, `aurora/api_server.py`, `widgets/`)**:
  - System tray with 4-swatch icon, candidate swatch preview/veto dialog, pause/next/keep/mode/revert actions, and Win32 `RegisterHotKey` (`ctrl+alt+right`).
  - Transparent always-on-top Electron overlay (`Clock + Date`, `System Monitor`, `Now Playing`, `Weather`, `Current Theme`) with grid-snapped drag/resize, per-widget opacity & enable/disable, and WCAG contrast auto-adjustment.

## Why Electron for the Widget Overlay (vs. Tauri)

Aurora uses **Electron** (`widgets/`) instead of Tauri:
1. **Toolchain availability**: Node.js v24 + npm are available out of the box without requiring a Rust/Cargo toolchain.
2. **Transparent click-through on Windows**: `BrowserWindow({ transparent: true, frame: false, alwaysOnTop: true })` with `setIgnoreMouseEvents(true, { forward: true })` provides reliable per-widget hover hit-testing over a transparent desktop overlay.
3. **Instant CSS custom-property theming**: SSE events from `aurora/api_server.py` update widget tokens and contrast-adjusted colors immediately.

## Quickstart

```powershell
# 1. Create & activate virtualenv
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"

# 2. Install Electron overlay dependencies
cd widgets; npm install; cd ..

# 3. Configure folders
copy config.example.toml config.toml

# 4. Index, preview dry-run, apply, or launch tray/widgets
.\.venv\Scripts\aurora --config config.toml index
.\.venv\Scripts\aurora --config config.toml --dry-run next
.\.venv\Scripts\aurora --config config.toml next
.\.venv\Scripts\aurora --config config.toml revert --latest
.\.venv\Scripts\aurora --config config.toml revert --baseline
.\.venv\Scripts\aurora --config config.toml tray
.\.venv\Scripts\aurora --config config.toml widgets
```

## Running Tests

```powershell
.\.venv\Scripts\pytest -v
node --test widgets/test/widgets.test.mjs
```
