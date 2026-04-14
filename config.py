import os

# ============================================================
# config.py — Bybit Crypto Screener Configuration (Phase 2)
# ============================================================

# --- Telegram Bot ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# --- Screening Parameters ---
SQUEEZE_THRESHOLD = float(os.getenv("SQUEEZE_THRESHOLD", 0.5))  # percent
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", 300))  # 5 minutes

# --- Phase 1: Market Filters ---
MIN_24H_VOLUME_USDT = float(os.getenv("MIN_24H_VOLUME_USDT", 10_000_000))
MIN_RR_RATIO = float(os.getenv("MIN_RR_RATIO", 4.0))
ACTIVE_SESSIONS = [(0, 24)] 

# --- Phase 2: Orderflow & Divergences ---
# Require Open Interest to have increased by this % over the last hour
MIN_OI_INCREASE_PCT = float(os.getenv("MIN_OI_INCREASE_PCT", 0.5))

# If True, setup is rejected unless a Bullish RSI Divergence is detected
REQUIRE_RSI_DIVERGENCE = os.getenv("REQUIRE_RSI_DIVERGENCE", "True").lower() == "true"