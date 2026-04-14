#!/usr/bin/env python3
"""
screener.py — Crypto Screener
Scans Binance symbols on 4H and 15M timeframes for confluence
conditions (RSI, EMA squeeze, VWAP, price > EMA200) and sends
Discord and Telegram alerts when all conditions pass.
"""

import time
from datetime import datetime

import pandas as pd
import requests
import schedule
from binance.client import Client
from discord_webhook import DiscordWebhook, DiscordEmbed
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator

from config import (
    BINANCE_API_KEY,
    BINANCE_SECRET_KEY,
    DISCORD_WEBHOOK_URL,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    SCAN_INTERVAL,
    SQUEEZE_THRESHOLD,
    SYMBOLS,
)

# ============================================================
# Binance client — works without keys for public market data
# ============================================================
client = Client(BINANCE_API_KEY, BINANCE_SECRET_KEY)


# ============================================================
# Data Fetching
# ============================================================
def get_candles(symbol: str, interval: str, limit: int = 200) -> pd.DataFrame:
    """
    Fetch OHLCV candle data from Binance for a given symbol and interval.

    Args:
        symbol:   Trading pair, e.g. "BTCUSDT".
        interval: Kline interval, e.g. Client.KLINE_INTERVAL_4HOUR.
        limit:    Number of candles to fetch (max 1000).

    Returns:
        DataFrame with columns: open, high, low, close, volume (float64).
    """
    raw = client.get_klines(symbol=symbol, interval=interval, limit=limit)

    df = pd.DataFrame(raw, columns=[
        "open_time", "open", "high", "low", "close", "volume",
        "close_time", "quote_asset_volume", "number_of_trades",
        "taker_buy_base_volume", "taker_buy_quote_volume", "ignore",
    ])

    # Keep only the columns we need and convert to float
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = df[col].astype(float)

    return df[["open", "high", "low", "close", "volume"]].copy()


# ============================================================
# Indicator Calculations — 4H Timeframe
# ============================================================
def calculate_indicators_4h(df: pd.DataFrame) -> dict:
    """
    Calculate RSI(14), EMA9, EMA20 (via ta library) and VWAP (manual)
    on 4H candle data.  Returns the most recent values as a dict.
    """
    # RSI(14) — ta library
    rsi_indicator = RSIIndicator(close=df["close"], window=14)
    df["rsi"] = rsi_indicator.rsi()

    # EMA9 — ta library
    ema9_indicator = EMAIndicator(close=df["close"], window=9)
    df["ema9"] = ema9_indicator.ema_indicator()

    # EMA20 — ta library
    ema20_indicator = EMAIndicator(close=df["close"], window=20)
    df["ema20"] = ema20_indicator.ema_indicator()

    # VWAP — manual calculation
    # typical_price = (high + low + close) / 3
    typical_price = (df["high"] + df["low"] + df["close"]) / 3.0
    df["vwap"] = (typical_price * df["volume"]).cumsum() / df["volume"].cumsum()

    # Return the latest row values
    latest = df.iloc[-1]
    return {
        "rsi": latest["rsi"],
        "ema9": latest["ema9"],
        "ema20": latest["ema20"],
        "vwap": latest["vwap"],
        "close": latest["close"],
    }


# ============================================================
# Indicator Calculations — 15M Timeframe
# ============================================================
def calculate_ema200_15m(df: pd.DataFrame) -> float:
    """
    Calculate EMA200 on 15M candle data and return the latest value.
    """
    ema200_indicator = EMAIndicator(close=df["close"], window=200)
    df["ema200"] = ema200_indicator.ema_indicator()
    return float(df["ema200"].iloc[-1])


# ============================================================
# Condition Checks
# ============================================================
def check_squeeze(ema9: float, ema20: float, vwap: float, threshold: float) -> bool:
    """
    Check whether EMA9, EMA20 and VWAP are 'squeezing', i.e. all
    three are within `threshold` percent of each other.

    Squeeze logic:
        avg = mean(ema9, ema20, vwap)
        abs(ema9 - ema20)  / avg * 100 < threshold  AND
        abs(ema20 - vwap)  / avg * 100 < threshold
    """
    avg = (ema9 + ema20 + vwap) / 3.0
    if avg == 0:
        return False

    cond1 = abs(ema9 - ema20) / avg * 100 < threshold
    cond2 = abs(ema20 - vwap) / avg * 100 < threshold
    return cond1 and cond2


def check_conditions(symbol: str) -> dict | None:
    """
    Run the full screening pipeline for a single symbol:
      1. Fetch 4H candles → RSI, EMA9, EMA20, VWAP
      2. RSI >= 50
      3. Squeeze confirmed
      4. Fetch 15M candles → EMA200
      5. Price > EMA200

    Returns a result dict if ALL conditions pass, else None.
    """
    # --- 4H analysis ---
    df_4h = get_candles(symbol, Client.KLINE_INTERVAL_4HOUR, limit=200)
    indicators = calculate_indicators_4h(df_4h)

    rsi = indicators["rsi"]
    ema9 = indicators["ema9"]
    ema20 = indicators["ema20"]
    vwap = indicators["vwap"]

    # Condition 1: RSI(14) >= 50 on 4H
    if rsi < 50:
        return None

    # Condition 2: EMA/VWAP squeeze on 4H
    if not check_squeeze(ema9, ema20, vwap, SQUEEZE_THRESHOLD):
        return None

    # --- 15M analysis ---
    df_15m = get_candles(symbol, Client.KLINE_INTERVAL_15MINUTE, limit=250)
    ema200 = calculate_ema200_15m(df_15m)

    # Use the latest 15M close as current price for the price > EMA200 check
    price_15m = float(df_15m["close"].iloc[-1])

    # Condition 3: current price > EMA200 on 15M
    if price_15m <= ema200:
        return None

    # All conditions passed
    return {
        "symbol": symbol,
        "price": price_15m,
        "rsi": rsi,
        "ema9": ema9,
        "ema20": ema20,
        "vwap": vwap,
        "ema200": ema200,
    }


# ============================================================
# Discord Alert
# ============================================================
def send_alert(data: dict) -> None:
    """
    Send a formatted Discord webhook alert for a matching symbol.
    Silently skips if no webhook URL is configured.
    """
    if not DISCORD_WEBHOOK_URL:
        return

    content = (
        f"🚨 **{data['symbol']}** — All conditions matched\n"
        f"💰 Price: ${data['price']:.4f}\n"
        f"📊 RSI (4H): {data['rsi']:.1f}\n"
        f"📈 EMA9: {data['ema9']:.4f}\n"
        f"📈 EMA20: {data['ema20']:.4f}\n"
        f"📊 VWAP: {data['vwap']:.4f}\n"
        f"✅ EMA Squeeze: confirmed\n"
        f"✅ Price > EMA200 (15M): confirmed"
    )

    webhook = DiscordWebhook(url=DISCORD_WEBHOOK_URL, content=content)
    response = webhook.execute()
    if response and response.status_code in (200, 204):
        print(f"  ✅ Discord alert sent for {data['symbol']}")
    else:
        status = response.status_code if response else "N/A"
        print(f"  ❌ Discord alert failed for {data['symbol']} (status: {status})")


# ============================================================
# Telegram Alert
# ============================================================
def send_telegram_alert(data: dict) -> None:
    """
    Send a formatted Telegram message for a matching symbol.
    Silently skips if no Bot Token or Chat ID is configured.
    """
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return

    text = (
        f"🚨 *{data['symbol']}* — All conditions matched\n"
        f"💰 Price: `${data['price']:.4f}`\n"
        f"📊 RSI (4H): `{data['rsi']:.1f}`\n"
        f"📈 EMA9: `{data['ema9']:.4f}`\n"
        f"📈 EMA20: `{data['ema20']:.4f}`\n"
        f"📊 VWAP: `{data['vwap']:.4f}`\n"
        f"✅ EMA Squeeze: confirmed\n"
        f"✅ Price > EMA200 (15M): confirmed"
    )

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "Markdown"
    }

    try:
        response = requests.post(url, json=payload, timeout=10)
        if response.status_code == 200:
            print(f"  ✅ Telegram alert sent for {data['symbol']}")
        else:
            print(f"  ❌ Telegram alert failed for {data['symbol']} (status: {response.status_code})")
    except Exception as e:
        print(f"  ❌ Telegram alert error for {data['symbol']}: {e}")


# ============================================================
# Main Scanning Loop
# ============================================================
def send_telegram_summary(matched: int, symbols: list) -> None:
    """
    Send a Telegram summary after every scan cycle.
    If no conditions matched, sends a heartbeat "no signals" message.
    """
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return

    if matched > 0:
        # Individual alerts already sent — no extra summary needed
        return

    timestamp = datetime.now().strftime("%H:%M:%S")
    symbols_str = ", ".join(symbols)
    text = (
        f"✅ Scan complete — no signals found\n"
        f"🕐 Time: {timestamp}\n"
        f"📋 All symbols checked:\n{symbols_str}"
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
        print(f"  ❌ Telegram summary error: {e}")


def scan_all() -> None:
    """
    Iterate over every symbol in config.SYMBOLS, run the full
    condition check, and send alerts for matches.  Each symbol
    is wrapped in try/except so one failure does not crash the
    entire scan.
    After every scan, always sends a Telegram message (either
    the individual symbol alerts, or a summary if nothing matched).
    """
    matched = 0
    total = len(SYMBOLS)

    print(f"\n{'='*50}")
    print(f"  Scan started at {datetime.now().strftime('%H:%M:%S')}")
    print(f"{'='*50}")

    for symbol in SYMBOLS:
        try:
            result = check_conditions(symbol)
            if result:
                matched += 1
                print(f"  🟢 {symbol} — ALL CONDITIONS MET")
                send_alert(result)
                send_telegram_alert(result)
            else:
                print(f"  ⚪ {symbol} — conditions not met")
        except Exception as exc:
            print(f"  🔴 {symbol} — ERROR: {exc}")

    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"\n[{timestamp}] Scan complete — {matched}/{total} matched\n")

    # Always notify Telegram — send summary if nothing matched
    send_telegram_summary(matched, SYMBOLS)


# ============================================================
# Entry Point
# ============================================================
def main() -> None:
    """
    Run scan_all() once immediately on startup, then schedule it
    to run every SCAN_INTERVAL seconds.
    """
    print("🚀 Crypto Screener started")
    print(f"   Symbols : {', '.join(SYMBOLS)}")
    print(f"   Interval: every {SCAN_INTERVAL}s")
    print(f"   Squeeze : {SQUEEZE_THRESHOLD}% threshold")
    print(f"   Discord : {'configured' if DISCORD_WEBHOOK_URL else 'NOT configured'}")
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