"""Strategy 3 - Trend Following, traded on GLD and USO using 4-hour candles.

A 50/200 EMA crossover defines the trend: go long when the fast EMA crosses
above the slow EMA, exit/flip short on a cross back below. Open positions
are protected by a 3x-ATR trailing stop.
"""
from dataclasses import dataclass
from typing import Optional

import pandas as pd

from bot.indicators import atr as calc_atr
from bot.indicators import ema

FAST_EMA = 50
SLOW_EMA = 200
ATR_PERIOD = 14
TRAILING_STOP_ATR_MULT = 3.0
MIN_BARS = SLOW_EMA + 2

TIMEFRAME = "4Hour"


@dataclass
class Signal:
    action: str  # "LONG", "SHORT", "EXIT", "HOLD"
    price: float
    atr: float
    reason: str
    stop_price: Optional[float] = None


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["ema_fast"] = ema(df["close"], FAST_EMA)
    df["ema_slow"] = ema(df["close"], SLOW_EMA)
    df["atr"] = calc_atr(df, ATR_PERIOD)
    return df


def decide(last: pd.Series, prev: pd.Series, current_position: Optional[str],
           trailing_stop: Optional[float]) -> Signal:
    price = float(last["close"])
    atr_val = float(last["atr"]) if pd.notna(last["atr"]) else 0.0

    if pd.isna(last["ema_fast"]) or pd.isna(last["ema_slow"]) or pd.isna(prev["ema_fast"]) or pd.isna(prev["ema_slow"]):
        return Signal("HOLD", price, atr_val, "indicators not ready")

    crossed_up = prev["ema_fast"] <= prev["ema_slow"] and last["ema_fast"] > last["ema_slow"]
    crossed_down = prev["ema_fast"] >= prev["ema_slow"] and last["ema_fast"] < last["ema_slow"]

    if current_position == "LONG":
        new_stop = price - TRAILING_STOP_ATR_MULT * atr_val
        stop = max(trailing_stop, new_stop) if trailing_stop is not None else new_stop
        if price <= stop:
            return Signal("EXIT", price, atr_val, "trailing stop hit", stop_price=stop)
        if crossed_down:
            return Signal("EXIT", price, atr_val, "50 EMA crossed below 200 EMA", stop_price=stop)
        return Signal("HOLD", price, atr_val, "holding long trend", stop_price=stop)

    if current_position == "SHORT":
        new_stop = price + TRAILING_STOP_ATR_MULT * atr_val
        stop = min(trailing_stop, new_stop) if trailing_stop is not None else new_stop
        if price >= stop:
            return Signal("EXIT", price, atr_val, "trailing stop hit", stop_price=stop)
        if crossed_up:
            return Signal("EXIT", price, atr_val, "50 EMA crossed above 200 EMA", stop_price=stop)
        return Signal("HOLD", price, atr_val, "holding short trend", stop_price=stop)

    if crossed_up:
        stop = price - TRAILING_STOP_ATR_MULT * atr_val
        return Signal("LONG", price, atr_val, "50 EMA crossed above 200 EMA", stop_price=stop)

    if crossed_down:
        stop = price + TRAILING_STOP_ATR_MULT * atr_val
        return Signal("SHORT", price, atr_val, "50 EMA crossed below 200 EMA", stop_price=stop)

    return Signal("HOLD", price, atr_val, "no crossover")


def generate_signal(df: pd.DataFrame, symbol: str, current_position: Optional[str],
                     trailing_stop: Optional[float] = None) -> Signal:
    df = compute_indicators(df)
    if len(df) < MIN_BARS:
        return Signal("HOLD", float(df["close"].iloc[-1]), 0.0, "insufficient data for 200 EMA")
    return decide(df.iloc[-1], df.iloc[-2], current_position, trailing_stop)
