# Live Weather

Displays current temperature, condition icon, high/low, humidity, wind, and a 9-hour mini forecast using the keyless **Open-Meteo** API.

- Polls every 10 minutes on a background thread (never blocks frame rendering).
- Supports Celsius (`C`) and Fahrenheit (`F`) plus 4 dark themes.
- Uses `FontChain` so international city names render cleanly.

## Configuration
| Key | Type | Values | Default |
|---|---|---|---|
| `city` | `string` | Any city name | `Tokyo` |
| `units` | `select` | `C`, `F` | `C` |
| `theme` | `select` | `obsidian`, `midnight`, `emerald`, `amber` | `midnight` |
