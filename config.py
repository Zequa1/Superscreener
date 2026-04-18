"""Runtime configuration.

For local development you can edit values directly.
For Railway / cloud deploys, prefer environment variables.
"""

import os

# Optional: keep existing fields for compatibility
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "")
BINANCE_API_KEY = os.getenv("BINANCE_API_KEY", "")
BINANCE_SECRET_KEY = os.getenv("BINANCE_SECRET_KEY", "")

# Telegram (used by screener.py)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# How close EMAs/VWAP need to be to count as squeezing (0.5 = 0.5%)
SQUEEZE_THRESHOLD = float(os.getenv("SQUEEZE_THRESHOLD", "0.5"))

# How often to scan in seconds (300 = every 5 minutes)
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", "300"))

# Strategy / filters (defaults are conservative)
MIN_24H_VOLUME_USDT = float(os.getenv("MIN_24H_VOLUME_USDT", "100000"))
MIN_RR_RATIO = float(os.getenv("MIN_RR_RATIO", "4"))
MIN_OI_INCREASE_PCT = float(os.getenv("MIN_OI_INCREASE_PCT", "5"))
REQUIRE_RSI_DIVERGENCE = os.getenv("REQUIRE_RSI_DIVERGENCE", "true").lower() in ("1", "true", "yes")

# Trade management polling
TRADE_POLL_INTERVAL = int(os.getenv("TRADE_POLL_INTERVAL", "60"))
BREAKEVEN_TRIGGER_R = float(os.getenv("BREAKEVEN_TRIGGER_R", "0.5"))

# Coins to scan (used by some variants/scripts)
SYMBOLS = os.getenv(
    "SYMBOLS",
    "BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,ADAUSDT,AVAXUSDT,DOGEUSDT",
).split(",")
