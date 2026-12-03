"""Crash-safe snapshot capture and atomic verified revert system."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from aurora.backends.base import DesktopBackend

if sys.platform == "win32":
    import winreg


class RevertVerificationError(RuntimeError):
    """Raised when post-revert state differs from the snapshot manifest."""

    def __init__(self, diffs: list[str]) -> None:
        self.diffs = diffs
        super().__init__("Post-revert verification failed:\n" + "\n".join(f" - {d}" for d in diffs))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(target: Path, data: bytes) -> None:
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def atomic_write_text(target: Path, text: str, encoding: str = "utf-8") -> None:
    atomic_write_bytes(target, text.encode(encoding))


TRACKED_REGISTRY_KEYS: list[tuple[str, str, list[str]]] = [
    (
        "HKCU",
        r"Software\Microsoft\Windows\DWM",
        ["AccentColor", "ColorizationColor", "ColorizationAfterglow", "ColorPrevalence"],
    ),
    (
        "HKCU",
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent",
        ["AccentColorMenu", "StartColorMenu", "AccentPalette"],
    ),
    (
        "HKCU",
        r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ["AppsUseLightTheme", "SystemUsesLightTheme", "ColorPrevalence"],
    ),
    (
        "HKCU",
        r"Control Panel\Desktop",
        ["WallpaperStyle", "TileWallpaper"],
    ),
]


class RegistryStore(ABC):
    """Abstraction over Windows registry keys for DWM/colorization/personalization."""

    @abstractmethod
    def read_tracked(self) -> dict[str, dict[str, dict[str, Any] | None]]:
        """Read all tracked registry values. Missing values map to None."""

    @abstractmethod
    def write_tracked(self, state: dict[str, dict[str, dict[str, Any] | None]]) -> None:
        """Restore tracked registry values (deleting values that were None)."""

    @abstractmethod
    def export_reg_file(self, dest_path: Path) -> None:
        """Export tracked registry keys as a .reg file."""


def _format_reg_export(state: dict[str, dict[str, dict[str, Any] | None]]) -> str:
    lines = ["Windows Registry Editor Version 5.00", ""]
    for key_path, values in state.items():
        lines.append(f"[{key_path}]")
        for val_name, entry in values.items():
            if entry is None:
                continue
            vtype = entry["type"]
            val = entry["value"]
            if vtype == "DWORD":
                lines.append(f'"{val_name}"=dword:{int(val):08x}')
            elif vtype == "BINARY":
                hex_pairs = ",".join(f"{b:02x}" for b in bytes.fromhex(str(val)))
                lines.append(f'"{val_name}"=hex:{hex_pairs}')
            else:
                escaped = str(val).replace("\\", "\\\\").replace('"', '\\"')
                lines.append(f'"{val_name}"="{escaped}"')
        lines.append("")
    return "\r\n".join(lines)


class WindowsRegistryStore(RegistryStore):
    """Live Windows registry store using winreg and reg.exe."""

    def read_tracked(self) -> dict[str, dict[str, dict[str, Any] | None]]:
        if sys.platform != "win32":
            return {}
        out: dict[str, dict[str, dict[str, Any] | None]] = {}
        for hive_name, subkey, names in TRACKED_REGISTRY_KEYS:
            full_key = f"HKEY_CURRENT_USER\\{subkey}"
            out[full_key] = {}
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ) as k:
                    for name in names:
                        try:
                            val, reg_type = winreg.QueryValueEx(k, name)
                            if reg_type == winreg.REG_DWORD:
                                out[full_key][name] = {"type": "DWORD", "value": val}
                            elif reg_type == winreg.REG_BINARY:
                                out[full_key][name] = {"type": "BINARY", "value": bytes(val).hex()}
                            else:
                                out[full_key][name] = {"type": "SZ", "value": val}
                        except FileNotFoundError:
                            out[full_key][name] = None
            except FileNotFoundError:
                for name in names:
                    out[full_key][name] = None
        return out

    def write_tracked(self, state: dict[str, dict[str, dict[str, Any] | None]]) -> None:
        if sys.platform != "win32":
            return
        for full_key, values in state.items():
            subkey = full_key.split("\\", 1)[1]
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_SET_VALUE) as k:
                for name, entry in values.items():
                    if entry is None:
                        try:
                            winreg.DeleteValue(k, name)
                        except FileNotFoundError:
                            pass
                    elif entry["type"] == "DWORD":
                        winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, int(entry["value"]))
                    elif entry["type"] == "BINARY":
                        winreg.SetValueEx(k, name, 0, winreg.REG_BINARY, bytes.fromhex(str(entry["value"])))
                    else:
                        winreg.SetValueEx(k, name, 0, winreg.REG_SZ, str(entry["value"]))

    def export_reg_file(self, dest_path: Path) -> None:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        chunks: list[str] = ["Windows Registry Editor Version 5.00", ""]
        for _, subkey, _ in TRACKED_REGISTRY_KEYS:
            tmp_part = dest_path.parent / f".part_{uuid.uuid4().hex[:6]}.reg"
            try:
                res = subprocess.run(
                    ["reg.exe", "export", f"HKCU\\{subkey}", str(tmp_part), "/y"],
                    capture_output=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    check=False,
                )
                if res.returncode == 0 and tmp_part.exists():
                    text = tmp_part.read_text(encoding="utf-16", errors="ignore")
                    body = "\n".join(text.splitlines()[1:]).strip()
                    if body:
                        chunks.append(body)
            finally:
                tmp_part.unlink(missing_ok=True)
        atomic_write_text(dest_path, "\r\n".join(chunks) + "\r\n")


class JsonFileRegistryStore(RegistryStore):
    """File-backed RegistryStore for isolated testing without mutating Windows registry."""

    def __init__(self, backing_file: Path, initial: dict[str, dict[str, dict[str, Any] | None]] | None = None) -> None:
        self.backing_file = Path(backing_file)
        if not self.backing_file.exists():
            seed = initial or {
                f"HKEY_CURRENT_USER\\{sub}": {n: None for n in names}
                for _, sub, names in TRACKED_REGISTRY_KEYS
            }
            atomic_write_text(self.backing_file, json.dumps(seed, indent=2))

    def read_tracked(self) -> dict[str, dict[str, dict[str, Any] | None]]:
        return json.loads(self.backing_file.read_text(encoding="utf-8"))

    def write_tracked(self, state: dict[str, dict[str, dict[str, Any] | None]]) -> None:
        atomic_write_text(self.backing_file, json.dumps(state, indent=2))

    def export_reg_file(self, dest_path: Path) -> None:
        atomic_write_text(dest_path, _format_reg_export(self.read_tracked()))


@dataclass
class RevertReport:
    snapshot_id: str
    restored_files: int = 0
    deleted_files: int = 0
    restored_wallpapers: int = 0
    verified: bool = False
    diffs: list[str] = field(default_factory=list)


class SnapshotManager:
    """Captures atomic snapshots before every apply and verifies full revert."""

    def __init__(
        self,
        state_dir: Path,
        backend: DesktopBackend,
        registry_store: RegistryStore | None = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.snapshots_dir = self.state_dir / "snapshots"
        self.restored_dir = self.state_dir / "restored"
        self.backend = backend
        self.registry_store = registry_store or WindowsRegistryStore()

    def baseline_dir(self) -> Path:
        return self.snapshots_dir / "baseline"

    def has_baseline(self) -> bool:
        return (self.baseline_dir() / "manifest.json").exists()

    def ensure_baseline(self, target_files: list[Path]) -> Path:
        """Capture first-run baseline once; never overwrite an existing baseline."""
        if self.has_baseline():
            return self.baseline_dir()
        return self.capture_snapshot(target_files, label="baseline", is_baseline=True)

    def _new_timestamp_id(self) -> str:
        base = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        candidate = base
        idx = 1
        while (self.snapshots_dir / candidate).exists():
            candidate = f"{base}_{idx}"
            idx += 1
        return candidate

    def capture_snapshot(
        self,
        target_files: list[Path],
        *,
        label: str | None = None,
        is_baseline: bool = False,
    ) -> Path:
        """Atomically snapshot wallpaper(s), target files, and DWM/theme registry state."""
        if is_baseline and self.has_baseline():
            return self.baseline_dir()

        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        snap_id = "baseline" if is_baseline else self._new_timestamp_id()
        final_dir = self.snapshots_dir / snap_id
        staging_dir = self.snapshots_dir / f".staging_{snap_id}_{uuid.uuid4().hex[:6]}"
        wp_dir = staging_dir / "wallpaper"
        files_dir = staging_dir / "files"
        reg_dir = staging_dir / "registry"
        wp_dir.mkdir(parents=True, exist_ok=True)
        files_dir.mkdir(parents=True, exist_ok=True)
        reg_dir.mkdir(parents=True, exist_ok=True)

        try:
            wallpaper_records: list[dict[str, Any]] = []
            monitors: list[str] = []
            try:
                monitors = self.backend.get_monitors()
            except Exception:
                monitors = []

            if monitors:
                for idx, mon_id in enumerate(monitors):
                    wp_path = self.backend.get_wallpaper(mon_id)
                    wallpaper_records.append(self._copy_wallpaper_record(wp_path, wp_dir, f"mon_{idx}", mon_id))
            else:
                wp_path = self.backend.get_wallpaper(None)
                wallpaper_records.append(self._copy_wallpaper_record(wp_path, wp_dir, "global", None))

            file_records: list[dict[str, Any]] = []
            for idx, target in enumerate(target_files):
                tpath = Path(target).resolve()
                if tpath.exists() and tpath.is_file():
                    rel_name = f"{idx:02d}_{tpath.name}"
                    copied = files_dir / rel_name
                    shutil.copy2(tpath, copied)
                    file_records.append(
                        {
                            "target_path": str(tpath),
                            "existed": True,
                            "snapshot_rel": f"files/{rel_name}",
                            "sha256": sha256_file(copied),
                        }
                    )
                else:
                    file_records.append(
                        {
                            "target_path": str(tpath),
                            "existed": False,
                            "snapshot_rel": None,
                            "sha256": None,
                        }
                    )

            reg_state = self.registry_store.read_tracked()
            atomic_write_text(reg_dir / "registry_values.json", json.dumps(reg_state, indent=2))
            self.registry_store.export_reg_file(reg_dir / "dwm_colorization.reg")

            manifest = {
                "snapshot_id": snap_id,
                "label": label or snap_id,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "is_baseline": is_baseline,
                "wallpapers": wallpaper_records,
                "files": file_records,
                "registry_values_rel": "registry/registry_values.json",
                "registry_export_rel": "registry/dwm_colorization.reg",
            }
            atomic_write_text(staging_dir / "manifest.json", json.dumps(manifest, indent=2))
            os.replace(staging_dir, final_dir)
            return final_dir
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

    def _copy_wallpaper_record(
        self, wp_path: Path | None, wp_dir: Path, prefix: str, monitor_id: str | None
    ) -> dict[str, Any]:
        if wp_path is not None and Path(wp_path).exists() and Path(wp_path).is_file():
            src = Path(wp_path).resolve()
            dest_name = f"{prefix}_{src.name}"
            dest = wp_dir / dest_name
            shutil.copy2(src, dest)
            return {
                "monitor_id": monitor_id,
                "original_path": str(src),
                "existed": True,
                "snapshot_rel": f"wallpaper/{dest_name}",
                "sha256": sha256_file(dest),
            }
        return {
            "monitor_id": monitor_id,
            "original_path": str(wp_path) if wp_path else None,
            "existed": False,
            "snapshot_rel": None,
            "sha256": None,
        }

    def list_snapshots(self) -> list[Path]:
        if not self.snapshots_dir.exists():
            return []
        snaps = [
            p
            for p in self.snapshots_dir.iterdir()
            if p.is_dir() and p.name != "baseline" and not p.name.startswith(".") and (p / "manifest.json").exists()
        ]
        snaps.sort(key=lambda p: p.name)
        return snaps

    def latest_snapshot_dir(self) -> Path | None:
        snaps = self.list_snapshots()
        return snaps[-1] if snaps else None

    def resolve_snapshot_dir(self, which: Literal["latest", "baseline"] | str = "latest") -> Path:
        if which == "baseline":
            d = self.baseline_dir()
            if not (d / "manifest.json").exists():
                raise FileNotFoundError("Baseline snapshot does not exist yet.")
            return d
        if which == "latest":
            d = self.latest_snapshot_dir()
            if d is None:
                if self.has_baseline():
                    return self.baseline_dir()
                raise FileNotFoundError("No snapshots available to revert.")
            return d
        d = self.snapshots_dir / which
        if not (d / "manifest.json").exists():
            raise FileNotFoundError(f"Snapshot {which!r} not found.")
        return d

    def revert(
        self,
        which: Literal["latest", "baseline"] | str = "latest",
        *,
        dry_run: bool = False,
    ) -> RevertReport:
        """Restore a snapshot atomically, re-broadcast WM_SETTINGCHANGE, and verify via diff."""
        snap_dir = self.resolve_snapshot_dir(which)
        manifest = json.loads((snap_dir / "manifest.json").read_text(encoding="utf-8"))
        snap_id = manifest["snapshot_id"]
        report = RevertReport(snapshot_id=snap_id)

        if dry_run:
            report.verified = True
            return report

        # 1. Restore target files atomically
        for frec in manifest["files"]:
            tpath = Path(frec["target_path"])
            if frec["existed"]:
                src = snap_dir / frec["snapshot_rel"]
                atomic_write_bytes(tpath, src.read_bytes())
                report.restored_files += 1
            else:
                if tpath.exists():
                    tpath.unlink()
                    report.deleted_files += 1

        # 2. Restore registry state
        reg_state = json.loads((snap_dir / manifest["registry_values_rel"]).read_text(encoding="utf-8"))
        self.registry_store.write_tracked(reg_state)

        # 3. Restore wallpaper(s) — prefer original path if intact, else snapshot copy
        restored_wp_root = self.restored_dir / snap_id
        restored_wp_root.mkdir(parents=True, exist_ok=True)
        try:
            live_monitors = set(self.backend.get_monitors())
        except Exception:
            live_monitors = set()

        for wrec in manifest["wallpapers"]:
            if not wrec["existed"]:
                continue
            target_mon = wrec["monitor_id"]
            if target_mon is not None and live_monitors and target_mon not in live_monitors:
                target_mon = None

            orig = Path(wrec["original_path"]) if wrec.get("original_path") else None
            if orig is not None and orig.exists() and orig.is_file() and sha256_file(orig) == wrec["sha256"]:
                self.backend.set_wallpaper(orig, monitor_id=target_mon)
            else:
                src = snap_dir / wrec["snapshot_rel"]
                dest = restored_wp_root / src.name
                atomic_write_bytes(dest, src.read_bytes())
                self.backend.set_wallpaper(dest, monitor_id=target_mon)
            report.restored_wallpapers += 1

        # 4. Re-broadcast WM_SETTINGCHANGE
        self.backend.broadcast_setting_change()

        # 5. Strict post-revert diff verification
        diffs = self.verify_against_snapshot(snap_dir, manifest)
        report.diffs = diffs
        if diffs:
            raise RevertVerificationError(diffs)
        report.verified = True
        return report

    def verify_snapshot_integrity(self, snap_dir: Path) -> list[str]:
        """Verify that a snapshot directory on disk is complete and its copied files match SHA-256."""
        issues: list[str] = []
        manifest_path = snap_dir / "manifest.json"
        if not manifest_path.exists():
            return [f"Missing manifest.json in {snap_dir}"]
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return [f"Corrupt manifest.json in {snap_dir}: {exc}"]

        for rel_key in ("registry_values_rel", "registry_export_rel"):
            rel = manifest.get(rel_key)
            if not rel or not (snap_dir / rel).exists():
                issues.append(f"Missing {rel_key} ({rel}) in {snap_dir}")

        for wrec in manifest.get("wallpapers", []):
            if wrec.get("existed"):
                rel = wrec.get("snapshot_rel")
                p = snap_dir / rel if rel else None
                if p is None or not p.exists():
                    issues.append(f"Missing copied wallpaper in snapshot: {rel}")
                elif sha256_file(p) != wrec.get("sha256"):
                    issues.append(f"Corrupt wallpaper copy in snapshot: {rel}")

        for frec in manifest.get("files", []):
            if frec.get("existed"):
                rel = frec.get("snapshot_rel")
                p = snap_dir / rel if rel else None
                if p is None or not p.exists():
                    issues.append(f"Missing copied file in snapshot: {rel}")
                elif sha256_file(p) != frec.get("sha256"):
                    issues.append(f"Corrupt file copy in snapshot: {rel}")

        return issues

    def verify_against_snapshot(self, snap_dir: Path, manifest: dict[str, Any] | None = None) -> list[str]:
        """Diff live system state against snapshot manifest; return list of mismatch strings."""
        if manifest is None:
            manifest = json.loads((snap_dir / "manifest.json").read_text(encoding="utf-8"))
        diffs: list[str] = []

        for frec in manifest["files"]:
            tpath = Path(frec["target_path"])
            if frec["existed"]:
                if not tpath.exists():
                    diffs.append(f"Missing restored file: {tpath}")
                else:
                    actual_hash = sha256_file(tpath)
                    if actual_hash != frec["sha256"]:
                        diffs.append(f"File hash mismatch for {tpath}: expected {frec['sha256']}, got {actual_hash}")
            else:
                if tpath.exists():
                    diffs.append(f"File should have been deleted on revert: {tpath}")

        expected_reg = json.loads((snap_dir / manifest["registry_values_rel"]).read_text(encoding="utf-8"))
        actual_reg = self.registry_store.read_tracked()
        for key_path, expected_vals in expected_reg.items():
            actual_vals = actual_reg.get(key_path, {})
            for val_name, expected_entry in expected_vals.items():
                if key_path.endswith(r"Control Panel\Desktop") and val_name == "WallPaper":
                    continue
                actual_entry = actual_vals.get(val_name)
                if actual_entry != expected_entry:
                    diffs.append(
                        f"Registry mismatch [{key_path}] {val_name}: expected {expected_entry}, got {actual_entry}"
                    )

        try:
            live_monitors = set(self.backend.get_monitors())
        except Exception:
            live_monitors = set()

        for wrec in manifest["wallpapers"]:
            if not wrec["existed"]:
                continue
            target_mon = wrec["monitor_id"]
            if target_mon is not None and live_monitors and target_mon not in live_monitors:
                target_mon = None
            live_wp = self.backend.get_wallpaper(target_mon)
            if live_wp is None or not Path(live_wp).exists():
                diffs.append(f"Wallpaper missing on monitor {target_mon}: {live_wp}")
            else:
                live_hash = sha256_file(Path(live_wp))
                if live_hash != wrec["sha256"]:
                    diffs.append(
                        f"Wallpaper content mismatch on monitor {target_mon}: "
                        f"expected {wrec['sha256']}, got {live_hash}"
                    )

        return diffs
