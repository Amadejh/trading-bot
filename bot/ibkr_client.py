"""Thin wrapper around ib_async: connects to a local IB Gateway/TWS instance
and fetches historical bars / latest price / account equity / submits
orders, mirroring bot/alpaca_client.py's function shapes so the rest of the
codebase can treat both brokers similarly where possible.

Unlike Alpaca's pure cloud REST API, IBKR requires IB Gateway or TWS
running locally (or on a reachable host) with API access enabled -- this
module just talks to that local socket. See README "Adding IBKR" for setup.

ib_async is only imported here, not at bot/main.py's top level, so the rest
of the bot keeps working (Alpaca-only) even before ib_async is installed or
IBKR is configured.
"""
import logging
from typing import Optional

import pandas as pd
from ib_async import IB, Contract, Forex, MarketOrder, util

import config

logger = logging.getLogger("trading_bot")

# ib_async bar sizes; keys match the timeframe labels used elsewhere in the bot.
_BAR_SIZE_MAP = {
    "15Min": "15 mins",
    "1Hour": "1 hour",
    "4Hour": "4 hours",
    "1Min": "1 min",
}

BAR_COLUMNS = ["open", "high", "low", "close", "volume"]


def get_client() -> IB:
    """Connect to IB Gateway/TWS. Raises if it isn't running/reachable --
    callers should catch this and degrade to running without IBKR rather
    than crash the whole bot (see bot/main.py)."""
    ib = IB()
    ib.connect(config.IBKR_HOST, config.IBKR_PORT, clientId=config.IBKR_CLIENT_ID, timeout=10)
    return ib


def is_forex(symbol: str) -> bool:
    """6-letter pairs like EURUSD -- the one instrument type whose IBKR
    contract format is fully standardized and needs no per-symbol config."""
    return len(symbol) == 6 and symbol.isalpha() and symbol.isupper()


def resolve_contract(symbol: str) -> Contract:
    """Build an IB contract for a symbol. Forex works generically for any
    6-letter pair. Futures need an explicit contract spec (exchange, expiry
    month) that a bare symbol string can't carry -- deliberately not
    guessed here; wire up a real Future(...) contract once specific
    contracts are chosen (see README)."""
    if is_forex(symbol):
        return Forex(symbol)
    raise NotImplementedError(
        f"No contract mapping for {symbol!r}. Forex pairs (e.g. 'EURUSD') resolve "
        "automatically; futures need an explicit ib_async Future(symbol, lastTradeDateOrContractMonth, "
        "exchange) added here once specific contracts are chosen -- see README 'Adding IBKR'."
    )


def resolve_timeframe(label: str) -> str:
    if label not in _BAR_SIZE_MAP:
        raise ValueError(f"Unsupported timeframe label: {label!r}")
    return _BAR_SIZE_MAP[label]


def get_bars(ib: IB, symbol: str, timeframe: str, duration: str = "30 D") -> pd.DataFrame:
    """Fetch OHLCV bars as a DataFrame with the same lowercase
    open/high/low/close/volume columns as bot.alpaca_client.get_bars."""
    contract = resolve_contract(symbol)
    bar_size = resolve_timeframe(timeframe)
    bars = ib.reqHistoricalData(
        contract, endDateTime="", durationStr=duration, barSizeSetting=bar_size,
        whatToShow="MIDPOINT" if is_forex(symbol) else "TRADES", useRTH=False, formatDate=1,
    )
    if not bars:
        return pd.DataFrame(columns=BAR_COLUMNS)
    df = util.df(bars)
    df = df.set_index("date")
    return df[BAR_COLUMNS]


def get_latest_price(ib: IB, symbol: str) -> float:
    """Snapshot the most recent price for a symbol."""
    contract = resolve_contract(symbol)
    ticker = ib.reqTickers(contract)[0]
    price = ticker.last or ticker.close
    if price is None or price != price:  # NaN check without importing math
        raise ValueError(f"No price available for {symbol}")
    return float(price)


def get_equity(ib: IB) -> float:
    """Total account equity (NetLiquidation), summable with other brokers'
    equity for cross-broker risk aggregation -- see bot/main.py."""
    for row in ib.accountSummary():
        if row.tag == "NetLiquidation":
            return float(row.value)
    return 0.0


def get_positions(ib: IB):
    """Raw ib_async Position objects (account, contract, position, avgCost).
    Parity with alpaca_client's account/position access; not consumed
    elsewhere yet since bot/main.py's Portfolio is the single source of
    truth for open positions rather than re-querying the broker."""
    return ib.positions()


def submit_order(ib: IB, symbol: str, side: str, quantity: float, fallback_price: float,
                  timeout_s: float = 3.0) -> float:
    """Place a market order and return its fill price, mirroring
    bot/main.py's _wait_for_fill contract for Alpaca. side is 'BUY' or
    'SELL'. Falls back to fallback_price if unfilled within timeout_s
    (mirrors the Alpaca path's fail-safe behavior)."""
    contract = resolve_contract(symbol)
    order = MarketOrder(side, quantity)
    trade = ib.placeOrder(contract, order)

    waited = 0.0
    step = 0.5
    while waited < timeout_s:
        ib.sleep(step)
        waited += step
        if trade.orderStatus.status == "Filled" and trade.orderStatus.avgFillPrice:
            return float(trade.orderStatus.avgFillPrice)

    logger.warning(
        "IBKR order for %s not confirmed filled within %.1fs, using decision price %.4f",
        symbol, timeout_s, fallback_price,
    )
    return fallback_price
