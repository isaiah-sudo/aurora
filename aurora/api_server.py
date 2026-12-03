"""Local HTTP + SSE API server powering the Electron transparent widgets overlay."""

from __future__ import annotations

import io
import json
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psutil
from PIL import Image

from aurora import __version__
from aurora.aesthetics import index_analyzer
from aurora.config import (
    AuroraConfig,
    load_config,
    prune_default_wallpaper_fallback,
    save_folders_to_config,
)
from aurora.indexer import index_single_image, scan_folders
from aurora.palette import extract_palette
from aurora.safety import (
    FileLock,
    get_foreground_window_state,
    is_fullscreen_app_active,
    send_window_to_bottom,
)
from aurora.snapshot import atomic_write_text

WMO_WEATHER_CODES: dict[int, str] = {
    0: "Clear",
    1: "Mostly Clear",
    2: "Partly Cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Rime Fog",
    51: "Light Drizzle",
    53: "Drizzle",
    55: "Dense Drizzle",
    56: "Freezing Drizzle",
    57: "Freezing Drizzle",
    61: "Light Rain",
    63: "Rain",
    65: "Heavy Rain",
    66: "Freezing Rain",
    67: "Freezing Rain",
    71: "Light Snow",
    73: "Snow",
    75: "Heavy Snow",
    77: "Snow Grains",
    80: "Rain Showers",
    81: "Showers",
    82: "Heavy Showers",
    85: "Snow Showers",
    86: "Heavy Snow Showers",
    95: "Thunderstorm",
    96: "Thunderstorm",
    99: "Severe Thunderstorm",
}

_MEDIA_WORKER_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
while (($line = [Console]::In.ReadLine()) -ne $null) {
    if ($line -eq 'EXIT') { break }
    try {
        $s = $mgr.GetCurrentSession()
        if ($s -ne $null) {
            $props = Await ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
            $pb = $s.GetPlaybackInfo()
            $obj = @{
                title  = $props.Title
                artist = $props.Artist
                album  = $props.AlbumTitle
                app    = $s.SourceAppUserModelId
                status = $pb.PlaybackStatus.ToString()
            }
            [Console]::Out.WriteLine(($obj | ConvertTo-Json -Compress))
        } else {
            [Console]::Out.WriteLine('{"status":"Idle"}')
        }
    } catch {
        [Console]::Out.WriteLine('{"status":"Idle"}')
    }
    [Console]::Out.Flush()
}
"""


class _CacheBox:
    def __init__(self, ttl: float) -> None:
        self.ttl = ttl
        self.expires = 0.0
        self.value: Any = None
        self.lock = threading.Lock()


class _MediaSessionWorker:
    """Persistent hidden PowerShell WinRT SMTC worker (avoids flashing console windows)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None

    def _ensure_started(self) -> subprocess.Popen[str] | None:
        if sys.platform != "win32":
            return None
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _MEDIA_WORKER_PS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        return self._proc

    def query(self, timeout: float = 2.5) -> dict[str, Any]:
        default = {"playing": False, "title": "", "artist": "", "app": "", "status": "Idle"}
        if sys.platform != "win32":
            return default
        with self._lock:
            proc = self._ensure_started()
            if proc is None or proc.stdin is None or proc.stdout is None:
                return default
            result_box: list[str] = []

            def _read() -> None:
                try:
                    proc.stdin.write("POLL\n")
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    if line:
                        result_box.append(line.strip())
                except Exception:
                    pass

            t = threading.Thread(target=_read, daemon=True)
            t.start()
            t.join(timeout=timeout)
            if not result_box:
                self.close()
                return default
            try:
                parsed = json.loads(result_box[0])
            except json.JSONDecodeError:
                return default

            status = str(parsed.get("status") or "Idle")
            raw_app = str(parsed.get("app") or "")
            app_name = raw_app.split("!")[0].removesuffix(".exe").removesuffix(".EXE")
            return {
                "playing": status.lower() == "playing",
                "title": parsed.get("title") or "",
                "artist": parsed.get("artist") or "",
                "app": app_name,
                "status": status,
            }

    def close(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    if self._proc.stdin:
                        try:
                            self._proc.stdin.write("EXIT\n")
                            self._proc.stdin.flush()
                        except Exception:
                            pass
                    self._proc.terminate()
                    self._proc.wait(timeout=1.5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            finally:
                self._proc = None


class AuroraAPIServer:
    """Threaded HTTP + SSE server for widget telemetry, theme state, and config persistence."""

    def __init__(
        self,
        cfg: AuroraConfig,
        *,
        engine: Any | None = None,
        config_path: Path | None = None,
        host: str | None = None,
        port: int | None = None,
    ) -> None:
        self.cfg = cfg
        self.engine = engine
        self.config_path = config_path
        self.host = host or cfg.widgets.api_host
        self.port = cfg.widgets.api_port if port is None else port
        self._subscribers: list[queue.Queue[str]] = []
        self._sub_lock = threading.Lock()
        self._net_lock = threading.Lock()
        self._prev_net = psutil.net_io_counters()
        self._prev_net_ts = time.monotonic()
        self._media_cache = _CacheBox(ttl=5.0)
        self._weather_cache = _CacheBox(ttl=900.0)
        self._geo_cache: tuple[str, float, float] | None = None
        self._fallback_theme_cache: tuple[str, dict[str, Any]] | None = None
        self._theme_cache: tuple[tuple[int, int], dict[str, Any]] | None = None
        self._thumb_cache: dict[tuple[str, int, str], bytes] = {}
        self._thumb_lock = threading.Lock()
        self._media_worker = _MediaSessionWorker()
        self._stop_event = threading.Event()
        self._sched_thread: threading.Thread | None = None
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def bound_port(self) -> int:
        if self._httpd is None:
            return self.port
        return int(self._httpd.server_address[1])

    def widgets_config_path(self) -> Path:
        return self.cfg.state_dir / "widgets.json"

    def _live_fallback_theme(self) -> dict[str, Any] | None:
        if self.engine is None:
            return None
        try:
            wp = self.engine.backend.get_wallpaper(None)
        except Exception:
            wp = None
        if wp is None or not Path(wp).exists():
            return None
        wp_str = str(Path(wp).resolve())
        if self._fallback_theme_cache and self._fallback_theme_cache[0] == wp_str:
            return self._fallback_theme_cache[1]
        try:
            pal = extract_palette(Path(wp_str))
            payload = {
                "path": wp_str,
                "palette": pal.to_dict(),
                "mood_tags": ["current-desktop"],
                "aesthetic_score": None,
                "applied_at": "",
            }
            self._fallback_theme_cache = (wp_str, payload)
            return payload
        except Exception:
            return None

    def read_theme_payload(self) -> dict[str, Any]:
        theme_file = self.cfg.state_dir / "current_theme.json"
        pending_file = self.cfg.state_dir / "pending_candidate.json"
        theme_mtime = theme_file.stat().st_mtime_ns if theme_file.exists() else 0
        pending_mtime = pending_file.stat().st_mtime_ns if pending_file.exists() else 0
        mtime_key = (theme_mtime, pending_mtime)
        if self._theme_cache is not None and self._theme_cache[0] == mtime_key:
            return self._theme_cache[1]

        active: dict[str, Any] = {}
        pending: dict[str, Any] | None = None
        if theme_mtime:
            try:
                active = json.loads(theme_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                active = {}
        if not active or "palette" not in active:
            fb = self._live_fallback_theme()
            if fb is not None:
                active = fb
        if pending_mtime:
            try:
                pending = json.loads(pending_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pending = None

        if "palette" not in active:
            active["palette"] = {
                "accent": "#3b82f6",
                "secondary": "#8b5cf6",
                "surface": "#111827",
                "foreground": "#f8fafc",
                "on_accent": "#ffffff",
                "mode": "dark",
            }
        result = {"active": active, "pending": pending}
        self._theme_cache = (mtime_key, result)
        return result

    def read_sysmon(self) -> dict[str, Any]:
        cpu = psutil.cpu_percent(interval=None)
        vm = psutil.virtual_memory()
        with self._net_lock:
            now = time.monotonic()
            cur = psutil.net_io_counters()
            dt = max(0.05, now - self._prev_net_ts)
            rx_kbps = ((cur.bytes_recv - self._prev_net.bytes_recv) / 1024.0) / dt
            tx_kbps = ((cur.bytes_sent - self._prev_net.bytes_sent) / 1024.0) / dt
            self._prev_net = cur
            self._prev_net_ts = now
        return {
            "cpu_percent": round(cpu, 1),
            "ram_percent": round(vm.percent, 1),
            "ram_used_gb": round(vm.used / (1024**3), 2),
            "ram_total_gb": round(vm.total / (1024**3), 2),
            "net_rx_kbps": round(max(0.0, rx_kbps), 1),
            "net_tx_kbps": round(max(0.0, tx_kbps), 1),
        }

    def read_media(self) -> dict[str, Any]:
        with self._media_cache.lock:
            now = time.monotonic()
            if self._media_cache.value is not None and now < self._media_cache.expires:
                return self._media_cache.value
            data = self._media_worker.query()
            self._media_cache.value = data
            self._media_cache.expires = now + self._media_cache.ttl
            return data

    def _resolve_weather_location(self) -> tuple[str, float, float]:
        wcfg = self.cfg.widgets
        is_default = wcfg.weather_location == "Seattle" and abs(wcfg.weather_lat - 47.6062) < 1e-3
        if not is_default:
            return wcfg.weather_location, wcfg.weather_lat, wcfg.weather_lon
        if self._geo_cache is not None:
            return self._geo_cache
        try:
            with urllib.request.urlopen(
                "http://ip-api.com/json/?fields=status,city,lat,lon",
                timeout=2.5,
            ) as resp:
                geo = json.loads(resp.read().decode("utf-8"))
                if geo.get("status") == "success" and geo.get("city"):
                    self._geo_cache = (str(geo["city"]), float(geo["lat"]), float(geo["lon"]))
                    return self._geo_cache
        except Exception:
            pass
        return wcfg.weather_location, wcfg.weather_lat, wcfg.weather_lon

    def read_weather(self) -> dict[str, Any]:
        with self._weather_cache.lock:
            now = time.monotonic()
            if self._weather_cache.value is not None and now < self._weather_cache.expires:
                return self._weather_cache.value

            loc_name, lat, lon = self._resolve_weather_location()
            qs = urllib.parse.urlencode(
                {
                    "latitude": lat,
                    "longitude": lon,
                    "current": "temperature_2m,weather_code",
                    "temperature_unit": "celsius",
                }
            )
            data: dict[str, Any] = {
                "available": False,
                "location": loc_name,
                "temp_c": None,
                "temp_f": None,
                "weather_code": None,
                "condition": "Unavailable",
            }
            for scheme in ("https", "http"):
                url = f"{scheme}://api.open-meteo.com/v1/forecast?{qs}"
                try:
                    with urllib.request.urlopen(url, timeout=3.0) as resp:
                        payload = json.loads(resp.read().decode("utf-8"))
                        cur = payload.get("current", {})
                        temp_c = cur.get("temperature_2m")
                        code = cur.get("weather_code")
                        temp_f = round((float(temp_c) * 9.0 / 5.0) + 32.0) if temp_c is not None else None
                        cond = WMO_WEATHER_CODES.get(int(code), "Clear") if code is not None else "Clear"
                        data = {
                            "available": temp_c is not None,
                            "location": loc_name,
                            "temp_c": temp_c,
                            "temp_f": temp_f,
                            "weather_code": code,
                            "condition": cond,
                        }
                        break
                except Exception:
                    continue
            self._weather_cache.value = data
            self._weather_cache.expires = now + self._weather_cache.ttl
            return data

    def read_widgets_config(self) -> dict[str, Any]:
        p = self.widgets_config_path()
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass
        return {"grid_size": self.cfg.widgets.grid_size, "widgets": {}}

    def write_widgets_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        atomic_write_text(self.widgets_config_path(), json.dumps(payload, indent=2))
        return payload

    def read_status(self) -> dict[str, Any]:
        image_count = 0
        paused = False
        cur_id = None
        has_baseline = False
        latest_snapshot = None
        if self.engine is not None:
            image_count = len(self.engine.db.list_active_images())
            paused = self.engine.db.get_kv("paused") == "1"
            cur_id = self.engine.db.get_kv("current_image_id")
            has_baseline = self.engine.snapshots.has_baseline()
            latest = self.engine.snapshots.latest_snapshot_dir()
            latest_snapshot = latest.name if latest else None
        else:
            has_baseline = (self.cfg.snapshots_dir / "baseline" / "manifest.json").exists()
        return {
            "version": __version__,
            "image_count": image_count,
            "folders": [str(f) for f in self.cfg.folders],
            "mode": self.cfg.selection.mode,
            "paused": paused,
            "dry_run": self.cfg.dry_run,
            "has_baseline": has_baseline,
            "latest_snapshot": latest_snapshot,
            "current_image_id": cur_id,
        }

    def list_images(self) -> list[dict[str, Any]]:
        if self.engine is None:
            return []
        items: list[dict[str, Any]] = []
        for row in self.engine.db.list_active_images():
            accent = None
            if row.get("palette_json"):
                try:
                    accent = json.loads(row["palette_json"]).get("accent")
                except json.JSONDecodeError:
                    accent = None
            moods: list[str] = []
            if row.get("mood_tags_json"):
                try:
                    moods = json.loads(row["mood_tags_json"])
                except json.JSONDecodeError:
                    moods = []
            items.append(
                {
                    "id": int(row["id"]),
                    "name": Path(row["path"]).name,
                    "path": row["path"],
                    "aesthetic_score": row.get("aesthetic_score"),
                    "favorite": bool(row.get("favorite")),
                    "mood_tags": moods,
                    "accent": accent,
                }
            )
        return items

    def update_folders(self, action: str, folder_path: str | None = None) -> dict[str, Any]:
        if self.engine is None:
            return {"ok": False, "error": "Engine not attached"}
        folders = [Path(f).resolve() for f in self.cfg.folders]
        if action == "add" and folder_path:
            target = Path(folder_path).resolve()
            if target not in folders:
                folders.append(target)
            folders = prune_default_wallpaper_fallback(folders)
        elif action == "remove" and folder_path:
            target = Path(folder_path).resolve()
            folders = [f for f in folders if f != target]

        if self.config_path is not None and action in {"add", "remove"}:
            save_folders_to_config(self.config_path, folders)
            reloaded = load_config(self.config_path, dry_run=self.cfg.dry_run)
            self.cfg.folders = reloaded.folders
            self.engine.cfg.folders = reloaded.folders
        else:
            self.cfg.folders = folders
            self.engine.cfg.folders = folders

        with FileLock(self.cfg.lockfile_path, timeout=10.0):
            stats = scan_folders(self.engine.db, self.cfg.folders, analyzer=index_analyzer)
            if action in {"add", "remove"}:
                (self.cfg.state_dir / "pending_candidate.json").unlink(missing_ok=True)
                self.engine.prepare_candidate()

        return {
            "ok": True,
            "scanned": stats.scanned_files,
            "added": stats.added,
            "status": self.read_status(),
            "theme": self.read_theme_payload(),
        }

    def update_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        if "mode" in body and body["mode"] in {"curated", "random"}:
            self.cfg.selection.mode = body["mode"]
            if self.engine is not None:
                self.engine.cfg.selection.mode = body["mode"]
        if "dry_run" in body:
            self.cfg.dry_run = bool(body["dry_run"])
            if self.engine is not None:
                self.engine.cfg.dry_run = bool(body["dry_run"])
        if "paused" in body and self.engine is not None:
            self.engine.db.set_kv("paused", "1" if body["paused"] else "0")
        return {"ok": True, "status": self.read_status()}

    def _scheduler_loop(self) -> None:
        import random

        rot = self.cfg.rotation
        while not self._stop_event.is_set():
            wait_sec = random.uniform(rot.min_interval_minutes * 60.0, rot.max_interval_minutes * 60.0)
            if self._stop_event.wait(timeout=wait_sec):
                break
            if self.engine is None:
                continue
            if self.engine.db.get_kv("paused") == "1":
                continue
            if rot.skip_fullscreen and is_fullscreen_app_active():
                continue
            try:
                with FileLock(self.cfg.lockfile_path, timeout=10.0):
                    self.engine.apply_next()
            except Exception:
                pass

    def publish_theme_event(self, payload: dict[str, Any]) -> None:
        msg = f"event: theme\ndata: {json.dumps(payload)}\n\n"
        with self._sub_lock:
            for q in list(self._subscribers):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    pass

    def _build_handler(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, code: int, obj: Any) -> None:
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self) -> None:
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                path = urllib.parse.urlparse(self.path).path
                if path == "/api/theme":
                    self._send_json(200, api.read_theme_payload())
                elif path == "/api/status":
                    self._send_json(200, api.read_status())
                elif path == "/api/fullscreen":
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    raw_hwnd = qs.get("exclude_hwnd", [None])[0]
                    exclude_hwnd: int | None = None
                    if raw_hwnd is not None:
                        try:
                            exclude_hwnd = int(raw_hwnd)
                        except ValueError:
                            exclude_hwnd = None
                    self._send_json(200, get_foreground_window_state(exclude_hwnd=exclude_hwnd))
                elif path == "/api/sysmon":
                    self._send_json(200, api.read_sysmon())
                elif path == "/api/media":
                    self._send_json(200, api.read_media())
                elif path == "/api/weather":
                    self._send_json(200, api.read_weather())
                elif path == "/api/widgets/config":
                    self._send_json(200, api.read_widgets_config())
                elif path == "/api/images":
                    self._send_json(200, {"images": api.list_images()})
                elif path == "/api/image-thumb":
                    if api.engine is None:
                        self._send_json(404, {"error": "No image available"})
                        return
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    raw_id = qs.get("id", [None])[0]
                    try:
                        img_id = int(raw_id) if raw_id is not None else -1
                    except ValueError:
                        img_id = -1
                    row = api.engine.db.get_image_by_id(img_id) if img_id > 0 else None
                    wp_path = row.get("path") if row else None
                    if not wp_path or not Path(wp_path).exists():
                        self._send_json(404, {"error": "Image not found"})
                        return
                    try:
                        p = Path(wp_path)
                        cache_key = (str(p), p.stat().st_mtime_ns, "240x150")
                        with api._thumb_lock:
                            raw = api._thumb_cache.get(cache_key)
                        if raw is None:
                            with Image.open(p) as im:
                                im = im.convert("RGB")
                                im.thumbnail((240, 150))
                                buf = io.BytesIO()
                                im.save(buf, format="JPEG", quality=80)
                                raw = buf.getvalue()
                            with api._thumb_lock:
                                if len(api._thumb_cache) >= 64:
                                    api._thumb_cache.pop(next(iter(api._thumb_cache)))
                                api._thumb_cache[cache_key] = raw
                        self.send_response(200)
                        self.send_header("Content-Type", "image/jpeg")
                        self.send_header("Content-Length", str(len(raw)))
                        self.send_header("Cache-Control", "max-age=3600")
                        self.send_header("Access-Control-Allow-Origin", "*")
                        self.end_headers()
                        self.wfile.write(raw)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                elif path in {"/api/wallpaper-thumb", "/api/candidate-thumb"}:
                    payload = api.read_theme_payload()
                    target_obj = payload["pending"] if path == "/api/candidate-thumb" else payload["active"]
                    wp_path = (target_obj or {}).get("path")
                    if not wp_path or not Path(wp_path).exists():
                        self._send_json(404, {"error": "No wallpaper available"})
                        return
                    try:
                        p = Path(wp_path)
                        cache_key = (str(p), p.stat().st_mtime_ns, "640x400")
                        with api._thumb_lock:
                            raw = api._thumb_cache.get(cache_key)
                        if raw is None:
                            with Image.open(p) as im:
                                im = im.convert("RGB")
                                im.thumbnail((640, 400))
                                buf = io.BytesIO()
                                im.save(buf, format="JPEG", quality=88)
                                raw = buf.getvalue()
                            with api._thumb_lock:
                                if len(api._thumb_cache) >= 64:
                                    api._thumb_cache.pop(next(iter(api._thumb_cache)))
                                api._thumb_cache[cache_key] = raw
                        self.send_response(200)
                        self.send_header("Content-Type", "image/jpeg")
                        self.send_header("Content-Length", str(len(raw)))
                        self.send_header("Access-Control-Allow-Origin", "*")
                        self.end_headers()
                        self.wfile.write(raw)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                elif path == "/api/events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    q: queue.Queue[str] = queue.Queue(maxsize=16)
                    with api._sub_lock:
                        api._subscribers.append(q)
                    theme_file = api.cfg.state_dir / "current_theme.json"
                    last_mtime = theme_file.stat().st_mtime_ns if theme_file.exists() else 0
                    last_keepalive = time.monotonic()
                    try:
                        init = f"event: theme\ndata: {json.dumps(api.read_theme_payload())}\n\n"
                        self.wfile.write(init.encode("utf-8"))
                        self.wfile.flush()
                        while not api._stop_event.is_set():
                            try:
                                msg = q.get(timeout=5.0)
                                self.wfile.write(msg.encode("utf-8"))
                                self.wfile.flush()
                            except queue.Empty:
                                cur_mtime = theme_file.stat().st_mtime_ns if theme_file.exists() else 0
                                if cur_mtime != last_mtime:
                                    last_mtime = cur_mtime
                                    ev = f"event: theme\ndata: {json.dumps(api.read_theme_payload())}\n\n"
                                    self.wfile.write(ev.encode("utf-8"))
                                    self.wfile.flush()
                                elif (time.monotonic() - last_keepalive) >= 15.0:
                                    last_keepalive = time.monotonic()
                                    self.wfile.write(b": keepalive\n\n")
                                    self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        with api._sub_lock:
                            if q in api._subscribers:
                                api._subscribers.remove(q)
                else:
                    self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:
                path = urllib.parse.urlparse(self.path).path
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except json.JSONDecodeError:
                    self._send_json(400, {"error": "Invalid JSON"})
                    return

                if path == "/api/widgets/config":
                    saved = api.write_widgets_config(body)
                    self._send_json(200, saved)
                    return

                if path == "/api/overlay/send-to-back":
                    hwnd = body.get("hwnd")
                    ok = send_window_to_bottom(int(hwnd)) if isinstance(hwnd, int) and hwnd > 0 else False
                    self._send_json(200, {"ok": ok})
                    return

                if api.engine is None:
                    self._send_json(503, {"error": "Engine not attached"})
                    return

                if path == "/api/actions/next":
                    prev_dry = api.engine.cfg.dry_run
                    if "dry_run" in body:
                        api.engine.cfg.dry_run = bool(body["dry_run"])
                    try:
                        with FileLock(api.cfg.lockfile_path, timeout=10.0):
                            res = api.engine.apply_next(respect_debounce=False, respect_fullscreen=False)
                    finally:
                        api.engine.cfg.dry_run = prev_dry
                    self._send_json(
                        200,
                        {
                            "ok": res is not None,
                            "dry_run": bool(res.dry_run) if res else False,
                            "theme": api.read_theme_payload(),
                            "status": api.read_status(),
                        },
                    )
                elif path == "/api/actions/apply":
                    image_id = body.get("image_id")
                    raw_path = body.get("path")
                    row: dict[str, Any] | None = None
                    try:
                        with FileLock(api.cfg.lockfile_path, timeout=10.0):
                            if image_id is not None:
                                row = api.engine.db.get_image_by_id(int(image_id))
                            elif raw_path:
                                row = index_single_image(api.engine.db, Path(str(raw_path)), analyzer=index_analyzer)
                    except FileNotFoundError as exc:
                        self._send_json(404, {"ok": False, "error": str(exc)})
                        return
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                        return

                    if not row or row.get("missing"):
                        self._send_json(404, {"ok": False, "error": "Image not found"})
                        return

                    prev_dry = api.engine.cfg.dry_run
                    if "dry_run" in body:
                        api.engine.cfg.dry_run = bool(body["dry_run"])
                    try:
                        with FileLock(api.cfg.lockfile_path, timeout=10.0):
                            res = api.engine.apply_image(
                                row,
                                mode="manual",
                                respect_debounce=False,
                                respect_fullscreen=False,
                            )
                    finally:
                        api.engine.cfg.dry_run = prev_dry
                    self._send_json(
                        200,
                        {
                            "ok": res is not None,
                            "dry_run": bool(res.dry_run) if res else False,
                            "theme": api.read_theme_payload(),
                            "status": api.read_status(),
                        },
                    )
                elif path == "/api/actions/prepare":
                    cand = api.engine.prepare_candidate()
                    self._send_json(200, {"ok": cand is not None, "candidate": cand, "theme": api.read_theme_payload()})
                elif path == "/api/actions/veto":
                    cand = api.engine.veto_candidate()
                    self._send_json(200, {"ok": True, "candidate": cand, "theme": api.read_theme_payload()})
                elif path == "/api/actions/keep":
                    cur_id = api.engine.db.get_kv("current_image_id")
                    if cur_id:
                        api.engine.db.set_favorite(int(cur_id), True)
                    self._send_json(200, {"ok": bool(cur_id)})
                elif path == "/api/folders":
                    res = api.update_folders(str(body.get("action", "reindex")), body.get("path"))
                    self._send_json(200, res)
                elif path == "/api/settings":
                    res = api.update_settings(body)
                    self._send_json(200, res)
                elif path == "/api/actions/revert":
                    which = body.get("which", "latest")
                    with FileLock(api.cfg.lockfile_path, timeout=10.0):
                        rep = api.engine.snapshots.revert(which=which, dry_run=api.cfg.dry_run)
                        if which == "baseline" and not api.cfg.dry_run:
                            api.engine.db.set_kv("paused", "1")
                    api.publish_theme_event(api.read_theme_payload())
                    self._send_json(
                        200,
                        {
                            "ok": rep.verified,
                            "snapshot_id": rep.snapshot_id,
                            "theme": api.read_theme_payload(),
                            "status": api.read_status(),
                        },
                    )
                else:
                    self._send_json(404, {"error": "Not found"})

        return Handler

    def start(self, *, start_scheduler: bool = False) -> None:
        self._stop_event.clear()
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        self._httpd = ThreadingHTTPServer((self.host, self.port), self._build_handler())
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        if start_scheduler and self.engine is not None:
            self._sched_thread = threading.Thread(target=self._scheduler_loop, daemon=True)
            self._sched_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._media_worker.close()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._sched_thread is not None:
            self._sched_thread.join(timeout=2.0)
            self._sched_thread = None
