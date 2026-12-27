# Music Player

Now-playing media card for the QK80 MK2 `"Live"` display.

## Features
- 108×108 album art (live Windows SMTC thumbnail or procedural horizon artwork)
- Multilingual TTF/TTC `FontChain` fallback (Latin, Japanese, Korean, Chinese, Cyrillic, Thai, Indic, symbols)
- MP3-style dwell-and-loop carousel marquee for long titles and artists
- Glowing 3-row dotted progress bar with diamond playhead and `MM:SS` timestamps
- Automatically returns `None` when no media session is active so the keyboard shows its screensaver clock

## Configuration
Only one setting is exposed to keep the plugin reliable and simple:

| Key | Type | Values | Default |
|---|---|---|---|
| `theme` | `select` | `obsidian`, `midnight`, `emerald`, `amber` | `obsidian` |

```powershell
# Switch theme persistently (updates running app live)
qk80 config music set theme=midnight

# One-shot offline preview
qk80 preview music --set theme=emerald --out scratch/music_emerald.png
```
