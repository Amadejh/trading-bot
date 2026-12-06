"""Thin wrapper around alpaca-trade-api: builds the REST client and fetches
OHLCV bars for either equities or crypto through a single interface, since
the underlying SDK exposes them via different methods and symbol formats."""
from typing import Optional

import alpaca_trade_api as tradeapi
import pandas as pd
from alpaca_trade_api.rest import TimeFrame, TimeFrameUnit

import config

_TIMEFRAME_MAP = {
    "15Min": TimeFrame(15, TimeFrameUnit.Minute),
    "1Hour": TimeFrame(1, TimeFrameUnit.Hour),
    "4Hour": TimeFrame(4, TimeFrameUnit.Hour),
    "1Min": TimeFrame(1, TimeFrameUnit.Minute),
}

BAR_COLUMNS = ["open", "high", "low", "close", "volume"]


def get_client() -> tradeapi.REST:
    return tradeapi.REST(
        config.ALPACA_API_KEY,
        config.ALPACA_SECRET_KEY,
        base_url=config.ALPACA_BASE_URL,
        api_version=config.API_VERSION,
    )


def is_crypto(symbol: str) -> bool:
    return "/" in symbol


def resolve_timeframe(label: str):
    if label not in _TIMEFRAME_MAP:
        raise ValueError(f"Unsupported timeframe label: {label!r}")
    return _TIMEFRAME_MAP[label]


def get_bars(api: tradeapi.REST, symbol: str, timeframe: str, start: Optional[str] = None,
             end: Optional[str] = None, limit: int = 1000) -> pd.DataFrame:
    """Fetch OHLCV bars for an equity or crypto symbol as a DataFrame with
    lowercase open/high/low/close/volume columns, indexed by timestamp."""
    tf = resolve_timeframe(timeframe)

    if is_crypto(symbol):
        bars = api.get_crypto_bars(symbol, tf, start=start, end=end, limit=limit)
    else:
        bars = api.get_bars(symbol, tf, start=start, end=end, limit=limit, adjustment="raw")

    df = bars.df
    if df is None or df.empty:
        return pd.DataFrame(columns=BAR_COLUMNS)

    if isinstance(df.index, pd.MultiIndex):
        if symbol in df.index.get_level_values(0):
            df = df.xs(symbol, level=0)
        else:
            df = df.droplevel(0)

    return df[BAR_COLUMNS]


def get_latest_price(api: tradeapi.REST, symbol: str) -> float:
    """Fetch the most recent traded price for an equity or crypto symbol.
    Used where only a current price is needed (e.g. circuit-breaker forced
    liquidation) -- cheaper and simpler than fetching a bar window."""
    if is_crypto(symbol):
        trades = api.get_latest_crypto_trades([symbol])
        return float(trades[symbol].p)
    trade = api.get_latest_trade(symbol)
    return float(trade.price)
