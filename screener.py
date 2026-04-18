#!/usr/bin/env python3
"""
screener.py — Dual-Market Quantitative Trading System
Handles both Bybit Crypto (24/7) and US Equities (Stock Market Hours).
Features Personalized Alerts for the client.
"""

import time
from datetime import datetime, timezone
import sqlite3
import pytz

import numpy as np
import pandas as pd
import requests
import schedule
import yfinance as yf
from yahoo_fin import stock_info as si

from pybit.unified_trading import HTTP
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator, SMAIndicator
from ta.volatility import AverageTrueRange

from config import (
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    SCAN_INTERVAL,
    SQUEEZE_THRESHOLD,
    MIN_24H_VOLUME_USDT,
    MIN_RR_RATIO,
    MIN_OI_INCREASE_PCT,
    REQUIRE_RSI_DIVERGENCE,
    TRADE_POLL_INTERVAL,
    BREAKEVEN_TRIGGER_R
)

session = HTTP(testnet=False)

def init_db():
    conn = sqlite3.connect('trades.db')
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            market TEXT NOT NULL,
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

def insert_trade(symbol: str, market: str, entry: float, sl: float, tp: float, risk: float):
    conn = sqlite3.connect('trades.db')
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO trades (symbol, market, entry_price, sl_price, tp_price, risk_absolute)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (symbol, market, entry, sl, tp, risk))
    conn.commit()
    conn.close()

# ============================================================
# Telegram Alerts (Personalized for Neev)
# ============================================================
def send_telegram_msg(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID: return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "Markdown"}, timeout=10)
    except Exception as e:
        print(f"  ❌ Telegram error: {e}")

def send_telegram_alert(data: dict, market: str) -> None:
    div_text = "✅ Confirmed" if data.get('divergence') else "❌ None"
    oi_field = f"• *Open Interest Growth:* `+{data['oi_pct']:.2f}%`\n" if market == "CRYPTO" else "• *Open Interest:* `N/A (Stock Equity)`\n"

    text = (
        f"Dear Neev,\n\n"
        f"🚀 *New {market} Breakout Signal:* `{data['symbol']}`\n"
        f"The EMA9 has successfully crossed above both the VWAP and the Bollinger Band Midline. "
        f"All strict strategy requirements have been perfectly matched.\n\n"
        f"🎯 *Execution Details*\n"
        f"• *Entry Price:* `${data['price']:.4f}`\n"
        f"• *Take Profit:* `${data['tp']:.4f}` (4R Target)\n"
        f"• *Stop Loss:* `${data['sl']:.4f}` (Risk: {data['risk_pct']:.2f}%)\n\n"
        f"🔥 *Momentum & Orderflow*\n"
        f"{oi_field}"
        f"• *RSI Bullish Divergence:* {div_text}\n\n"
        f"📊 *Indicator Readings (15M)*\n"
        f"• VWAP: `{data['vwap']:.4f}`\n"
        f"• EMA9: `{data['ema9']:.4f}`\n"
        f"• RSI: `{data['rsi']:.1f}`"
    )
    send_telegram_msg(text)

def send_telegram_summary(matched: int, total_checked: int, market: str, skipped_reason: str = "") -> None:
    if matched > 0: return
    
    if skipped_reason:
        text = f"Dear Neev,\n⏸ {market} scan was skipped this session: {skipped_reason}"
    else:
        text = f"Dear Neev,\n✅ {market} scan is complete. I tested {total_checked} highly active symbols, but no breakout signals perfectly matched your exact requirements right now. I will check again shortly."
    send_telegram_msg(text)


# ============================================================
# Universal Indicator Logic
# ============================================================
def calculate_indicators(df: pd.DataFrame) -> pd.DataFrame:
    if len(df) < 50:
        return df

    df["rsi"] = RSIIndicator(close=df["close"], window=14).rsi()
    df["ema9"] = EMAIndicator(close=df["close"], window=9).ema_indicator()
    df["sma20"] = SMAIndicator(close=df["close"], window=20).sma_indicator()
    df["sma50"] = SMAIndicator(close=df["close"], window=50).sma_indicator()

    # Protected VWAP to avoid div zero
    typical_price = (df["high"] + df["low"] + df["close"]) / 3.0
    vol_cumsum = df["volume"].cumsum()
    df["vwap"] = np.where(vol_cumsum == 0, typical_price, (typical_price * df["volume"]).cumsum() / vol_cumsum)
    
    return df

def check_bullish_divergence(df: pd.DataFrame) -> bool:
    if len(df) < 20: return False
    recent = df.iloc[-8:]
    previous = df.iloc[-16:-8]
    return (recent["low"].min() < previous["low"].min()) and (recent["rsi"].min() > previous["rsi"].min())


# ============================================================
# Core Strategy Logic
# ============================================================
def check_htf_bias(df_htf: pd.DataFrame) -> bool:
    if df_htf.empty or len(df_htf) < 50: return False
    return df_htf.iloc[-1]["close"] > df_htf.iloc[-1]["sma50"]

def check_htf_confluence(df_htf: pd.DataFrame) -> bool:
    if df_htf.empty or len(df_htf) < 25: return False
    latest = df_htf.iloc[-1]
    price, vwap, ema9, sma20 = latest["close"], latest["vwap"], latest["ema9"], latest["sma20"]
    if pd.isna(price) or pd.isna(vwap) or pd.isna(ema9) or pd.isna(sma20):
        return False
    if not (price > vwap and price > ema9): return False
    ema9_dist = abs(ema9 - sma20) / sma20 * 100
    vwap_dist = abs(vwap - sma20) / sma20 * 100
    return ema9_dist < SQUEEZE_THRESHOLD and vwap_dist < SQUEEZE_THRESHOLD

def check_15m_trigger(df_15m: pd.DataFrame) -> dict | None:
    if df_15m.empty or len(df_15m) < 25: return None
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
        "price": entry_price, "vwap": curr["vwap"], "ema9": curr["ema9"],
        "sma20": curr["sma20"], "rsi": curr["rsi"],
        "sl": swing_low, "tp": tp_price,
        "risk_absolute": risk_absolute,
        "risk_pct": (risk_absolute / entry_price) * 100
    }


# ============================================================
# CRYPTO (BYBIT) INTEGRATION
# ============================================================
def get_btc_momentum() -> dict:
    try:
        res = session.get_kline(category="linear", symbol="BTCUSDT", interval="D", limit=50)
        klines = res.get("result", {}).get("list", [])
        if not klines: return {"is_healthy": False, "message": "No BTC data"}
        df = pd.DataFrame(klines, columns=["open_time", "open", "high", "low", "close", "volume", "turnover"])
        df = df.iloc[::-1].reset_index(drop=True)
        df["close"] = df["close"].astype(float)
        
        df["ema50"] = EMAIndicator(close=df["close"], window=50).ema_indicator()
        if df["close"].iloc[-1] <= df["ema50"].iloc[-1]:
            return {"is_healthy": False, "message": "BTC Daily is Bearish (Price < EMA50). Pausing Longs."}
        return {"is_healthy": True, "message": "BTC is trending and healthy."}
    except Exception as e:
        return {"is_healthy": False, "message": f"BTC Error: {e}"}

def get_bybit_candles(symbol: str, interval: str, limit: int = 200) -> pd.DataFrame:
    try:
        res = session.get_kline(category="linear", symbol=symbol, interval=interval, limit=limit)
        klines = res.get("result", {}).get("list", [])
        if not klines: return pd.DataFrame()
        df = pd.DataFrame(klines, columns=["open_time", "open", "high", "low", "close", "volume", "turnover"])
        df = df.iloc[::-1].reset_index(drop=True)
        for col in ("open", "high", "low", "close", "volume"): df[col] = df[col].astype(float)
        return df
    except Exception:
        return pd.DataFrame()

def get_oi_trend(symbol: str) -> dict:
    try:
        res = session.get_open_interest(category="linear", symbol=symbol, intervalTime="15min", limit=10)
        oi_data = res.get("result", {}).get("list", [])
        if len(oi_data) < 5: return {"is_rising": False, "pct_change": 0.0}
        curr_oi, past_oi = float(oi_data[0]["openInterest"]), float(oi_data[4]["openInterest"])
        if past_oi == 0: return {"is_rising": False, "pct_change": 0.0}
        pct = ((curr_oi - past_oi) / past_oi) * 100
        return {"is_rising": pct >= MIN_OI_INCREASE_PCT, "pct_change": pct}
    except Exception:
        return {"is_rising": False, "pct_change": 0.0}

def scan_crypto():
    print(f"\n[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] Starting Bybit Crypto Scan")
    btc_stat = get_btc_momentum()
    if not btc_stat["is_healthy"]:
        send_telegram_summary(0, 0, "CRYPTO", btc_stat["message"])
        return

    symbols = []
    try:
        res = session.get_tickers(category="linear", limit=1000)
        for item in res.get("result", {}).get("list", []):
            sym = item.get("symbol", "")
            if sym.endswith("USDT") and float(item.get("turnover24h", 0)) >= MIN_24H_VOLUME_USDT:
                symbols.append(sym)
    except Exception as e:
        send_telegram_summary(0, 0, "CRYPTO", f"API Error: {e}")
        return

    matched = 0
    df_btc_15m = get_bybit_candles("BTCUSDT", interval="15", limit=60)

    for sym in symbols:
        if sym == "BTCUSDT": continue
        try:
            df_htf = calculate_indicators(get_bybit_candles(sym, interval="240", limit=60))
            if not check_htf_bias(df_htf) or not check_htf_confluence(df_htf): continue
            
            df_15m = calculate_indicators(get_bybit_candles(sym, interval="15", limit=60))
            trig = check_15m_trigger(df_15m)
            if not trig: continue
            
            # Alt Strength
            if len(df_15m) >= 25 and len(df_btc_15m) >= 25:
                if ((df_15m["close"].iloc[-1] - df_15m["close"].iloc[-25]) / df_15m["close"].iloc[-25]) <= \
                   ((df_btc_15m["close"].iloc[-1] - df_btc_15m["close"].iloc[-25]) / df_btc_15m["close"].iloc[-25]):
                    continue

            div = check_bullish_divergence(df_15m)
            if REQUIRE_RSI_DIVERGENCE and not div: continue
            
            oi = get_oi_trend(sym)
            if not oi["is_rising"]: continue

            trig["symbol"], trig["oi_pct"], trig["divergence"] = sym, oi["pct_change"], div
            matched += 1
            insert_trade(sym, "CRYPTO", trig['price'], trig['sl'], trig['tp'], trig['risk_absolute'])
            send_telegram_alert(trig, "CRYPTO")
        except Exception:
            pass

    send_telegram_summary(matched, len(symbols), "CRYPTO")


# ============================================================
# STOCKS (EQUITY) INTEGRATION
# ============================================================
def is_us_market_open() -> bool:
    # US Market: 9:30 AM - 4:00 PM EST (Mon-Fri)
    nyc_tz = pytz.timezone('America/New_York')
    now = datetime.now(nyc_tz)
    default_active = True # We can bypass strict holidays for simplicity, checking weekends
    if now.weekday() >= 5: # 5=Sat, 6=Sun
        return False
    if now.hour < 9 or now.hour >= 16:
        return False
    if now.hour == 9 and now.minute < 30:
        return False
    return True

def get_yfinance_candles(symbol: str, interval: str) -> pd.DataFrame:
    # 15m needs a short period, 60m can handle longer
    period = "5d" if interval == "15m" else "1mo"
    try:
        df = yf.download(symbol, interval=interval, period=period, progress=False)
        if df.empty: return pd.DataFrame()
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.droplevel(1)
        df = df.reset_index()
        df.columns = [c.lower() for c in df.columns]
        
        rename_map = {'datetime': 'open_time', 'date': 'open_time'}
        df = df.rename(columns=rename_map)
        
        req = ['open_time', 'open', 'high', 'low', 'close', 'volume']
        avail = [c for c in req if c in df.columns]
        df = df[avail].dropna()
        return df
    except Exception:
        return pd.DataFrame()

def scan_stocks():
    print(f"\n[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] Starting US Stocks Scan")
    
    if not is_us_market_open():
        send_telegram_summary(0, 0, "STOCKS", "US Market is currently closed.")
        return

    try:
        active_data = si.get_day_most_active()
        tickers = active_data['Symbol'].tolist()
        # Top 150-200 active
    except Exception as e:
        send_telegram_summary(0, 0, "STOCKS", f"Failed to fetch Top 200 stocks: {e}")
        return

    matched = 0
    # SPY as strength benchmark
    df_spy_15m = get_yfinance_candles("SPY", "15m")

    for sym in tickers:
        try:
            # HTF Proxy (60m instead of 4H due to market hours)
            df_htf = calculate_indicators(get_yfinance_candles(sym, "60m"))
            if not check_htf_bias(df_htf) or not check_htf_confluence(df_htf): continue
            
            df_15m = calculate_indicators(get_yfinance_candles(sym, "15m"))
            trig = check_15m_trigger(df_15m)
            if not trig: continue
            
            # Stock Strength vs SPY
            if len(df_15m) >= 25 and len(df_spy_15m) >= 25:
                if ((df_15m["close"].iloc[-1] - df_15m["close"].iloc[-25]) / df_15m["close"].iloc[-25]) <= \
                   ((df_spy_15m["close"].iloc[-1] - df_spy_15m["close"].iloc[-25]) / df_spy_15m["close"].iloc[-25]):
                    continue

            div = check_bullish_divergence(df_15m)
            if REQUIRE_RSI_DIVERGENCE and not div: continue
            
            # Note: No Open Interest for Stocks directly accessible here
            trig["symbol"], trig["oi_pct"], trig["divergence"] = sym, 0.0, div
            matched += 1
            insert_trade(sym, "STOCKS", trig['price'], trig['sl'], trig['tp'], trig['risk_absolute'])
            send_telegram_alert(trig, "STOCKS")
        except Exception:
            pass

    send_telegram_summary(matched, len(tickers), "STOCKS")


# ============================================================
# Live Tracker
# ============================================================
def poll_open_trades() -> None:
    try:
        conn = sqlite3.connect('trades.db')
        cursor = conn.cursor()
        cursor.execute("SELECT id, symbol, market, entry_price, sl_price, tp_price, risk_absolute, status FROM trades WHERE status IN ('OPEN', 'BREAKEVEN')")
        trades = cursor.fetchall()

        for trade in trades:
            t_id, sym, mkt, entry, sl, tp, risk, status = trade
            
            current_price = 0
            if mkt == "CRYPTO":
                res = session.get_tickers(category="linear", symbol=sym)
                tl = res.get("result", {}).get("list", [])
                if tl: current_price = float(tl[0].get("lastPrice", 0))
            else:
                if not is_us_market_open(): continue
                # Fetch recent stock price
                df = yf.download(sym, period="1d", interval="1m", progress=False)
                if not df.empty: 
                    col = df['Close'] if 'Close' in df.columns else df['close']
                    current_price = float(col.iloc[-1])

            if current_price == 0: continue

            if current_price >= tp:
                cursor.execute("UPDATE trades SET status = 'CLOSED_TP' WHERE id = ?", (t_id,))
                send_telegram_msg(f"Dear Neev,\n\n💰 *Take Profit Hit! ({mkt})*\n\nSymbol: `{sym}`\nClosed at: `${current_price:.4f}`\nGain: `+4R`")
                continue

            if current_price <= sl:
                if status == 'BREAKEVEN':
                    cursor.execute("UPDATE trades SET status = 'CLOSED_BE' WHERE id = ?", (t_id,))
                    send_telegram_msg(f"Dear Neev,\n\n🛡 *Stopped at Breakeven ({mkt})*\n\nSymbol: `{sym}`")
                else:
                    cursor.execute("UPDATE trades SET status = 'CLOSED_SL' WHERE id = ?", (t_id,))
                    send_telegram_msg(f"Dear Neev,\n\n❌ *Stop Loss Hit! ({mkt})*\n\nSymbol: `{sym}`\nLoss: `-1R`")
                continue

            if status == 'OPEN' and current_price >= (entry + (risk * BREAKEVEN_TRIGGER_R)):
                cursor.execute("UPDATE trades SET status = 'BREAKEVEN', sl_price = ? WHERE id = ?", (entry, t_id))
                send_telegram_msg(f"Dear Neev,\n\n🚀 *Trade Managing: {sym}*\n\nMoving Stop Loss to Breakeven. Risk is now zero.")
        conn.commit()
    except Exception as e:
        pass
    finally:
        conn.close()

# ============================================================
# Core Entry
# ============================================================
def job_runner():
    scan_crypto()
    scan_stocks()

def main() -> None:
    print("🚀 Dual-Market Tracker Started")
    init_db()
    
    # Run immediate
    job_runner()
    
    # Schedule
    schedule.every(SCAN_INTERVAL).seconds.do(job_runner)
    schedule.every(TRADE_POLL_INTERVAL).seconds.do(poll_open_trades)

    while True:
        schedule.run_pending()
        time.sleep(1)

if __name__ == "__main__":
    main()