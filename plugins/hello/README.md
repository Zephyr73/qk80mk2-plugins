# Hello Live Clock

Minimal reference plugin for the QK80 MK2 `"Live"` display.

- Shows the current wall-clock time (`HH:MM:SS`) and a pulsing accent bar.
- Exercises dirty-rect diffing and LZO1X compression with zero external dependencies beyond Pillow.
- Works on Windows, macOS, and Linux.

## Run
```powershell
qk80 run hello
qk80 preview hello --out scratch/hello.png
```
