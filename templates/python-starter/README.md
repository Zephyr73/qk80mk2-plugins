# Python Starter Plugin Template

Copy this folder to `plugins/<your-id>/`, then:

1. Update `plugin.json` with your unique `id`, `name`, `author`, `description`, `class`, and optional `config_schema`.
2. Implement `render(elapsed_s)` in `main.py` returning a `320×172` RGB `PIL.Image` (or `None` when idle).
3. Generate your marketplace thumbnail:
   ```powershell
   .venv\Scripts\python.exe runner.py <your-id> --preview plugins/<your-id>/preview.png
   ```
4. Validate and test:
   ```powershell
   .venv\Scripts\python.exe scripts/build_registry.py --check
   .venv\Scripts\python.exe -m pytest -v
   ```

See **[docs/CONTRIBUTING.md](../../docs/CONTRIBUTING.md)** for the full developer guide.
