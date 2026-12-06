"""Central configuration for the trading bot. Loads secrets from .env and
defines the traded instruments, risk limits, and output file paths.

SAFETY: this bot is hardcoded to refuse to run against anything but
Alpaca's paper trading endpoint. Do not change ALPACA_BASE_URL to
https://api.alpaca.markets (the live endpoint) unless you fully understand
that doing so risks real money, and only after extensive paper trading.
"""
import os

from dotenv import load_dotenv

load_dotenv()

# --- Alpaca API ---
ALPACA_API_KEY = os.getenv("ALPACA_API_KEY", "")
ALPACA_SECRET_KEY = os.getenv("ALPACA_SECRET_KEY", "")
ALPACA_BASE_URL = os.getenv("ALPACA_BASE_URL", "https://paper-api.alpaca.markets")
ALPACA_DATA_URL = os.getenv("ALPACA_DATA_URL", "https://data.alpaca.markets")
API_VERSION = "v2"

if "paper-api" not in ALPACA_BASE_URL:
    raise RuntimeError(
        "ALPACA_BASE_URL must point at Alpaca's paper trading endpoint "
        "(https://paper-api.alpaca.markets). This bot refuses to run "
        "against a live/funded account."
    )

# --- Instruments (Alpaca) ---
MEAN_REVERSION_SYMBOLS = ["SPY", "QQQ"]
MOMENTUM_SYMBOLS = ["BTC/USD"]
TREND_SYMBOLS = ["GLD", "USO"]
ALL_SYMBOLS = MEAN_REVERSION_SYMBOLS + MOMENTUM_SYMBOLS + TREND_SYMBOLS

# --- Interactive Brokers (IBKR) -- optional second broker, forex/futures ---
# Requires IB Gateway or TWS running locally in Paper Trading mode -- see
# README "Adding IBKR". Off by default: even if ib_async is installed and
# these are set, nothing connects unless IBKR_ENABLED=true.
IBKR_ENABLED = os.getenv("IBKR_ENABLED", "false").strip().lower() == "true"
IBKR_HOST = os.getenv("IBKR_HOST", "127.0.0.1")
IBKR_PORT = int(os.getenv("IBKR_PORT", "4002"))  # 4002=IB Gateway paper, 7497=TWS paper, 4001=IB Gateway LIVE, 7496=TWS LIVE
IBKR_CLIENT_ID = int(os.getenv("IBKR_CLIENT_ID", "1"))
IBKR_ALLOW_LIVE = os.getenv("IBKR_ALLOW_LIVE", "false").strip().lower() == "true"

_IBKR_LIVE_PORTS = {4001, 7496}
if IBKR_ENABLED and IBKR_PORT in _IBKR_LIVE_PORTS and not IBKR_ALLOW_LIVE:
    raise RuntimeError(
        f"IBKR_PORT={IBKR_PORT} is a LIVE trading port (4001/7496 are IB Gateway/TWS "
        "live-account ports). This bot refuses to connect to a live IBKR account. Use a "
        "paper port (4002 IB Gateway, 7497 TWS) or set IBKR_ALLOW_LIVE=true if you fully "
        "understand the risk."
    )

# Forex pairs / futures contracts to trade via IBKR. Empty until chosen --
# not guessed here. Comma-separated in .env, e.g. IBKR_FOREX_SYMBOLS=EURUSD,GBPUSD
# Adding a symbol here registers it in bot/strategy_map.py against an
# existing strategy (mean_reversion for forex, trend_following for futures,
# by default) but does NOT add it to the live loop (config.ALL_SYMBOLS) --
# that still needs evaluate_symbol/get_bars in bot/main.py made
# broker-dispatching, deferred until real instruments are picked.
IBKR_FOREX_SYMBOLS = [s.strip() for s in os.getenv("IBKR_FOREX_SYMBOLS", "").split(",") if s.strip()]
IBKR_FUTURES_SYMBOLS = [s.strip() for s in os.getenv("IBKR_FUTURES_SYMBOLS", "").split(",") if s.strip()]

# --- Risk management ---
RISK_PER_TRADE_PCT = 0.01   # 1% of equity risked per trade (a 1-ATR adverse move)
MAX_DRAWDOWN_PCT = 0.10     # 10% portfolio drawdown circuit breaker
ATR_PERIOD = 14

# Max gross notional exposure across ALL open positions combined, as a
# multiple of equity. 1.0 = cash-only, no margin. The 1%-of-equity ATR stop
# only bounds loss if the stop actually fills at/near the trigger price --
# it does nothing for gap/halt/flash-crash risk, where loss scales with
# notional, not with the 1% figure. This bot checks stops once per bar
# close (not tick-by-tick), holds positions overnight/multi-day, has no
# margin-call handling, and its 5-instrument spread has real correlation
# (SPY/QQQ near-perfectly, BTC episodically with equities, and even GLD/USO
# can sell off alongside equities in a genuine liquidity crunch) -- none of
# which leverage improves and several of which it makes worse. Kept at 1.0
# rather than the 1.3-1.5x a more actively-risk-managed system might
# reasonably run.
MAX_GROSS_LEVERAGE = 1.0

# --- Live loop timing (seconds between signal checks per strategy) ---
LOOP_INTERVAL_SECONDS = {
    "mean_reversion": 15 * 60,   # 15-minute candles
    "momentum": 60 * 60,         # 1-hour candles
    "trend": 4 * 60 * 60,        # 4-hour candles
}

# --- Backtest ---
BACKTEST_MONTHS = 6
SLIPPAGE_PCT = 0.0005   # 0.05%
COMMISSION = 0.0        # $0 commission

# --- Output files ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TRADES_CSV = os.path.join(BASE_DIR, "trades.csv")
DAILY_PNL_CSV = os.path.join(BASE_DIR, "daily_pnl.csv")
BACKTEST_CHART = os.path.join(BASE_DIR, "backtest_results.png")

# --- Email notifications (live trading only, not used by the backtest) ---
EMAIL_NOTIFICATIONS_ENABLED = os.getenv("EMAIL_NOTIFICATIONS_ENABLED", "false").strip().lower() == "true"
SMTP_EMAIL = os.getenv("SMTP_EMAIL", "")
SMTP_APP_PASSWORD = os.getenv("SMTP_APP_PASSWORD", "")
