# Changelog

All notable changes to the **QK80 MK2 Live Display Portable App & SDK** (`qk80-app`, `qk80` CLI, `qk80_sdk`, `live`) are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

---

## Versioning Model (Two Independent Tracks)

| Track | Source of Truth | How Releases Publish |
|---|---|---|
| **Portable App & SDK** (`v<major>.<minor>.<patch>`) | `app/Cargo.toml` (`[workspace.package] version`, mirrored in `pyproject.toml`) | Pushing a bumped `app/Cargo.toml` to `main` automatically runs `.github/workflows/release-app.yml`, builds `qk80-live-v<version>-windows-x64.zip` + `SHA256SUMS.txt`, creates tag `v<version>`, and publishes to **GitHub Releases**. |
| **Marketplace Plugins** (`plugins/<id>/plugin.json` `"version"`) | Each plugin's own `plugin.json` | Pushing changes under `plugins/**` to `main` automatically runs `.github/workflows/publish-registry.yml`, packages `<id>-<version>.zip`, uploads to `registry-latest`, and updates `registry.json` — existing GUI users get new/updated plugins immediately without updating the app. |

---

## [v0.2.1] - 2026-12-27

### Added
- **Zero-prerequisite Windows portable bundle:** `scripts/package_portable.ps1` now bundles the official Astral `uv.exe` into `data/runtime/uv.exe` along with `THIRD_PARTY_LICENSES.txt` (MIT / Apache-2.0) — users no longer need to install Python or `uv` manually.
- **Portable runtime isolation:** in portable mode, `qk80-core` points `UV_CACHE_DIR` (`data/runtime/uv-cache`) and `UV_PYTHON_INSTALL_DIR` (`data/runtime/python`) inside `./data/` so nothing is written outside the portable folder.

### Changed
- **First-run plugin startup UX:** cleared stale frames/standby text when starting or stopping plugins, showed `"STARTING PLUGIN..."` / standby status in the dashboard while `uv` sets up the environment on first launch, and increased `render_preview_rgb24` timeout to `120s`.
- **CI & docs:** removed the hardcoded Python `3.12` pin in `.github/workflows/release-app.yml` (using `--python ">=3.11"` so `uv` picks the latest stable Python) and updated `README.md`, `PORTABLE_README.txt`, and `docs/APP_ARCHITECTURE.md`.

---

## [v0.2.0] - 2026-12-27

### Added
- **Portable native Windows app (`qk80-app.exe`) & CLI (`qk80.exe`):** pure-Rust `iced` 0.14 (`tiny-skia`) GUI + system tray daemon with centered startup, custom app icon, sharp `0px`-radius themed UI, and full-parity CLI.
- **GitHub Marketplace & `qk80_sdk`:** built-in Marketplace browser fetching `registry.json`, one-click plugin install/update, live config editing, and shared `LivePlugin`, `FontChain`, and `MarqueeRenderer` SDK.
- **8 official plugins:** `hello`, `music` (Windows SMTC + 10 s track-switch grace buffer + 6 anodized keyboard themes: `obsidian`, `blue`, `white`, `silver`, `pink`, `tea`), `steam`, `weather`, `volume`, `ticker`, `pet`, and `telemetry`.
- **Self-healing dirty-rect engine:** `full_rect_threshold=0.35` (promotes large dirty rects to full frames), `invalidate()`/`reset_cache()`, and `keyframes` stat counter in both Rust `qk80-core` and Python `live/canvas.py`.
- **Automated versioning & CI/CD:** `scripts/bump_version.py`, automated `release-app.yml` (versioned ZIP + `SHA256SUMS.txt` + `CHANGELOG.md` notes on `app/Cargo.toml` bump), and decoupled `publish-registry.yml` (`--latest=false`).

### Changed
- Disabled 5-second periodic full-frame keyframes by default (`keyframe_interval_s=0.0` / `keyframe_interval: None`), relying on firmware `v1.1.1-live.1.1.0` SRAM canvas preservation across Menu open/close.
- Tuned Cargo release profile (`opt-level = 3` for `tiny-skia`, `cosmic-text`, `image`, `flate2`, and `qk80-core`) for faster frame encoding and UI rendering.
- Switched repository license to **MIT License** (`Copyright (c) 2025-2026 Zephyr73`).
