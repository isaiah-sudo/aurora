"""Tests for Phase 6 template-driven theme targets (taskbar, Windows Terminal, editor colors.json)."""

from __future__ import annotations

import json
from pathlib import Path

from aurora.palette import contrast_ratio, extract_palette, hex_to_rgb
from aurora.snapshot import JsonFileRegistryStore, SnapshotManager
from aurora.targets.editor import EditorColorsTarget
from aurora.targets.taskbar import TaskbarTarget
from aurora.targets.windows_terminal import WindowsTerminalTarget
from tests.conftest import FakeBackend, make_test_image


def _sample_palette(tmp_path: Path):
    img = make_test_image(tmp_path / "pal.png", bg_rgb=(18, 32, 64), center_rgb=(210, 125, 45))
    return extract_palette(img)


def test_taskbar_target_renders_and_applies(tmp_path: Path) -> None:
    pal = _sample_palette(tmp_path)
    state_dir = tmp_path / "state"
    backend = FakeBackend()
    target = TaskbarTarget(state_dir)

    target.apply(pal, backend)
    assert backend.accent == pal.accent
    assert backend.theme_mode == pal.mode
    reg_text = target.rendered_reg_path.read_text(encoding="utf-8")
    assert "Windows Registry Editor Version 5.00" in reg_text
    assert '"AccentColor"=dword:' in reg_text
    assert '"AppsUseLightTheme"=dword:' in reg_text


def test_windows_terminal_target_schema_and_revert_roundtrip(tmp_path: Path) -> None:
    pal = _sample_palette(tmp_path)
    wt_settings = tmp_path / "settings.json"
    original_content = (
        '{\n'
        '    // User comment should be parsed cleanly\n'
        '    "defaultProfile": "{1234}",\n'
        '    "profiles": { "defaults": { "fontSize": 12, "colorScheme": "Campbell" }, "list": [] },\n'
        '    "schemes": [{ "name": "CustomKeep", "background": "#000000", "foreground": "#ffffff" }]\n'
        '}\n'
    )
    wt_settings.write_text(original_content, encoding="utf-8")

    wp0 = make_test_image(tmp_path / "wp0.png", bg_rgb=(10, 10, 10))
    backend = FakeBackend(initial_wallpaper=wp0)
    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")
    mgr = SnapshotManager(tmp_path / "state", backend, reg_store)
    target = WindowsTerminalTarget(wt_settings)

    mgr.capture_snapshot(target.target_files(), label="before_wt")
    target.apply(pal, backend)

    updated = json.loads(wt_settings.read_text(encoding="utf-8"))
    assert updated["defaultProfile"] == "{1234}"
    assert updated["profiles"]["defaults"]["fontSize"] == 12
    assert updated["profiles"]["defaults"]["colorScheme"] == "Aurora"
    aurora_schemes = [s for s in updated["schemes"] if s["name"] == "Aurora"]
    assert len(aurora_schemes) == 1
    assert any(s["name"] == "CustomKeep" for s in updated["schemes"])

    required_keys = {
        "name", "background", "foreground", "cursorColor", "selectionBackground",
        "black", "red", "green", "yellow", "blue", "purple", "cyan", "white",
        "brightBlack", "brightRed", "brightGreen", "brightYellow",
        "brightBlue", "brightPurple", "brightCyan", "brightWhite",
    }
    assert required_keys.issubset(aurora_schemes[0].keys())
    assert contrast_ratio(hex_to_rgb(aurora_schemes[0]["foreground"]), hex_to_rgb(aurora_schemes[0]["background"])) >= 4.5

    # Revert restores original settings.json byte-for-byte (including comments!)
    rep = mgr.revert("latest")
    assert rep.verified is True
    assert wt_settings.read_text(encoding="utf-8") == original_content


def test_editor_colors_target_creates_and_reverts_when_absent(tmp_path: Path) -> None:
    pal = _sample_palette(tmp_path)
    colors_path = tmp_path / "targets" / "colors.json"
    wp0 = make_test_image(tmp_path / "wp0.png", bg_rgb=(10, 10, 10))
    backend = FakeBackend(initial_wallpaper=wp0)
    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")
    mgr = SnapshotManager(tmp_path / "state", backend, reg_store)
    target = EditorColorsTarget(colors_path)

    mgr.capture_snapshot(target.target_files(), label="before_editor")
    target.apply(pal, backend)
    assert colors_path.exists()
    data = json.loads(colors_path.read_text(encoding="utf-8"))
    assert data["workbench.colorCustomizations"]["editor.background"] == pal.surface
    assert data["workbench.colorCustomizations"]["editor.foreground"] == pal.foreground
    assert data["workbench.colorCustomizations"]["statusBar.background"] == pal.accent

    rep = mgr.revert("latest")
    assert rep.verified is True
    assert not colors_path.exists()
