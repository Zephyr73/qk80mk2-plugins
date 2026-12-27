# CLAUDE.md

See **[AGENTS.md](AGENTS.md)** for the full machine-actionable specification for building, styling, testing, and debugging plugins in this repository.

## Quick Pointers
- **Python plugins:** Subclass `LivePlugin` from [`plugins/base.py`](plugins/base.py) and register in [`plugins/__init__.py`](plugins/__init__.py). Reference implementations: [`plugins/hello_live.py`](plugins/hello_live.py) (minimal) and [`plugins/music_player.py`](plugins/music_player.py) (album art, multilingual `FontChain`, carousel marquee, Windows SMTC).
- **Non-Python / wire protocol:** Read [`docs/PLUGIN_GUIDE.md`](docs/PLUGIN_GUIDE.md). Never set `outer_w`/`outer_h` to `0` (`320, 173` only), and always send the 20-byte outer header alone in the first `0xE1` packet.
- **Debugging:** Read [`docs/DEBUGGING.md`](docs/DEBUGGING.md). Always verify new plugins offline via `--preview` PNG + `pytest -v`.
- **Firmware:** Lives in the companion repo [`qk80mk2-custom-firmware`](https://github.com/Zephyr73/qk80mk2-custom-firmware). Do not add firmware code or vendor binaries here.

## Key Commands
```powershell
.venv\Scripts\python.exe -m pytest -v
.venv\Scripts\python.exe runner.py --list
.venv\Scripts\python.exe runner.py hello --preview scratch/hello.png
.venv\Scripts\python.exe runner.py music --usb --smtc --verbose
```
*(Shell note on Windows: PowerShell 5.1 does not support `&&`.)*
