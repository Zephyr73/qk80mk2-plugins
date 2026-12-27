# Steam Now Playing

Shows the active Steam game, cover art, AppID, and live session playtime on the QK80 MK2 `"Live"` display.

- Reads `HKCU\Software\Valve\Steam` (`RunningAppID`) on Windows and parses `appmanifest_<appid>.acf`.
- Fetches Steam Store cover art asynchronously on a background thread (with procedural geometric fallback offline).
- Includes a 10-second grace buffer for launcher transitions and returns `None` (screensaver clock) when no game is running.

## Configuration
| Key | Type | Values | Default |
|---|---|---|---|
| `theme` | `select` | `obsidian`, `midnight`, `emerald`, `amber` | `obsidian` |
