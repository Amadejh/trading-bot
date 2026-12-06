"""Single source of truth mapping each traded symbol to its strategy module
and timeframe, shared by bot/main.py and bot/backtest.py."""
import config
from bot.strategies import mean_reversion, momentum_breakout, trend_following

# symbol -> (strategy_key, strategy_module, timeframe_label)
STRATEGY_MAP = {
    "SPY": ("mean_reversion", mean_reversion, mean_reversion.TIMEFRAME),
    "QQQ": ("mean_reversion", mean_reversion, mean_reversion.TIMEFRAME),
    "BTC/USD": ("momentum", momentum_breakout, momentum_breakout.TIMEFRAME),
    "GLD": ("trend", trend_following, trend_following.TIMEFRAME),
    "USO": ("trend", trend_following, trend_following.TIMEFRAME),
}

# IBKR forex/futures slots -- empty until config.IBKR_FOREX_SYMBOLS /
# IBKR_FUTURES_SYMBOLS are populated (see .env.example). Reuses the
# existing strategy modules rather than new forex/futures-specific ones:
# mean_reversion / momentum_breakout / trend_following are already generic
# OHLCV-based patterns, not equity/crypto-specific, and each already
# defaults sanely for a symbol it has no per-symbol config for. Not added
# to config.ALL_SYMBOLS -- the live loop's data-fetch path (bot/main.py
# evaluate_symbol -> get_bars) still assumes Alpaca and needs to be made
# broker-dispatching once real instruments are chosen.
for _sym in config.IBKR_FOREX_SYMBOLS:
    STRATEGY_MAP[_sym] = ("mean_reversion", mean_reversion, mean_reversion.TIMEFRAME)
for _sym in config.IBKR_FUTURES_SYMBOLS:
    STRATEGY_MAP[_sym] = ("trend", trend_following, trend_following.TIMEFRAME)

IBKR_SYMBOLS = set(config.IBKR_FOREX_SYMBOLS) | set(config.IBKR_FUTURES_SYMBOLS)


def broker_for(symbol: str) -> str:
    return "ibkr" if symbol in IBKR_SYMBOLS else "alpaca"
