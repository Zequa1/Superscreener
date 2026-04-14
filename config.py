import os

# ============================================================
# config.py — Crypto Screener Configuration
# All settings are separated from logic for easy customisation.
# ============================================================

# --- Discord Webhook ---
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "")

# --- Telegram Bot ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# --- Binance API (public market data does NOT require keys) ---
BINANCE_API_KEY = os.getenv("BINANCE_API_KEY", "")
BINANCE_SECRET_KEY = os.getenv("BINANCE_SECRET_KEY", "")

# --- Screening Parameters ---
# Maximum percentage spread between EMA9, EMA20 and VWAP
# for the squeeze condition to be considered "confirmed".
SQUEEZE_THRESHOLD = float(os.getenv("SQUEEZE_THRESHOLD", 0.5))  # percent

# How often to run a full scan (in seconds).
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", 300))  # 5 minutes

# --- Symbols to Screen ---
SYMBOLS = [
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "ADAUSDT",
    "AVAXUSDT",
    "DOGEUSDT",
]