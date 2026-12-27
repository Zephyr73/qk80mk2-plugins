# Virtual Pet

Pixel-art Tamagotchi companion with walking bounce animation, blinking eyes, floating heart sparkle, and optional night sleep cycle (`23:00–07:00`).

- Zero external dependencies beyond Pillow.
- Persists age and stats locally in `~/.qk80_pet.json` (or `QK80_DATA_DIR/pet_state.json`).

## Configuration
| Key | Type | Values | Default |
|---|---|---|---|
| `pet_name` | `string` | Any name | `MOCHI` |
| `theme` | `select` | `obsidian`, `midnight`, `emerald`, `amber` | `obsidian` |
| `sleep_at_night` | `boolean` | `true` / `false` | `true` |
