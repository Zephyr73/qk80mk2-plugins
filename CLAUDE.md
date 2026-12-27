# CLAUDE.md

See **[AGENTS.md](AGENTS.md)** for the full machine-actionable specification for this repository.

## Quick Pointers
- **Adding plugins:** Copy `templates/python-starter/` → `plugins/<id>/`, edit `plugin.json` + `main.py`, generate `320x172` `preview.png`. Auto-discovered by `plugins/__init__.py` and `scripts/build_registry.py`. Full guide: [`docs/CONTRIBUTING.md`](docs/CONTRIBUTING.md).
- **Python SDK:** `sdk/python/qk80_sdk/` (`LivePlugin`, `FontChain`, `MarqueeRenderer`, `config`, `bridge`).
- **Portable native app:** `app/` (`qk80-core`, `qk80-cli` → `qk80.exe`, `qk80-gui` → `qk80-app.exe` using `iced` 0.14 `tiny-skia`).
- **Protocols:** [`docs/HOST_PROTOCOL.md`](docs/HOST_PROTOCOL.md) (bridge/manifest/registry) and [`docs/PLUGIN_GUIDE.md`](docs/PLUGIN_GUIDE.md) (`IAMT` wire protocol).
- **Music plugin config:** Intentionally minimal — **only `theme`** (`obsidian`, `blue`, `white`, `silver`, `pink`, `tea`).
- **Policy & companion repos:** All plugins target the `"Live"` theme (`IAMT` SRAM streaming, zero flash wear). Firmware lives in [`qk80mk2-custom-firmware`](https://github.com/Zephyr73/qk80mk2-custom-firmware); stock USB SDK & `FIRMWARE.md` live in [`qk80mk2`](https://github.com/Zephyr73/qk80mk2).
- **Automated versioning & releases (2 independent tracks, no manual `git tag`):**
  - **Plugins (`plugins/<id>/`):** bump via `scripts/bump_version.py --plugin <id> <patch|minor|major>` (never touch `app/Cargo.toml`) → push `main` → `publish-registry.yml` auto-zips and updates `registry.json` so GUI users get updates immediately.
  - **Portable App & SDK (`app/`, `sdk/`, `live/`):** bump via `scripts/bump_version.py --app <patch|minor|major>`, add `## [v<version>]` to `CHANGELOG.md`, verify, push `main` → `release-app.yml` auto-tags and publishes the **Latest** GitHub Release.
- **License:** MIT (`Copyright (c) 2025-2026 Zephyr73`). Never add firmware code or vendor binaries here.

## Key Commands
```powershell
.venv\Scripts\python.exe -m pytest -v
.venv\Scripts\python.exe scripts/build_registry.py --check
cargo test --manifest-path app/Cargo.toml --workspace
powershell -ExecutionPolicy Bypass -File scripts/package_portable.ps1
```
*(Shell note on Windows: PowerShell 5.1 does not support `&&`.)*