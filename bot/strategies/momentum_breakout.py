"""Strategy 2 - Momentum Breakout, traded on BTC/USD using 1-hour candles.

Breakouts above the 20-period high (or below the 20-period low) confirmed by
volume at least 1.5x the 20-period average volume trigger entries. Open
positions are protected by a 2x-ATR trailing stop.
"""
from dataclasses import dataclass
from typing import Optional

import pandas as pd

from bot.indicators import atr as calc_atr

LOOKBACK = 20
VOLUME_MULTIPLIER = 1.5
ATR_PERIOD = 14
TRAILING_STOP_ATR_MULT = 2.0
MIN_BARS = LOOKBACK + 2

TIMEFRAME = "1Hour"


@dataclass
class Signal:
    action: str  # "LONG", "SHORT", "EXIT", "HOLD"
    price: float
    atr: float
    reason: str
    stop_price: Optional[float] = None


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    # shift(1) so the breakout level is the prior 20 bars, excluding the bar
    # we are currently evaluating a breakout against.
    df["highest_high"] = df["high"].rolling(LOOKBACK).max().shift(1)
    df["lowest_low"] = df["low"].rolling(LOOKBACK).min().shift(1)
    df["avg_volume"] = df["volume"].rolling(LOOKBACK).mean().shift(1)
    df["atr"] = calc_atr(df, ATR_PERIOD)
    return df


def decide(last: pd.Series, current_position: Optional[str], trailing_stop: Optional[float]) -> Signal:
    price = float(last["close"])
    atr_val = float(last["atr"]) if pd.notna(last["atr"]) else 0.0

    if pd.isna(last["highest_high"]) or pd.isna(last["avg_volume"]):
        return Signal("HOLD", price, atr_val, "indicators not ready")

    volume_confirmed = bool(last["volume"] >= VOLUME_MULTIPLIER * last["avg_volume"])

    if current_position == "LONG":
        new_stop = price - TRAILING_STOP_ATR_MULT * atr_val
        stop = max(trailing_stop, new_stop) if trailing_stop is not None else new_stop
        if price <= stop:
            return Signal("EXIT", price, atr_val, "trailing stop hit", stop_price=stop)
        if price < last["lowest_low"] and volume_confirmed:
            return Signal("EXIT", price, atr_val, "breakdown below 20-period low", stop_price=stop)
        return Signal("HOLD", price, atr_val, "holding long", stop_price=stop)

    if current_position == "SHORT":
        new_stop = price + TRAILING_STOP_ATR_MULT * atr_val
        stop = min(trailing_stop, new_stop) if trailing_stop is not None else new_stop
        if price >= stop:
            return Signal("EXIT", price, atr_val, "trailing stop hit", stop_price=stop)
        if price > last["highest_high"] and volume_confirmed:
            return Signal("EXIT", price, atr_val, "breakout above 20-period high", stop_price=stop)
        return Signal("HOLD", price, atr_val, "holding short", stop_price=stop)

    if price > last["highest_high"] and volume_confirmed:
        stop = price - TRAILING_STOP_ATR_MULT * atr_val
        return Signal("LONG", price, atr_val, "breakout above 20-period high with volume confirmation", stop_price=stop)

    if price < last["lowest_low"] and volume_confirmed:
        stop = price + TRAILING_STOP_ATR_MULT * atr_val
        return Signal("SHORT", price, atr_val, "breakdown below 20-period low with volume confirmation", stop_price=stop)

    return Signal("HOLD", price, atr_val, "no breakout")


def generate_signal(df: pd.DataFrame, symbol: str, current_position: Optional[str],
                     trailing_stop: Optional[float] = None) -> Signal:
    df = compute_indicators(df)
    if len(df) < MIN_BARS:
        return Signal("HOLD", float(df["close"].iloc[-1]), 0.0, "insufficient data")
    return decide(df.iloc[-1], current_position, trailing_stop)
