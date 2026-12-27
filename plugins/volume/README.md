# Volume Mixer

Shows Windows master volume, mute status, and up to 3 active per-app audio sessions with segmented VU meters.

- Uses `pycaw` + `comtypes` on Windows (lazily imported).
- Optional `auto_hide` switches back to the screensaver after 5 seconds with no volume change or audio activity.

## Configuration
| Key | Type | Values | Default |
|---|---|---|---|
| `theme` | `select` | `obsidian`, `midnight`, `emerald`, `amber` | `obsidian` |
| `auto_hide` | `boolean` | `true` / `false` | `false` |
