import os

# ============================================================
# config.py — Bybit Crypto Screener Configuration (Phase 1)
# ============================================================

# --- Telegram Bot ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# --- Screening Parameters ---
SQUEEZE_THRESHOLD = float(os.getenv("SQUEEZE_THRESHOLD", 0.5))  # percent
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", 300))  # 5 minutes

# --- Phase 1: Market Filters ---

# Only scan symbols with at least this much 24h volume (in USDT)
# Default: 10 Million USDT
MIN_24H_VOLUME_USDT = float(os.getenv("MIN_24H_VOLUME_USDT", 10_000_000))

# Minimum Reward-to-Risk ratio required to trigger a signal
MIN_RR_RATIO = float(os.getenv("MIN_RR_RATIO", 4.0))

# Active Trading Hours (UTC)
# List of tuples: (start_hour, end_hour). Example: [(8, 20)] means 08:00 UTC to 20:00 UTC.
# Set to [(0, 24)] to trade 24/7.
ACTIVE_SESSIONS = [(0, 24)] 