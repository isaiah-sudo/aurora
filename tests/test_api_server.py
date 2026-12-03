"""Tests for Phase 5 local widgets HTTP + SSE API server."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

from aurora.api_server import AuroraAPIServer
from aurora.config import AuroraConfig
from tests.conftest import make_test_image


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=3.0) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


def test_api_server_endpoints_and_config_roundtrip(tmp_path: Path) -> None:
    wp = make_test_image(tmp_path / "wp.png", bg_rgb=(20, 40, 80), center_rgb=(200, 120, 40))
    cfg = AuroraConfig(folders=[], state_dir=tmp_path / "state")
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    (cfg.state_dir / "current_theme.json").write_text(
        json.dumps(
            {
                "path": str(wp),
                "palette": {
                    "accent": "#cc6622",
                    "secondary": "#3366aa",
                    "surface": "#101622",
                    "foreground": "#f4f6fa",
                    "on_accent": "#ffffff",
                    "mode": "dark",
                },
                "mood_tags": ["warm-vivid"],
                "aesthetic_score": 0.82,
            }
        ),
        encoding="utf-8",
    )

    srv = AuroraAPIServer(cfg, host="127.0.0.1", port=0)
    srv.start()
    try:
        base = f"http://127.0.0.1:{srv.bound_port}"

        theme = _get_json(f"{base}/api/theme")
        assert theme["active"]["palette"]["accent"] == "#cc6622"

        sysmon = _get_json(f"{base}/api/sysmon")
        assert "cpu_percent" in sysmon and "ram_percent" in sysmon

        fs_state = _get_json(f"{base}/api/fullscreen")
        assert set(fs_state.keys()) == {"fullscreen", "maximized_primary", "background_overlay"}
        assert all(isinstance(v, bool) for v in fs_state.values())

        req_back = urllib.request.Request(
            f"{base}/api/overlay/send-to-back",
            data=json.dumps({"hwnd": 0}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_back, timeout=3.0) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8")) == {"ok": False}

        with urllib.request.urlopen(f"{base}/api/wallpaper-thumb", timeout=3.0) as resp:
            assert resp.status == 200
            assert resp.headers.get("Content-Type") == "image/jpeg"
            assert len(resp.read()) > 100

        # Config POST + GET round-trip
        new_cfg = {"grid_size": 16, "widgets": {"clock": {"enabled": False, "x": 64, "y": 64, "opacity": 0.8}}}
        req = urllib.request.Request(
            f"{base}/api/widgets/config",
            data=json.dumps(new_cfg).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            assert resp.status == 200
        loaded = _get_json(f"{base}/api/widgets/config")
        assert loaded["widgets"]["clock"]["enabled"] is False
        assert loaded["widgets"]["clock"]["x"] == 64

        # SSE stream responds with text/event-stream and initial theme event
        with urllib.request.urlopen(f"{base}/api/events", timeout=3.0) as resp:
            assert resp.status == 200
            assert "text/event-stream" in resp.headers.get("Content-Type", "")
            first_line = resp.readline().decode("utf-8")
            assert first_line.startswith("event: theme")
    finally:
        srv.stop()


def test_api_server_status_folders_and_settings(tmp_path: Path) -> None:
    from aurora.config import ensure_default_config
    from aurora.db import AuroraDB
    from aurora.engine import AuroraEngine
    from aurora.snapshot import JsonFileRegistryStore
    from tests.conftest import FakeBackend

    walls = tmp_path / "walls"
    make_test_image(walls / "w1.png", bg_rgb=(20, 50, 110), center_rgb=(220, 130, 45))
    wp0 = make_test_image(tmp_path / "orig.png", bg_rgb=(10, 10, 10))
    cfg_path = ensure_default_config(tmp_path / "config.toml", starter_folders=[])
    cfg = AuroraConfig(folders=[], state_dir=tmp_path / "state")
    backend = FakeBackend(initial_wallpaper=wp0)
    reg_store = JsonFileRegistryStore(tmp_path / "reg.json")

    with AuroraDB(cfg.db_path) as db:
        engine = AuroraEngine(cfg, db, backend, registry_store=reg_store)
        srv = AuroraAPIServer(cfg, engine=engine, config_path=cfg_path, host="127.0.0.1", port=0)
        srv.start()
        try:
            base = f"http://127.0.0.1:{srv.bound_port}"
            st = _get_json(f"{base}/api/status")
            assert st["has_baseline"] is True
            assert st["image_count"] == 0

            # Add folder via /api/folders
            req_add = urllib.request.Request(
                f"{base}/api/folders",
                data=json.dumps({"action": "add", "path": str(walls)}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_add, timeout=5.0) as resp:
                add_res = json.loads(resp.read().decode("utf-8"))
            assert add_res["ok"] is True
            assert add_res["status"]["image_count"] == 1

            # Update mode & paused via /api/settings
            req_set = urllib.request.Request(
                f"{base}/api/settings",
                data=json.dumps({"mode": "random", "paused": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_set, timeout=5.0) as resp:
                set_res = json.loads(resp.read().decode("utf-8"))
            assert set_res["status"]["mode"] == "random"
            assert set_res["status"]["paused"] is True

            # List indexed images and fetch thumbnail
            imgs = _get_json(f"{base}/api/images")["images"]
            assert len(imgs) == 1
            img_id = imgs[0]["id"]
            with urllib.request.urlopen(f"{base}/api/image-thumb?id={img_id}", timeout=5.0) as resp:
                assert resp.status == 200
                assert resp.headers.get("Content-Type") == "image/jpeg"
                assert len(resp.read()) > 50

            # Apply by image_id
            req_apply_id = urllib.request.Request(
                f"{base}/api/actions/apply",
                data=json.dumps({"image_id": img_id}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_apply_id, timeout=5.0) as resp:
                apply_res = json.loads(resp.read().decode("utf-8"))
            assert apply_res["ok"] is True

            # Apply an unindexed photo by path
            custom_wp = make_test_image(tmp_path / "custom.png", bg_rgb=(30, 80, 60), center_rgb=(210, 180, 70))
            req_apply_path = urllib.request.Request(
                f"{base}/api/actions/apply",
                data=json.dumps({"path": str(custom_wp)}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_apply_path, timeout=5.0) as resp:
                apply_path_res = json.loads(resp.read().decode("utf-8"))
            assert apply_path_res["ok"] is True
            assert apply_path_res["status"]["image_count"] == 2
        finally:
            srv.stop()

