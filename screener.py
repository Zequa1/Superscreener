#!/usr/bin/env python3
"""
screener.py — Bybit Quantitative Trading System (Phase 3: Stateful Tracking)
Phase 3 Additions:
  - SQLite database tracking live trade signals.
  - Secondary schedule loop checking prices of open trades every 60s.
  - Live Telegram updates: Take Profit Hit, Stop Loss Hit, Stop moved to Breakeven.
"""

import time
from datetime import datetime
import numpy as np
import sqlite3

import pandas as pd
import requests
import schedule
from pybit.unified_trading import HTTP
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator, SMAIndicator, ADXIndicator

from config import (
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    SCAN_INTERVAL,
    SQUEEZE_THRESHOLD,
    MIN_24H_VOLUME_USDT,
    MIN_RR_RATIO,
    ACTIVE_SESSIONS,
    MIN_OI_INCREASE_PCT,
    REQUIRE_RSI_DIVERGENCE,
    TRADE_POLL_INTERVAL,
    BREAKEVEN_TRIGGER_R
)

# Initialize Bybit public session
session = HTTP(testnet=False)

# ============================================================
# Phase 3: Database setup
# ============================================================
def init_db():
    conn = sqlite3.connect('trades.db')
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            entry_price REAL NOT NULL,
            sl_price REAL NOT NULL,
            tp_price REAL NOT NULL,
            risk_absolute REAL NOT NULL,
            status TEXT DEFAULT 'OPEN',
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()

def insert_trade(symbol: str, entry: float, sl: float, tp: float, risk: float):
    conn = sqlite3.connect('trades.db')
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO trades (symbol, entry_price, sl_price, tp_price, risk_absolute)
        VALUES (?, ?, ?, ?, ?)
    ''', (symbol, entry, sl, tp, risk))
    conn.commit()
    conn.close()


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
    try:
        res = session.get_open_interest(category="linear", symbol=symbol, intervalTime="15min", limit=10)
        oi_data = res.get("result", {}).get("list", [])
        if len(oi_data) < 5:
            return {"is_rising": False, "pct_change": 0.0}
            
        current_oi = float(oi_data[0]["openInterest"])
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
    if len(df_alt) < 25 or len(df_btc) < 25:
        return False
    alt_roc = (df_alt["close"].iloc[-1] - df_alt["close"].iloc[-25]) / df_alt["close"].iloc[-25]
    btc_roc = (df_btc["close"].iloc[-1] - df_btc["close"].iloc[-25]) / df_btc["close"].iloc[-25]
    return alt_roc > btc_roc

def check_bullish_divergence(df: pd.DataFrame) -> bool:
    if len(df) < 20:
        return False
    recent = df.iloc[-8:]
    previous = df.iloc[-16:-8]
    return (recent["low"].min() < previous["low"].min()) and (recent["rsi"].min() > previous["rsi"].min())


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
    return df_4h.iloc[-1]["close"] > df_4h.iloc[-1]["sma50"]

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
    return ema9_dist < SQUEEZE_THRESHOLD and vwap_dist < SQUEEZE_THRESHOLD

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
        
    recent_lows = df_15m["low"].tail(10)
    swing_low = recent_lows.min()
    entry_price = curr["close"]
    risk_absolute = entry_price - swing_low
    
    if risk_absolute <= (entry_price * 0.001):
        return None
        
    tp_price = entry_price + (risk_absolute * MIN_RR_RATIO)
    
    return {
        "price": entry_price,
        "vwap": curr["vwap"], "ema9": curr["ema9"],
        "sma20": curr["sma20"], "rsi": curr["rsi"],
        "sl": swing_low, "tp": tp_price,
        "risk_absolute": risk_absolute,
        "risk_pct": (risk_absolute / entry_price) * 100
    }

def check_conditions(symbol: str, df_btc_15m: pd.DataFrame) -> dict | None:
    if not check_htf_bias(symbol):
        return None
    df_4h = calculate_indicators(get_candles(symbol, interval="240", limit=60))
    if not check_4h_confluence(df_4h):
        return None
    df_15m = calculate_indicators(get_candles(symbol, interval="15", limit=60))
    
    trigger_data = check_15m_trigger(df_15m)
    if not trigger_data: return None
        
    if not check_alt_strength(df_15m, df_btc_15m): return None
        
    has_divergence = check_bullish_divergence(df_15m)
    if REQUIRE_RSI_DIVERGENCE and not has_divergence: return None
        
    oi_trend = get_open_interest_trend(symbol)
    if not oi_trend["is_rising"]: return None

    trigger_data["symbol"] = symbol
    trigger_data["oi_pct"] = oi_trend["pct_change"]
    trigger_data["divergence"] = has_divergence
    return trigger_data


# ============================================================
# Telegram Alerts
# ============================================================
def send_telegram_msg(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID: return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "Markdown"}, timeout=10)
    except Exception as e:
        print(f"  ❌ Telegram error: {e}")

def send_telegram_alert(data: dict) -> None:
    div_text = "✅ Yes" if data['divergence'] else "❌ No"
    text = (
        f"🚀 *Breakout Signal: {data['symbol']}*\n"
        f"EMA9 crossed above VWAP & BB Midline.\n\n"
        f"🎯 *Trade Setup*\n"
        f"• Entry: `${data['price']:.4f}`\n"
        f"• Take Profit: `${data['tp']:.4f}` (4R)\n"
        f"• Stop Loss: `${data['sl']:.4f}` ({data['risk_pct']:.2f}%)\n\n"
        f"🔥 *Orderflow & Momentum*\n"
        f"• OI Change: `+{data['oi_pct']:.2f}%`\n"
        f"• RSI Divergence: `{div_text}`\n"
    )
    send_telegram_msg(text)

def send_telegram_summary(matched: int, total_checked: int, skipped_reason: str = "") -> None:
    if matched > 0: return
    if skipped_reason:
        text = f"⏸ Scan skipped: {skipped_reason}"
    else:
        text = f"✅ Scan complete — no breakout signals found. {total_checked} symbols tested."
    send_telegram_msg(text)


# ============================================================
# Phase 3: Trade Tracker (Status Polling Loop)
# ============================================================
def poll_open_trades() -> None:
    """
    Checks realtime price of all OPEN trades in the database.
    Manages TP targets, SL limits, and Break-even moves.
    """
    try:
        conn = sqlite3.connect('trades.db')
        cursor = conn.cursor()
        cursor.execute("SELECT id, symbol, entry_price, sl_price, tp_price, risk_absolute, status FROM trades WHERE status IN ('OPEN', 'BREAKEVEN')")
        trades = cursor.fetchall()

        for trade in trades:
            trade_id, symbol, entry, sl, tp, risk, status = trade
            
            # Fetch current realtime price
            res = session.get_tickers(category="linear", symbol=symbol)
            ticker_list = res.get("result", {}).get("list", [])
            if not ticker_list: 
                continue
            
            current_price = float(ticker_list[0].get("lastPrice", 0))
            if current_price == 0:
                continue

            # Check TP
            if current_price >= tp:
                cursor.execute("UPDATE trades SET status = 'CLOSED_TP' WHERE id = ?", (trade_id,))
                send_telegram_msg(f"💰 *Take Profit Hit!*\n\nSymbol: `{symbol}`\nClosed at: `${current_price:.4f}`\nGain: `+4R`")
                continue

            # Check SL
            if current_price <= sl:
                if status == 'BREAKEVEN':
                    cursor.execute("UPDATE trades SET status = 'CLOSED_BE' WHERE id = ?", (trade_id,))
                    send_telegram_msg(f"🛡 *Stopped at Breakeven*\n\nSymbol: `{symbol}`\nClosed at: `${current_price:.4f}`")
                else:
                    cursor.execute("UPDATE trades SET status = 'CLOSED_SL' WHERE id = ?", (trade_id,))
                    send_telegram_msg(f"❌ *Stop Loss Hit!*\n\nSymbol: `{symbol}`\nClosed at: `${current_price:.4f}`\nLoss: `-1R`")
                continue

            # Check Trailing to Break-even (e.g., if price hits 2R)
            if status == 'OPEN':
                trigger_price = entry + (risk * BREAKEVEN_TRIGGER_R)
                if current_price >= trigger_price:
                    new_sl = entry # Move SL to entry
                    cursor.execute("UPDATE trades SET status = 'BREAKEVEN', sl_price = ? WHERE id = ?", (new_sl, trade_id))
                    send_telegram_msg(f"🚀 *Trade Managing: {symbol}*\n\nPrice hit {BREAKEVEN_TRIGGER_R}R target!\nMoving Stop Loss to Breakeven (`${new_sl:.4f}`). Risk is now zero.")
        
        conn.commit()
    except Exception as e:
        print(f"Error polling trades: {e}")
    finally:
        conn.close()


# ============================================================
# Main Scanning Loop
# ============================================================
def scan_all() -> None:
    print(f"\n{'='*50}")
    print(f"  Scan started at {datetime.utcnow().strftime('%H:%M:%S')} UTC")
    
    if not is_active_session():
        send_telegram_summary(0, 0, "Outside of ACTIVE_SESSIONS trading hours.")
        return

    btc_status = get_btc_momentum()
    if not btc_status["is_healthy"]:
        send_telegram_summary(0, 0, btc_status["message"])
        return

    df_btc_15m = get_candles("BTCUSDT", interval="15", limit=60)
    symbols = get_all_usdt_perps()
    total = len(symbols)
    
    matched = 0
    for symbol in symbols:
        if symbol == "BTCUSDT": continue
        try:
            result = check_conditions(symbol, df_btc_15m)
            if result:
                matched += 1
                # Insert into Phase 3 Database
                insert_trade(symbol, result['price'], result['sl'], result['tp'], result['risk_absolute'])
                print(f"  🟢 {symbol} — BREAKOUT DETECTED: Added to Trade Tracker")
                send_telegram_alert(result)
        except Exception:
            pass

    print(f"\n[{datetime.utcnow().strftime('%H:%M:%S')}] Scan complete — {matched}/{total} matched\n")
    send_telegram_summary(matched, total, "")


# ============================================================
# Entry Point
# ============================================================
def main() -> None:
    print("🚀 Bybit Quantitative Trading System (Full Suite) started")
    init_db() # Create tables if not exist
    
    # Schedule Scanning (e.g. 5m)
    scan_all()
    schedule.every(SCAN_INTERVAL).seconds.do(scan_all)
    
    # Schedule Phase 3 Polling (e.g. 1m)
    schedule.every(TRADE_POLL_INTERVAL).seconds.do(poll_open_trades)

    while True:
        schedule.run_pending()
        time.sleep(1)

if __name__ == "__main__":
    main()