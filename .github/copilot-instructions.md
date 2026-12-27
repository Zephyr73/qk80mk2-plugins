# GitHub Copilot Instructions — QK80 MK2 Live Display Platform

Follow **[AGENTS.md](../AGENTS.md)** as the primary specification.

## Essential Rules
- This repo contains plugins (`plugins/<id>/`), Python SDK (`sdk/python/qk80_sdk/`), Python streaming SDK (`live/`), portable native Rust host (`app/`), and Marketplace tooling (`scripts/build_registry.py`). Do NOT add firmware code, vendor binaries, or Unicorn/Capstone dependencies.
- New plugins go in `plugins/<id>/` with `plugin.json`, `main.py`, and exact `320x172` `preview.png`. Subclass `LivePlugin` from `qk80_sdk`, implement `render()` and deterministic `render_preview()`, and use `FontChain`/`MarqueeRenderer` for user-supplied text. **All plugins target the `"Live"` theme** (zero flash wear).
- Do not hand-edit `registry.json` — run `scripts/build_registry.py` (or let CI update it on push to `main`).
- Keep `IAMT` wire invariants intact in both `live/` and `app/crates/qk80-core/` (`outer_w=320, outer_h=173`, header-only first `0xE1` packet, strict LZO1X `0x11 0x00 0x00` EOF, partial rect staging check, `op=0x02` disconnect on exit, explicit `DTR=true`/`RTS=true` in Rust `serialport`).
- Keep Rust dependencies pure-Rust (`x86_64-pc-windows-gnu` compatible, `iced` `tiny-skia` without `wgpu`, `Theme::custom` with `0px` square corners, `padded_scrollable` right gutter).
- **Automated versioning & releases (no manual `git tag`):** For plugin changes, run `scripts/bump_version.py --plugin <id> <patch|minor|major>` and push `main` (`publish-registry.yml` updates `registry.json` automatically). For app/SDK changes, run `scripts/bump_version.py --app <patch|minor|major>`, update `CHANGELOG.md`, and push `main` (`release-app.yml` auto-tags and publishes the Latest GitHub Release).
- License: **MIT License** (`Copyright (c) 2025-2026 Zephyr73`).
- Verify with `.venv\Scripts\python.exe -m pytest -v`, `.venv\Scripts\python.exe scripts/build_registry.py --check`, and `cargo test --manifest-path app/Cargo.toml --workspace`.