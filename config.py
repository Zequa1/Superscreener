import os

# ============================================================
# config.py — Bybit Crypto Screener Configuration
# ============================================================

# --- Telegram Bot ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# --- Screening Parameters ---
# Maximum percentage spread between EMA9/VWAP and SMA20 
# for the 4H confluence zone to be considered active.
SQUEEZE_THRESHOLD = float(os.getenv("SQUEEZE_THRESHOLD", 0.5))  # percent

# How often to run a full scan (in seconds).
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", 300))  # 5 minutes