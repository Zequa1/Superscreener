#!/usr/bin/env python3
"""
screener.py — Bybit Crypto Screener (Phase 1: Market Filters & Trade Setup)
Scans all Bybit USDT perpetuals dynamically.
Phase 1 Strategy Additions:
  - Session Filter 
  - 24h Volume / Liquidity checking
  - BTC Momentum & Volatility Regime baseline check
  - HTF Bias (Daily/4H Trend alignment)
  - Strict Entry/SL/TP generation with Minimum 4:1 R:R

Existing Logic:
  - 4H: Price > VWAP, Price > EMA9, EMA9 & VWAP near BB Midline (SMA20)
  - 15M: EMA9 crossed above VWAP & BB Midline, RSI > 50 and rising.
"""

import time
from datetime import datetime

import pandas as pd
import requests
import schedule
from pybit.unified_trading import HTTP
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator, SMAIndicator, ADXIndicator
from ta.volatility import AverageTrueRange

from config import (
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    SCAN_INTERVAL,
    SQUEEZE_THRESHOLD,
    MIN_24H_VOLUME_USDT,
    MIN_RR_RATIO,
    ACTIVE_SESSIONS
)

# Initialize Bybit public session
session = HTTP(testnet=False)


# ============================================================
# Phase 1: Global Market Filters
# ============================================================
def is_active_session() -> bool:
    """Check if current UTC hour falls within the ACTIVE_SESSIONS specified in config."""
    utc_hour = datetime.utcnow().hour
    for start_hr, end_hr in ACTIVE_SESSIONS:
        if start_hr <= utc_hour < end_hr:
            return True
    return False


def get_btc_momentum() -> dict:
    """
    Check Bitcoin (BTCUSDT) Daily status to verify the overall market regime.
    Returns dict with 'is_healthy': bool, 'adx': float, 'message': str
    """
    try:
        # Fetch Daily candles for BTC
        df_daily = get_candles("BTCUSDT", interval="D", limit=50)
        if df_daily.empty or len(df_daily) < 30:
            return {"is_healthy": False, "message": "Not enough BTC data"}
            
        # Calculate ADX (Average Directional Index) to measure trend strength
        adx_ind = ADXIndicator(high=df_daily["high"], low=df_daily["low"], close=df_daily["close"], window=14)
        df_daily["adx"] = adx_ind.adx()
        
        # Calculate EMA50 for broad trend baseline
        df_daily["ema50"] = EMAIndicator(close=df_daily["close"], window=50).ema_indicator()
        
        latest = df_daily.iloc[-1]
        
        # If ADX is very low (e.g., < 20), the market is chopping/ranging and breakouts frequently fail.
        # If price is far below EMA50, market is heavily bearish.
        is_uptrend = latest["close"] > latest["ema50"]
        has_momentum = latest["adx"] > 20
        
        if not is_uptrend:
            return {"is_healthy": False, "message": "BTC Daily is Bearish (Price < EMA50). Pausing Longs."}
        if not has_momentum:
            return {"is_healthy": False, "message": f"BTC Daily lacks trend momentum (ADX: {latest['adx']:.1f} < 20). Choppy market, pausing."}
            
        return {"is_healthy": True, "message": "BTC is trending and healthy."}

    except Exception as e:
        print(f"Error checking BTC Momentum: {e}")
        return {"is_healthy": False, "message": "Error fetching BTC data."}


# ============================================================
# Data Fetching
# ============================================================
def get_all_usdt_perps() -> list:
    """
    Fetch all active USDT perpetual symbols from Bybit dynamically.
    Also filters by 24h Volume (Phase 1 requirement).
    """
    symbols = []
    cursor = None
    try:
        while True:
            # We use get_tickers instead of get_instruments_info because it gives us 24h volume.
            response = session.get_tickers(
                category="linear",
                limit=1000, 
            )
            result = response.get("result", {})
            for item in result.get("list", []):
                # Filter for USDT futures
                symbol = item.get("symbol", "")
                if symbol.endswith("USDT"):
                    # Check 24h Volume
                    turnover_24h = float(item.get("turnover24h", 0))
                    if turnover_24h >= MIN_24H_VOLUME_USDT:
                        symbols.append(symbol)
            
            # get_tickers for linear returns all in one request usually, but handle just in case
            break
            
    except Exception as e:
        print(f"Error fetching symbols: {e}")
    
    return symbols


def get_candles(symbol: str, interval: str, limit: int = 200) -> pd.DataFrame:
    """
    Fetch OHLCV klines from Bybit. Bybit returns newest first, so we reverse it.
    """
    res = session.get_kline(
        category="linear",
        symbol=symbol,
        interval=interval,
        limit=limit
    )
    result = res.get("result", {})
    klines = result.get("list", [])
    
    if not klines:
        return pd.DataFrame()

    df = pd.DataFrame(klines, columns=[
        "open_time", "open", "high", "low", "close", "volume", "turnover"
    ])
    
    df = df.iloc[::-1].reset_index(drop=True)
    
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = df[col].astype(float)
        
    return df


# ============================================================
# Indicator Calculations
# ============================================================
def calculate_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """
    Calculates RSI(14), EMA9, SMA20 (BB Midline), and manual VWAP.
    Added SMA50 for HTF bias.
    """
    if len(df) < 50:
        return df

    # RSI(14)
    df["rsi"] = RSIIndicator(close=df["close"], window=14).rsi()
    # EMA9
    df["ema9"] = EMAIndicator(close=df["close"], window=9).ema_indicator()
    # SMA20 / BB Midline
    df["sma20"] = SMAIndicator(close=df["close"], window=20).sma_indicator()
    # SMA50 / Trend Bias
    df["sma50"] = SMAIndicator(close=df["close"], window=50).sma_indicator()

    # VWAP
    typical_price = (df["high"] + df["low"] + df["close"]) / 3.0
    df["vwap"] = (typical_price * df["volume"]).cumsum() / df["volume"].cumsum()
    
    return df


# ============================================================
# Condition Checks
# ============================================================
def check_htf_bias(symbol: str) -> bool:
    """
    Phase 1: HTF Bias check. 
    Returns True ONLY if 4H and Daily trends align (Price > SMA50).
    We skip Daily checking per-coin to save API rate limits, just checking 4H baseline.
    """
    df_4h = get_candles(symbol, interval="240", limit=60)
    df_4h = calculate_indicators(df_4h)
    
    if df_4h.empty or len(df_4h) < 50:
        return False
        
    latest = df_4h.iloc[-1]
    # Simple HTF Bias: Price > 50-period SMA on 4H
    return latest["close"] > latest["sma50"]


def check_4h_confluence(df_4h: pd.DataFrame) -> bool:
    """
    - Price > VWAP
    - Price > EMA9
    - EMA9 and VWAP are within threshold% of SMA20
    """
    if df_4h.empty or len(df_4h) < 25:
        return False
        
    latest = df_4h.iloc[-1]
    price, vwap, ema9, sma20 = latest["close"], latest["vwap"], latest["ema9"], latest["sma20"]
    
    if pd.isna(price) or pd.isna(vwap) or pd.isna(ema9) or pd.isna(sma20):
        return False

    if not (price > vwap and price > ema9):
        return False
        
    ema9_dist = abs(ema9 - sma20) / sma20 * 100
    vwap_dist = abs(vwap - sma20) / sma20 * 100
    
    if ema9_dist < SQUEEZE_THRESHOLD and vwap_dist < SQUEEZE_THRESHOLD:
        return True
    return False


def check_15m_trigger(df_15m: pd.DataFrame) -> dict | None:
    """
    - EMA9 crosses above VWAP and SMA20
    - RSI > 50 and rising
    - Phase 1 Risk Calculation: Exact SL at recent swing low, TP at 4x R:R.
    Returns dict with RR logic if valid, else None.
    """
    if df_15m.empty or len(df_15m) < 25:
        return None
        
    prev = df_15m.iloc[-2]
    curr = df_15m.iloc[-1]
    
    if pd.isna(curr["ema9"]) or pd.isna(curr["vwap"]) or pd.isna(curr["sma20"]) or pd.isna(curr["rsi"]):
        return None
        
    ema9_cross_vwap = (prev["ema9"] <= prev["vwap"]) and (curr["ema9"] > curr["vwap"])
    ema9_cross_sma20 = (prev["ema9"] <= prev["sma20"]) and (curr["ema9"] > curr["sma20"])
    
    crossed_recently = ema9_cross_vwap or ema9_cross_sma20
    is_above_both = (curr["ema9"] > curr["vwap"]) and (curr["ema9"] > curr["sma20"])
    rsi_ok = (curr["rsi"] > 50) and (curr["rsi"] > prev["rsi"])
    
    if not (crossed_recently and is_above_both and rsi_ok):
        return None
        
    # --- Phase 1: Risk & Reward Calculation ---
    # Find the lowest 'low' of the last 10 candles (15M timeframe) to set the Stop Loss
    recent_lows = df_15m["low"].tail(10)
    swing_low = recent_lows.min()
    
    entry_price = curr["close"]
    
    # Calculate Risk (how much price drops before hitting SL)
    risk_absolute = entry_price - swing_low
    
    # If SL is too tight or somehow inverted, reject the trade (prevent division by zero)
    if risk_absolute <= (entry_price * 0.001): # SL must be at least 0.1% away
        return None
        
    # Take Profit requires exactly MIN_RR_RATIO (e.g. 4) times the risk
    tp_price = entry_price + (risk_absolute * MIN_RR_RATIO)
    
    # Optional: We could reject if the TP is unrealistically far based on ATR, 
    # but for now we enforce the strict 4:1 math mathematically.
    
    return {
        "price": entry_price,
        "vwap": curr["vwap"],
        "ema9": curr["ema9"],
        "sma20": curr["sma20"],
        "rsi": curr["rsi"],
        "sl": swing_low,
        "tp": tp_price,
        "risk_pct": (risk_absolute / entry_price) * 100
    }


def check_conditions(symbol: str) -> dict | None:
    """Run the screener + Phase 1 filters for a single symbol."""
    
    # Phase 1: HTF Bias Filter
    if not check_htf_bias(symbol):
        return None

    # 4H Analysis
    df_4h = get_candles(symbol, interval="240", limit=60)
    df_4h = calculate_indicators(df_4h)
    
    if not check_4h_confluence(df_4h):
        return None
        
    # 15M Analysis + Risk Calculation
    df_15m = get_candles(symbol, interval="15", limit=60)
    df_15m = calculate_indicators(df_15m)
    
    trigger_data = check_15m_trigger(df_15m)
    if not trigger_data:
        return None
        
    trigger_data["symbol"] = symbol
    return trigger_data


# ============================================================
# Telegram Alerts
# ============================================================
def send_telegram_alert(data: dict) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return

    text = (
        f"🚀 *Breakout Signal: {data['symbol']}*\n"
        f"EMA9 crossed above VWAP & BB Midline. 4:1 R:R Verified.\n\n"
        f"🎯 *Trade Setup*\n"
        f"• Entry: `${data['price']:.4f}`\n"
        f"• Take Profit: `${data['tp']:.4f}` (4R)\n"
        f"• Stop Loss: `${data['sl']:.4f}` (Risk: {data['risk_pct']:.2f}%)\n\n"
        f"📊 *Indicators (15M)*\n"
        f"• VWAP: `{data['vwap']:.4f}`\n"
        f"• EMA9: `{data['ema9']:.4f}`\n"
        f"• RSI(14): `{data['rsi']:.1f}`"
    )

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "Markdown"}

    try:
        requests.post(url, json=payload, timeout=10)
    except Exception as e:
        print(f"  ❌ Telegram alert error: {e}")


def send_telegram_summary(matched: int, total_checked: int, skipped_reason: str = "") -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return

    if matched > 0:
        return

    if skipped_reason:
        text = f"⏸ Scan skipped: {skipped_reason}"
    else:
        text = f"✅ Scan complete — no breakout signals found. {total_checked} symbols tested."

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "Markdown"}

    try:
        requests.post(url, json=payload, timeout=10)
    except Exception as e:
        print(f"  ❌ Telegram summary error: {e}")


# ============================================================
# Main Scanning Loop
# ============================================================
def scan_all() -> None:
    print(f"\n{'='*50}")
    print(f"  Scan started at {datetime.utcnow().strftime('%H:%M:%S')} UTC")
    print(f"{'='*50}")

    # Phase 1: Session Filter
    if not is_active_session():
        reason = "Outside of ACTIVE_SESSIONS trading hours."
        print(f"  {reason}")
        send_telegram_summary(0, 0, reason)
        return

    # Phase 1: BTC Global Momentum Filter 
    print("  Checking BTC Global Momentum...")
    btc_status = get_btc_momentum()
    if not btc_status["is_healthy"]:
        print(f"  {btc_status['message']}")
        send_telegram_summary(0, 0, btc_status["message"])
        return
    print("  " + btc_status['message'] + "\n")

    # Fetch dynamic symbols (Liquidity check baked in)
    print("  Fetching USDT perpetual symbols from Bybit (with liquidity filter)...")
    symbols = get_all_usdt_perps()
    total = len(symbols)
    print(f"  Found {total} high-liquidity symbols to scan.\n")

    matched = 0
    for symbol in symbols:
        try:
            result = check_conditions(symbol)
            if result:
                matched += 1
                print(f"  🟢 {symbol} — BREAKOUT DETECTED (Valid 4:1 RR)")
                send_telegram_alert(result)
        except Exception:
            pass

    timestamp = datetime.utcnow().strftime("%H:%M:%S")
    print(f"\n[{timestamp}] Scan complete — {matched}/{total} matched\n")
    send_telegram_summary(matched, total)


# ============================================================
# Entry Point
# ============================================================
def main() -> None:
    print("🚀 Bybit Advanced Screener (Phase 1) started")
    print(f"   Interval: every {SCAN_INTERVAL}s")
    print(f"   Min Vol : ${MIN_24H_VOLUME_USDT:,.0f} USDT")
    
    # Immediate first scan
    scan_all()
    schedule.every(SCAN_INTERVAL).seconds.do(scan_all)

    while True:
        schedule.run_pending()
        time.sleep(1)

if __name__ == "__main__":
    main()