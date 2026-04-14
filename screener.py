#!/usr/bin/env python3
"""
screener.py — Bybit Crypto Screener
Scans all Bybit USDT perpetuals dynamically.
Strategy:
  - 4H: Price > VWAP, Price > EMA9, EMA9 & VWAP near BB Midline (SMA20)
  - 15M: EMA9 crossed above VWAP & BB Midline, RSI > 50 and rising.
Sends Telegram alerts and a heartbeat summary.
"""

import time
from datetime import datetime

import pandas as pd
import requests
import schedule
from pybit.unified_trading import HTTP
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator, SMAIndicator

from config import (
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    SCAN_INTERVAL,
    SQUEEZE_THRESHOLD,
)

# Initialize Bybit public session
session = HTTP(testnet=False)


# ============================================================
# Data Fetching
# ============================================================
def get_all_usdt_perps() -> list:
    """
    Fetch all active USDT perpetual symbols from Bybit dynamically.
    Handles pagination.
    """
    symbols = []
    cursor = None
    try:
        while True:
            response = session.get_instruments_info(
                category="linear",
                limit=1000,
                cursor=cursor
            )
            result = response.get("result", {})
            for item in result.get("list", []):
                # Filter for USDT futures that are currently trading
                if item.get("quoteCoin") == "USDT" and item.get("status") == "Trading":
                    symbols.append(item["symbol"])
            
            cursor = result.get("nextPageCursor")
            if not cursor:
                break
    except Exception as e:
        print(f"Error fetching symbols: {e}")
    
    return symbols


def get_candles(symbol: str, interval: str, limit: int = 200) -> pd.DataFrame:
    """
    Fetch OHLCV klines from Bybit. Bybit returns newest first, so we reverse it.
    Args:
        symbol: Trading pair (e.g., 'BTCUSDT')
        interval: '240' for 4H, '15' for 15M
        limit: Max candles to fetch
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

    # Bybit kline format: [startTime, open, high, low, close, volume, turnover]
    df = pd.DataFrame(klines, columns=[
        "open_time", "open", "high", "low", "close", "volume", "turnover"
    ])
    
    # Needs to be chronologically sorted (oldest first) for indicator calculations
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
    Returns df with added indicator columns.
    """
    if len(df) < 25:
        return df

    # RSI(14)
    df["rsi"] = RSIIndicator(close=df["close"], window=14).rsi()

    # EMA9
    df["ema9"] = EMAIndicator(close=df["close"], window=9).ema_indicator()

    # SMA20 / BB Midline
    df["sma20"] = SMAIndicator(close=df["close"], window=20).sma_indicator()

    # VWAP: (High + Low + Close) / 3 * Volume weighted
    typical_price = (df["high"] + df["low"] + df["close"]) / 3.0
    df["vwap"] = (typical_price * df["volume"]).cumsum() / df["volume"].cumsum()
    
    return df


# ============================================================
# Condition Checks
# ============================================================
def check_4h_confluence(df_4h: pd.DataFrame) -> bool:
    """
    Higher Time Frame (4H):
    - Price > VWAP
    - Price > EMA9
    - EMA9 and VWAP are within 0.5% of SMA20 (BB Midline)
    """
    if df_4h.empty or len(df_4h) < 25:
        return False
        
    latest = df_4h.iloc[-1]
    
    price = latest["close"]
    vwap = latest["vwap"]
    ema9 = latest["ema9"]
    sma20 = latest["sma20"]
    
    if pd.isna(price) or pd.isna(vwap) or pd.isna(ema9) or pd.isna(sma20):
        return False

    # Check price is above VWAP and EMA9
    if not (price > vwap and price > ema9):
        return False
        
    # Check squeeze: EMA9 and VWAP within 0.5% (SQUEEZE_THRESHOLD) of SMA20
    # Spread formula: abs(value - target) / target * 100
    ema9_dist = abs(ema9 - sma20) / sma20 * 100
    vwap_dist = abs(vwap - sma20) / sma20 * 100
    
    if ema9_dist < SQUEEZE_THRESHOLD and vwap_dist < SQUEEZE_THRESHOLD:
        return True
        
    return False


def check_15m_trigger(df_15m: pd.DataFrame) -> bool:
    """
    Lower Time Frame (15M):
    - Wait for EMA9 to cross above VWAP and BB Midline (SMA20)
    - RSI(14) > 50 and rising
    """
    if df_15m.empty or len(df_15m) < 25:
        return False
        
    prev = df_15m.iloc[-2]
    curr = df_15m.iloc[-1]
    
    # Check for NaN
    if pd.isna(curr["ema9"]) or pd.isna(curr["vwap"]) or pd.isna(curr["sma20"]) or pd.isna(curr["rsi"]):
        return False
        
    # Condition: EMA9 crossed above VWAP
    ema9_cross_vwap = (prev["ema9"] <= prev["vwap"]) and (curr["ema9"] > curr["vwap"])
    
    # Condition: EMA9 crossed above SMA20
    ema9_cross_sma20 = (prev["ema9"] <= prev["sma20"]) and (curr["ema9"] > curr["sma20"])
    
    # Must cross BOTH or have crossed one and remains above the other while crossing the second...
    # For a strict breakout: "EMA9 crossed above VWAP and BB Midline"
    # To prevent missing consecutive crosses, we accept if it crossed at least one of them right now, 
    # and is CURRENTLY above both.
    crossed_recently = ema9_cross_vwap or ema9_cross_sma20
    is_above_both = (curr["ema9"] > curr["vwap"]) and (curr["ema9"] > curr["sma20"])
    
    # RSI > 50 and rising
    rsi_ok = (curr["rsi"] > 50) and (curr["rsi"] > prev["rsi"])
    
    return crossed_recently and is_above_both and rsi_ok


def check_conditions(symbol: str) -> dict | None:
    """
    Run the full screening pipeline for a single Bybit symbol.
    """
    # --- 4H Analysis ---
    df_4h = get_candles(symbol, interval="240", limit=50)
    df_4h = calculate_indicators(df_4h)
    
    if not check_4h_confluence(df_4h):
        return None
        
    # --- 15M Analysis ---
    df_15m = get_candles(symbol, interval="15", limit=100)
    df_15m = calculate_indicators(df_15m)
    
    if not check_15m_trigger(df_15m):
        return None
        
    # All conditions passed. We collect data for the alert.
    curr_15m = df_15m.iloc[-1]
    
    return {
        "symbol": symbol,
        "price": curr_15m["close"],
        "vwap": curr_15m["vwap"],
        "ema9": curr_15m["ema9"],
        "sma20": curr_15m["sma20"],
        "rsi": curr_15m["rsi"]
    }


# ============================================================
# Telegram Alerts
# ============================================================
def send_telegram_alert(data: dict) -> None:
    """
    Send the breakout signal alert message.
    """
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return

    text = (
        f"🚀 *Breakout Signal: {data['symbol']}*\n"
        f"EMA9 crossed above VWAP and BB Midline. RSI confirms bullish momentum.\n\n"
        f"💰 Current Price: `${data['price']:.4f}`\n"
        f"📊 VWAP: `{data['vwap']:.4f}`\n"
        f"📈 EMA9: `{data['ema9']:.4f}`\n"
        f"📈 SMA20 (BB Mid): `{data['sma20']:.4f}`\n"
        f"📊 RSI(14): `{data['rsi']:.1f}`\n"
        f"⏱ Timeframe: 15M Trigger (4H Confluence)"
    )

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "Markdown"
    }

    try:
        requests.post(url, json=payload, timeout=10)
    except Exception as e:
        print(f"  ❌ Telegram alert error for {data['symbol']}: {e}")


def send_telegram_summary(matched: int, total_checked: int) -> None:
    """
    Send a Telegram summary after every scan cycle.
    """
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return

    if matched > 0:
        # Breakout signals were already sent individually.
        return

    text = f"✅ Scan complete — no breakout signals found. {total_checked} symbols scanned."

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "Markdown"
    }

    try:
        requests.post(url, json=payload, timeout=10)
    except Exception as e:
        print(f"  ❌ Telegram summary error: {e}")


# ============================================================
# Main Scanning Loop
# ============================================================
def scan_all() -> None:
    matched = 0
    
    print(f"\n{'='*50}")
    print(f"  Scan started at {datetime.now().strftime('%H:%M:%S')}")
    print(f"{'='*50}")
    
    # 1. Fetch dynamic symbols
    print("  Fetching USDT perpetual symbols from Bybit...")
    symbols = get_all_usdt_perps()
    total = len(symbols)
    print(f"  Found {total} symbols to scan.\n")

    # 2. Iterate and check conditions
    for symbol in symbols:
        try:
            result = check_conditions(symbol)
            if result:
                matched += 1
                print(f"  🟢 {symbol} — BREAKOUT DETECTED")
                send_telegram_alert(result)
            else:
                pass # Suppress output for unmatched to keep logs clean
                
        except Exception as exc:
            # Uncomment below if you want verbose error logs per symbol
            # print(f"  🔴 {symbol} — ERROR: {exc}")
            pass

    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"\n[{timestamp}] Scan complete — {matched}/{total} matched\n")

    # 3. Always notify Telegram summary
    send_telegram_summary(matched, total)


# ============================================================
# Entry Point
# ============================================================
def main() -> None:
    print("🚀 Bybit Crypto Screener started")
    print(f"   Interval: every {SCAN_INTERVAL}s")
    print(f"   Squeeze : {SQUEEZE_THRESHOLD}% threshold")
    print(f"   Telegram: {'configured' if (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID) else 'NOT configured'}")

    # Immediate first scan
    scan_all()

    # Schedule recurring scans
    schedule.every(SCAN_INTERVAL).seconds.do(scan_all)

    while True:
        schedule.run_pending()
        time.sleep(1)


if __name__ == "__main__":
    main()