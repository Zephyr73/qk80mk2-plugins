"""Validate plugin folders, package deterministic ZIPs, and build ``registry.json``.

Usage:
    # CI / PR validation (no writes)
    python scripts/build_registry.py --check

    # Generate registry.json and dist/<id>-<version>.zip artifacts
    python scripts/build_registry.py
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SDK_DIR = ROOT / "sdk" / "python"
if str(SDK_DIR) not in sys.path:
    sys.path.insert(0, str(SDK_DIR))

from qk80_sdk.config import load_manifest  # noqa: E402

PLUGINS_DIR = ROOT / "plugins"
DIST_DIR = ROOT / "dist"
REGISTRY_PATH = ROOT / "registry.json"

REPO_SLUG = "Zephyr73/qk80mk2-plugins"
RELEASE_TAG = "registry-latest"
SKIP_NAMES = {"__pycache__", ".DS_Store", "Thumbs.db", ".pytest_cache"}
SKIP_SUFFIXES = {".pyc", ".pyo"}


def _iter_plugin_dirs() -> list[Path]:
    dirs: list[Path] = []
    for child in sorted(PLUGINS_DIR.iterdir()):
        if not child.is_dir() or child.name.startswith(("_", ".")):
            continue
        if (child / "plugin.json").is_file():
            dirs.append(child)
    return dirs


def _validate_plugin_folder(plugin_dir: Path) -> dict[str, Any]:
    manifest = load_manifest(plugin_dir)
    if manifest["id"] != plugin_dir.name:
        raise ValueError(
            f"{plugin_dir}: manifest id {manifest['id']!r} must match folder name {plugin_dir.name!r}"
        )

    entry = plugin_dir / manifest["entry"]
    if not entry.is_file():
        raise FileNotFoundError(f"{plugin_dir}: missing entry file {manifest['entry']!r}")

    preview = plugin_dir / "preview.png"
    if not preview.is_file():
        raise FileNotFoundError(f"{plugin_dir}: missing required 320x172 preview.png")

    with Image.open(preview) as img:
        if img.size != (320, 172):
            raise ValueError(f"{preview}: expected 320x172 pixels, got {img.size[0]}x{img.size[1]}")
        if img.mode not in ("RGB", "RGBA"):
            raise ValueError(f"{preview}: expected RGB or RGBA image mode, got {img.mode!r}")

    return manifest


def _collect_package_files(plugin_dir: Path) -> list[Path]:
    files: list[Path] = []
    for p in sorted(plugin_dir.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_NAMES for part in p.relative_to(plugin_dir).parts):
            continue
        if p.suffix.lower() in SKIP_SUFFIXES:
            continue
        files.append(p)
    return files


def _build_deterministic_zip(plugin_dir: Path, out_zip: Path) -> str:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    fixed_dt = (2025, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for file_path in _collect_package_files(plugin_dir):
            arcname = f"{plugin_dir.name}/{file_path.relative_to(plugin_dir).as_posix()}"
            info = zipfile.ZipInfo(filename=arcname, date_time=fixed_dt)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, file_path.read_bytes())

    digest = hashlib.sha256(out_zip.read_bytes()).hexdigest()
    return digest


def build_registry(*, check_only: bool = False, write_zips: bool = True) -> dict[str, Any]:
    plugin_dirs = _iter_plugin_dirs()
    if not plugin_dirs:
        raise RuntimeError(f"No plugin folders with plugin.json found in {PLUGINS_DIR}")

    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for pdir in plugin_dirs:
        manifest = _validate_plugin_folder(pdir)
        pid = manifest["id"]
        if pid in seen_ids:
            raise ValueError(f"Duplicate plugin id {pid!r}")
        seen_ids.add(pid)

        version = manifest["version"]
        zip_name = f"{pid}-{version}.zip"
        sha256_hex = ""
        if not check_only and write_zips:
            sha256_hex = _build_deterministic_zip(pdir, DIST_DIR / zip_name)
        else:
            # Compute deterministic content hash for checks even without writing dist/
            h = hashlib.sha256()
            for fp in _collect_package_files(pdir):
                h.update(fp.relative_to(pdir).as_posix().encode("utf-8"))
                h.update(b"\x00")
                h.update(fp.read_bytes())
                h.update(b"\x00")
            sha256_hex = h.hexdigest()

        entries.append(
            {
                "id": pid,
                "name": manifest["name"],
                "version": version,
                "author": manifest["author"],
                "description": manifest["description"],
                "runtime": manifest["runtime"],
                "default_fps": manifest.get("default_fps", 2.0),
                "standby_text": manifest.get("standby_text", "Live paused"),
                "standby_timeout_s": manifest.get("standby_timeout_s", 10),
                "platforms": manifest.get("platforms", ["windows", "macos", "linux"]),
                "permissions": manifest.get("permissions", []),
                "tags": manifest.get("tags", []),
                "dependencies": manifest.get("dependencies", []),
                "platform_dependencies": manifest.get("platform_dependencies", {}),
                "config_schema": manifest.get("config_schema", []),
                "source_path": f"plugins/{pid}",
                "preview_url": f"https://raw.githubusercontent.com/{REPO_SLUG}/main/plugins/{pid}/preview.png",
                "download_url": f"https://github.com/{REPO_SLUG}/releases/download/{RELEASE_TAG}/{zip_name}",
                "sha256": sha256_hex,
            }
        )

    registry = {
        "schema_version": 1,
        "repo": REPO_SLUG,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "plugins": entries,
    }

    if not check_only:
        REGISTRY_PATH.write_text(json.dumps(registry, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return registry


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate QK80 MK2 plugins and build registry.json")
    ap.add_argument("--check", action="store_true", help="Validate all plugins without writing files")
    ap.add_argument("--no-zip", action="store_true", help="Write registry.json without packaging dist/*.zip")
    args = ap.parse_args()

    reg = build_registry(check_only=args.check, write_zips=not args.no_zip)
    mode = "Validated" if args.check else "Built registry for"
    print(f"{mode} {len(reg['plugins'])} plugin(s): {', '.join(p['id'] for p in reg['plugins'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
