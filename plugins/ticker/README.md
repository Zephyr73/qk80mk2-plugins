# Market Ticker

Rotating stock & crypto ticker with intraday sparkline charts powered by Yahoo Finance's public chart endpoint (no API key required).

- Polls on a background thread every 60 seconds (never blocks `render()`).
- Highlights gainers in emerald green (`#2EE08A`) and losers in QK80 red (`#FF4B3E`).

## Configuration
| Key | Type | Default | Description |
|---|---|---|---|
| `symbols` | `string` | `BTC-USD, ETH-USD, NVDA, AAPL` | Comma-separated Yahoo Finance tickers |
| `cycle_seconds` | `integer` | `8` | Seconds per symbol (`3..60`) |
