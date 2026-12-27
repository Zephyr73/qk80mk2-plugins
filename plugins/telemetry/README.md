# PC Telemetry

Displays a live `320×172` system dashboard with rolling CPU sparkline, NVIDIA GPU utilization/temperature/VRAM (falling back to Disk when no NVIDIA GPU is detected), and RAM usage.

- Uses `psutil` and runs `nvidia-smi` asynchronously with `CREATE_NO_WINDOW`.
- Turns bars red automatically above 85% utilization or 80°C.

## Configuration
| Key | Type | Values | Default |
|---|---|---|---|
| `theme` | `select` | `obsidian`, `midnight`, `emerald`, `amber` | `obsidian` |
| `temp_unit` | `select` | `C`, `F` | `C` |
