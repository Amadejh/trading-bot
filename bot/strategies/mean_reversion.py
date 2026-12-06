"""Strategy 1 - Mean Reversion, traded on SPY and QQQ using 15-minute candles.

A 20-period SMA and standard deviation define a band around price. When
price stretches more than N standard deviations from the mean we bet on
reversion back to the mean; the position is closed once price returns to
the SMA.

SPY additionally uses a 100-period long-term SMA as a trend filter: only
buy dips at/above the long-term SMA, only short rallies at/below it. This
blocks the strategy's biggest observed failure mode -- shorting into a
sustained uptrend and getting stopped out repeatedly. It also widens SPY's
entry threshold from 1.5 to 2.5 standard deviations, since combined with
the trend filter this produced a real, out-of-sample improvement: tested
on a 70/30 train/holdout split of 6 months of real 15-min data, it roughly
halved the Sharpe-ratio shortfall on the untouched holdout period (-2.64 ->
-1.60) and cut max drawdown from a full 10% circuit-breaker trip to -7.1%.

QQQ intentionally keeps the original, unfiltered 1.8-threshold spec: the
same trend filter and threshold widening looked better on the train window
but *underperformed the plain baseline on held-out QQQ data* (Sharpe -0.94
baseline vs -1.34 to -1.81 for every filtered/widened variant tried) --
i.e. it didn't generalize and was dropped rather than deployed. See
README.md for the full before/after comparison.
"""
from dataclasses import dataclass
from typing import Optional

import pandas as pd

from bot.indicators import atr as calc_atr
from bot.indicators import rolling_std, sma

SMA_PERIOD = 20
STD_PERIOD = 20
ATR_PERIOD = 14
LONG_SMA_PERIOD = 100
MIN_BARS = max(SMA_PERIOD, STD_PERIOD, ATR_PERIOD, LONG_SMA_PERIOD) + 1

ENTRY_THRESHOLDS = {
    "SPY": 2.5,
    "QQQ": 1.8,
}
DEFAULT_THRESHOLD = 1.5

# Symbols that use the long-SMA trend filter (validated to generalize to
# held-out data for SPY; QQQ deliberately excluded, see module docstring).
TREND_FILTER_SYMBOLS = {"SPY"}

TIMEFRAME = "15Min"


@dataclass
class Signal:
    action: str  # "LONG", "SHORT", "EXIT", "HOLD"
    price: float
    atr: float
    reason: str


def compute_indicators(df: pd.DataFrame, symbol: str) -> pd.DataFrame:
    threshold = ENTRY_THRESHOLDS.get(symbol, DEFAULT_THRESHOLD)
    df = df.copy()
    df["sma"] = sma(df["close"], SMA_PERIOD)
    df["std"] = rolling_std(df["close"], STD_PERIOD)
    df["atr"] = calc_atr(df, ATR_PERIOD)
    df["upper_band"] = df["sma"] + threshold * df["std"]
    df["lower_band"] = df["sma"] - threshold * df["std"]

    if symbol in TREND_FILTER_SYMBOLS:
        df["long_sma"] = sma(df["close"], LONG_SMA_PERIOD)
        df["long_entry_allowed"] = df["close"] >= df["long_sma"]
        df["short_entry_allowed"] = df["close"] <= df["long_sma"]
    else:
        df["long_entry_allowed"] = True
        df["short_entry_allowed"] = True

    return df


def decide(last: pd.Series, current_position: Optional[str]) -> Signal:
    price = float(last["close"])
    atr_val = float(last["atr"]) if pd.notna(last["atr"]) else 0.0

    if pd.isna(last["sma"]) or pd.isna(last["std"]):
        return Signal("HOLD", price, atr_val, "indicators not ready")

    if current_position == "LONG":
        if price >= last["sma"]:
            return Signal("EXIT", price, atr_val, "price reverted to mean, closing long")
        return Signal("HOLD", price, atr_val, "holding long, waiting for reversion")

    if current_position == "SHORT":
        if price <= last["sma"]:
            return Signal("EXIT", price, atr_val, "price reverted to mean, closing short")
        return Signal("HOLD", price, atr_val, "holding short, waiting for reversion")

    if price < last["lower_band"]:
        if bool(last["long_entry_allowed"]):
            return Signal("LONG", price, atr_val, f"price {price:.2f} < lower band {last['lower_band']:.2f}")
        return Signal("HOLD", price, atr_val, "below lower band but blocked by trend filter (price below long-term SMA)")

    if price > last["upper_band"]:
        if bool(last["short_entry_allowed"]):
            return Signal("SHORT", price, atr_val, f"price {price:.2f} > upper band {last['upper_band']:.2f}")
        return Signal("HOLD", price, atr_val, "above upper band but blocked by trend filter (price above long-term SMA)")

    return Signal("HOLD", price, atr_val, "within bands")


def generate_signal(df: pd.DataFrame, symbol: str, current_position: Optional[str]) -> Signal:
    df = compute_indicators(df, symbol)
    if len(df) < MIN_BARS:
        return Signal("HOLD", float(df["close"].iloc[-1]), 0.0, "insufficient data")
    return decide(df.iloc[-1], current_position)
