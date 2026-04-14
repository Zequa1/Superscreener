import os

# ============================================================
# config.py — Bybit Crypto Screener Configuration (Phase 3)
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
MIN_OI_INCREASE_PCT = float(os.getenv("MIN_OI_INCREASE_PCT", 0.5))
REQUIRE_RSI_DIVERGENCE = os.getenv("REQUIRE_RSI_DIVERGENCE", "True").lower() == "true"

# --- Phase 3: Live Trade Tracking ---
# How often to check the live price for open trades (in seconds)
TRADE_POLL_INTERVAL = int(os.getenv("TRADE_POLL_INTERVAL", 60))

# Move stop loss to breakeven when price hits this R multiplier (e.g. 2R)
BREAKEVEN_TRIGGER_R = float(os.getenv("BREAKEVEN_TRIGGER_R", 2.0))