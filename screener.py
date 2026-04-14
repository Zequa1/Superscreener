#!/usr/bin/env python3
"""
screener.py — Bybit Crypto Screener (Phase 2: Orderflow & Divergences)
Phase 2 Additions:
  - Alt Strength: Coin must outperform BTC over the last 24 candles.
  - Open Interest: OI must be rising to confirm institutional participation.
  - RSI Bullish Divergence: Detect if price made a lower low while RSI made a higher low.
  - Note: CVD is not possible via Bybit REST API without massive websocket aggregation.
"""

import time
from datetime import datetime
import numpy as np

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
    ACTIVE_SESSIONS,
    MIN_OI_INCREASE_PCT,
    REQUIRE_RSI_DIVERGENCE
)

# Initialize Bybit public session
session = HTTP(testnet=False)


# ============================================================
# Phase 1: Global Market Filters
# ============================================================
def is_active_session() -> bool:
    utc_hour = datetime.utcnow().hour
    for start_hr, end_hr in ACTIVE_SESSIONS:
        if start_hr <= utc_hour < end_hr:
            return True
    return False

def get_btc_momentum() -> dict:
    try:
        df_daily = get_candles("BTCUSDT", interval="D", limit=50)
        if df_daily.empty or len(df_daily) < 30:
            return {"is_healthy": False, "message": "Not enough BTC data"}
            
        adx_ind = ADXIndicator(high=df_daily["high"], low=df_daily["low"], close=df_daily["close"], window=14)
        df_daily["adx"] = adx_ind.adx()
        df_daily["ema50"] = EMAIndicator(close=df_daily["close"], window=50).ema_indicator()
        
        latest = df_daily.iloc[-1]
        is_uptrend = latest["close"] > latest["ema50"]
        has_momentum = latest["adx"] > 20
        
        if not is_uptrend:
            return {"is_healthy": False, "message": "BTC Daily is Bearish (Price < EMA50). Pausing Longs."}
        if not has_momentum:
            return {"is_healthy": False, "message": f"BTC Daily lacks trend momentum (ADX: {latest['adx']:.1f} < 20). Choppy market."}
            
        return {"is_healthy": True, "message": "BTC is trending and healthy."}

    except Exception as e:
        print(f"Error checking BTC Momentum: {e}")
        return {"is_healthy": False, "message": "Error fetching BTC data."}


# ============================================================
# Data Fetching
# ============================================================
def get_all_usdt_perps() -> list:
    symbols = []
    try:
        response = session.get_tickers(category="linear", limit=1000)
        result = response.get("result", {})
        for item in result.get("list", []):
            symbol = item.get("symbol", "")
            if symbol.endswith("USDT"):
                turnover_24h = float(item.get("turnover24h", 0))
                if turnover_24h >= MIN_24H_VOLUME_USDT:
                    symbols.append(symbol)
    except Exception as e:
        print(f"Error fetching symbols: {e}")
    return symbols

def get_candles(symbol: str, interval: str, limit: int = 200) -> pd.DataFrame:
    try:
        res = session.get_kline(category="linear", symbol=symbol, interval=interval, limit=limit)
        klines = res.get("result", {}).get("list", [])
        if not klines:
            return pd.DataFrame()

        df = pd.DataFrame(klines, columns=["open_time", "open", "high", "low", "close", "volume", "turnover"])
        df = df.iloc[::-1].reset_index(drop=True)
        for col in ("open", "high", "low", "close", "volume"):
            df[col] = df[col].astype(float)
        return df
    except Exception:
        return pd.DataFrame()


# ============================================================
# Phase 2: Orderflow & Market Context
# ============================================================
def get_open_interest_trend(symbol: str) -> dict:
    """
    Fetches the historical Open Interest and calculates if it has increased.
    Returns {"is_rising": bool, "pct_change": float}
    """
    try:
        # Fetch 15min OI data (matches our 15M trigger timeframe)
        res = session.get_open_interest(category="linear", symbol=symbol, intervalTime="15min", limit=10)
        oi_data = res.get("result", {}).get("list", [])
        
        if len(oi_data) < 5:
            return {"is_rising": False, "pct_change": 0.0}
            
        # oi_data is newest first
        current_oi = float(oi_data[0]["openInterest"])
        # Compare to OI from roughly 1 hour ago (4 candles * 15min)
        past_oi = float(oi_data[4]["openInterest"])
        
        if past_oi == 0:
            return {"is_rising": False, "pct_change": 0.0}
            
        pct_change = ((current_oi - past_oi) / past_oi) * 100
        is_rising = pct_change >= MIN_OI_INCREASE_PCT
        
        return {"is_rising": is_rising, "pct_change": pct_change}
        
    except Exception as e:
        print(f"Error fetching OI for {symbol}: {e}")
        return {"is_rising": False, "pct_change": 0.0}

def check_alt_strength(df_alt: pd.DataFrame, df_btc: pd.DataFrame) -> bool:
    """
    Compares the 24-period Rate of Change (ROC) of the Altcoin vs BTC.
    Requires the altcoin to be outperforming BTC.
    """
    if len(df_alt) < 25 or len(df_btc) < 25:
        return False
        
    alt_roc = (df_alt["close"].iloc[-1] - df_alt["close"].iloc[-25]) / df_alt["close"].iloc[-25]
    btc_roc = (df_btc["close"].iloc[-1] - df_btc["close"].iloc[-25]) / df_btc["close"].iloc[-25]
    
    return alt_roc > btc_roc

def check_bullish_divergence(df: pd.DataFrame) -> bool:
    """
    Looks for a basic RSI Bullish Divergence over the last 15 candles.
    Lower price low, but higher RSI low.
    """
    if len(df) < 20:
        return False
        
    # Split the last 16 candles into two blocks (recent 8 vs previous 8)
    recent = df.iloc[-8:]
    previous = df.iloc[-16:-8]
    
    recent_price_low = recent["low"].min()
    prev_price_low = previous["low"].min()
    
    recent_rsi_low = recent["rsi"].min()
    prev_rsi_low = previous["rsi"].min()
    
    # Bullish Divergence = Price makes Lower Low, but RSI makes Higher Low
    price_lower_low = recent_price_low < prev_price_low
    rsi_higher_low = recent_rsi_low > prev_rsi_low
    
    return price_lower_low and rsi_higher_low


# ============================================================
# Indicator Calculations
# ============================================================
def calculate_indicators(df: pd.DataFrame) -> pd.DataFrame:
    if len(df) < 50:
        return df

    df["rsi"] = RSIIndicator(close=df["close"], window=14).rsi()
    df["ema9"] = EMAIndicator(close=df["close"], window=9).ema_indicator()
    df["sma20"] = SMAIndicator(close=df["close"], window=20).sma_indicator()
    df["sma50"] = SMAIndicator(close=df["close"], window=50).sma_indicator()

    typical_price = (df["high"] + df["low"] + df["close"]) / 3.0
    df["vwap"] = (typical_price * df["volume"]).cumsum() / df["volume"].cumsum()
    
    return df


# ============================================================
# Condition Checks
# ============================================================
def check_htf_bias(symbol: str) -> bool:
    df_4h = get_candles(symbol, interval="240", limit=60)
    df_4h = calculate_indicators(df_4h)
    
    if df_4h.empty or len(df_4h) < 50:
        return False
        
    latest = df_4h.iloc[-1]
    return latest["close"] > latest["sma50"]


def check_4h_confluence(df_4h: pd.DataFrame) -> bool:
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
        
    # Phase 1: Risk & Reward Calculation
    recent_lows = df_15m["low"].tail(10)
    swing_low = recent_lows.min()
    entry_price = curr["close"]
    risk_absolute = entry_price - swing_low
    
    if risk_absolute <= (entry_price * 0.001):
        return None
        
    tp_price = entry_price + (risk_absolute * MIN_RR_RATIO)
    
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


def check_conditions(symbol: str, df_btc_15m: pd.DataFrame) -> dict | None:
    # HTF Bias
    if not check_htf_bias(symbol):
        return None

    # 4H Confluence
    df_4h = get_candles(symbol, interval="240", limit=60)
    df_4h = calculate_indicators(df_4h)
    if not check_4h_confluence(df_4h):
        return None
        
    # 15M Trigger
    df_15m = get_candles(symbol, interval="15", limit=60)
    df_15m = calculate_indicators(df_15m)
    
    trigger_data = check_15m_trigger(df_15m)
    if not trigger_data:
        return None
        
    # ----------------------------------------------------
    # Phase 2: Advanced Orderflow & Divergences
    # ----------------------------------------------------
    
    # 1. Alt Strength vs BTC
    if not check_alt_strength(df_15m, df_btc_15m):
        return None
        
    # 2. RSI Bullish Divergence
    has_divergence = check_bullish_divergence(df_15m)
    if REQUIRE_RSI_DIVERGENCE and not has_divergence:
        return None
        
    # 3. Open Interest (OI) Trend
    oi_trend = get_open_interest_trend(symbol)
    if not oi_trend["is_rising"]:
        return None

    trigger_data["symbol"] = symbol
    trigger_data["oi_pct"] = oi_trend["pct_change"]
    trigger_data["divergence"] = has_divergence
    return trigger_data


# ============================================================
# Telegram Alerts
# ============================================================
def send_telegram_alert(data: dict) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return

    div_text = "✅ Yes" if data['divergence'] else "❌ No"
    
    text = (
        f"🚀 *Breakout Signal: {data['symbol']}*\n"
        f"EMA9 crossed above VWAP & BB Midline. 4:1 R:R Verified.\n\n"
        f"🎯 *Trade Setup*\n"
        f"• Entry: `${data['price']:.4f}`\n"
        f"• Take Profit: `${data['tp']:.4f}` (4R)\n"
        f"• Stop Loss: `${data['sl']:.4f}` (Risk: {data['risk_pct']:.2f}%)\n\n"
        f"🔥 *Orderflow & Momentum*\n"
        f"• Open Interest: `+{data['oi_pct']:.2f}%` (Rising)\n"
        f"• Alt Strength: `Outperforming BTC`\n"
        f"• RSI Divergence: `{div_text}`\n\n"
        f"📊 *Indicators (15M)*\n"
        f"• VWAP: `{data['vwap']:.4f}` | RSI: `{data['rsi']:.1f}`"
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

    if not is_active_session():
        reason = "Outside of ACTIVE_SESSIONS trading hours."
        print(f"  {reason}")
        send_telegram_summary(0, 0, reason)
        return

    print("  Checking BTC Global Momentum...")
    btc_status = get_btc_momentum()
    if not btc_status["is_healthy"]:
        print(f"  {btc_status['message']}")
        send_telegram_summary(0, 0, btc_status["message"])
        return
    print("  " + btc_status['message'] + "\n")

    # Predict Alt Strength by fetching BTC 15M once
    df_btc_15m = get_candles("BTCUSDT", interval="15", limit=60)

    print("  Fetching USDT perpetual symbols from Bybit (with liquidity filter)...")
    symbols = get_all_usdt_perps()
    total = len(symbols)
    print(f"  Found {total} high-liquidity symbols to scan.\n")

    matched = 0
    for symbol in symbols:
        # Don't scan BTCUSDT (we use it as benchmark)
        if symbol == "BTCUSDT":
            continue
            
        try:
            result = check_conditions(symbol, df_btc_15m)
            if result:
                matched += 1
                print(f"  🟢 {symbol} — BREAKOUT DETECTED (Phase 2 Passed)")
                send_telegram_alert(result)
        except Exception:
            pass

    timestamp = datetime.utcnow().strftime("%H:%M:%S")
    print(f"\n[{timestamp}] Scan complete — {matched}/{total} matched\n")
    send_telegram_summary(matched, total, "")


# ============================================================
# Entry Point
# ============================================================
def main() -> None:
    print("🚀 Bybit Advanced Screener (Phase 2) started")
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