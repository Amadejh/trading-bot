"""Main entry point: runs the continuous (paper) trading loop across all 5
instruments and 3 strategies, applying ATR-based position sizing, a hard
1%-of-equity stop loss, the SPY/QQQ-vs-BTC correlation filter, and the
portfolio drawdown circuit breaker on every iteration.

Run with: python -m bot.main
"""
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

import pandas as pd

import config
from bot import notifications
from bot.alpaca_client import get_bars, get_client, get_latest_price, is_crypto
from bot.portfolio import Portfolio
from bot.risk_manager import RiskManager
from bot.strategy_map import STRATEGY_MAP, broker_for

# IBKR is optional: ib_async may not be installed, and even if it is, IBKR
# is off by default (config.IBKR_ENABLED) until credentials/IB Gateway are
# set up. Neither case should break the existing Alpaca-only bot.
try:
    from bot import ibkr_client
except ImportError:
    ibkr_client = None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("trading_bot")

# How far back to fetch live bars, per strategy. Alpaca's get_bars ignores
# `limit` as "most recent N bars" when no `start` is given -- with no
# start at all it silently returns only bars from roughly the current UTC
# day, so every strategy would sit at "insufficient data" forever. These
# lookbacks are sized well above each strategy's MIN_BARS given its real
# bars-per-day rate: equities only trade ~6.5h/day, so GLD/USO on 4-hour
# candles produce ~1.6 bars/trading day (not 6) -- clearing 202 bars needs
# ~9-10 months of calendar lookback, not the ~33 days a naive 24h/day
# estimate would suggest.
LOOKBACK_DAYS = {
    "mean_reversion": 30,
    "momentum": 10,
    "trend": 300,
}

# Passed as Alpaca's `limit`. When a date range contains more bars than
# `limit`, Alpaca truncates from the OLDEST end and keeps the earliest
# `limit` bars -- not the most recent ones. This must stay comfortably
# above the max bar count any LOOKBACK_DAYS window can produce, or the
# fix above would silently hand the strategy stale data instead of recent
# bars. Verified empirically against the live API: a 300-day GLD window
# with limit=50 returned bars from ~10-9.5 months ago, not the latest 50;
# and the true bar count in SPY/QQQ's 30-day window is ~1216 (equity bars
# apparently include extended hours by default, well above the naive
# regular-session estimate) -- a limit of 1000 silently dropped the most
# recent ~6 days. 2000 leaves comfortable headroom above the observed max.
FETCH_LIMIT = 2000


class TradingBot:
    def __init__(self):
        self.api = get_client()
        self.portfolio = Portfolio()
        self.risk_manager = RiskManager()
        self._last_run: dict = {}
        # Mirrors the backtest's cooldown: after a mean-reversion hard stop,
        # block new entries on that symbol until price closes back inside
        # the bands, so the bot doesn't repeatedly re-buy (or re-short)
        # into the same trend and get stopped out again and again.
        self._awaiting_band_reset: Dict[str, bool] = {}

        # Cross-broker equity aggregation: each connected broker contributes
        # one equity-getter to this list. get_equity() sums all of them, so
        # the drawdown circuit breaker and leverage cap (both fed from
        # get_equity()) automatically cover every connected broker with no
        # changes to risk_manager.py itself -- it only ever sees a single
        # already-aggregated float. A third broker is one more append here.
        self._broker_equity_fns = [lambda: float(self.api.get_account().equity)]

        self.ibkr = None
        if config.IBKR_ENABLED:
            if ibkr_client is None:
                logger.warning("IBKR_ENABLED=true but ib_async is not installed (pip install -r requirements.txt); running without IBKR")
            else:
                try:
                    self.ibkr = ibkr_client.get_client()
                    self._broker_equity_fns.append(lambda: ibkr_client.get_equity(self.ibkr))
                    logger.info("Connected to IBKR at %s:%s", config.IBKR_HOST, config.IBKR_PORT)
                except Exception as exc:
                    logger.warning("Could not connect to IBKR (%s:%s) -- is IB Gateway/TWS running? Running without IBKR: %s",
                                    config.IBKR_HOST, config.IBKR_PORT, exc)

    def get_equity(self) -> float:
        return sum(fn() for fn in self._broker_equity_fns)

    def market_open_for(self, symbol: str) -> bool:
        if is_crypto(symbol):
            return True  # crypto trades 24/7
        try:
            clock = self.api.get_clock()
            return bool(clock.is_open)
        except Exception as exc:
            logger.warning("Could not fetch market clock for %s, assuming closed: %s", symbol, exc)
            return False

    def due_for_check(self, symbol: str) -> bool:
        strategy_key = STRATEGY_MAP[symbol][0]
        interval = config.LOOP_INTERVAL_SECONDS[strategy_key]
        last = self._last_run.get(symbol)
        return last is None or (time.time() - last) >= interval

    @staticmethod
    def _bar_fetch_window(strategy_key: str):
        end = datetime.now(timezone.utc) - timedelta(minutes=20)
        start = end - timedelta(days=LOOKBACK_DAYS[strategy_key])
        return start.isoformat(), end.isoformat()

    def evaluate_symbol(self, symbol: str, equity: float):
        strategy_key, strategy_module, timeframe = STRATEGY_MAP[symbol]

        if not self.market_open_for(symbol):
            logger.info("%s market closed, skipping", symbol)
            return

        try:
            start, end = self._bar_fetch_window(strategy_key)
            df = get_bars(self.api, symbol, timeframe, start=start, end=end, limit=FETCH_LIMIT)
        except Exception as exc:
            logger.error("Failed to fetch bars for %s (API/connectivity issue): %s", symbol, exc)
            return

        if df.empty:
            logger.warning("No bar data returned for %s", symbol)
            return

        pos = self.portfolio.positions.get(symbol)
        last_bar = df.iloc[-1]

        # Hard stop loss takes priority over strategy logic, with no exceptions.
        if pos is not None:
            breached = RiskManager.hard_stop_breached(
                pos.side, pos.stop_loss_price, float(last_bar["low"]), float(last_bar["high"])
            )
            if breached:
                logger.critical(
                    "HARD STOP LOSS hit for %s at %.4f (1%% equity risk cap, no exceptions)",
                    symbol, pos.stop_loss_price,
                )
                if strategy_key == "mean_reversion":
                    self._awaiting_band_reset[symbol] = True
                self.close_position(symbol, pos.stop_loss_price, reason="Hard stop loss hit (1% equity risk cap, no exceptions)")
                return

        current_position = pos.side if pos else None
        trailing_stop = pos.trailing_stop if pos else None

        if current_position is None and strategy_key == "mean_reversion" and self._awaiting_band_reset.get(symbol):
            ind = strategy_module.compute_indicators(df, symbol)
            last_ind = ind.iloc[-1]
            price = float(last_ind["close"])
            lower, upper = last_ind.get("lower_band"), last_ind.get("upper_band")
            if pd.notna(lower) and pd.notna(upper) and lower <= price <= upper:
                self._awaiting_band_reset[symbol] = False
                logger.info("%s cooldown cleared, price back inside bands", symbol)
            else:
                logger.info("%s cooldown active after hard stop, awaiting price back inside bands (price=%.4f)", symbol, price)
                return

        try:
            if strategy_key == "mean_reversion":
                signal = strategy_module.generate_signal(df, symbol, current_position)
            else:
                signal = strategy_module.generate_signal(df, symbol, current_position, trailing_stop)
        except Exception as exc:
            logger.error("Strategy error for %s: %s", symbol, exc, exc_info=True)
            return

        logger.info("%s [%s]: %s (price=%.4f)", symbol, current_position or "FLAT", signal.reason, signal.price)

        if signal.action == "HOLD":
            stop_price = getattr(signal, "stop_price", None)
            if pos is not None and stop_price is not None:
                pos.trailing_stop = stop_price
            return

        if signal.action == "EXIT" and current_position is not None:
            self.close_position(symbol, signal.price, reason=signal.reason)
            return

        if signal.action in ("LONG", "SHORT") and current_position is None:
            self.open_position(symbol, signal, equity)
            return

    def _wait_for_fill(self, order, fallback_price: float, timeout_s: float = 3.0, poll_interval: float = 0.5) -> float:
        """Briefly poll a submitted order for its actual average fill price.
        The backtest sizes and books trades off the (simulated) fill price,
        not the pre-order decision price; live trading should match that
        instead of quietly assuming the real fill landed exactly at the
        signal price. Falls back to fallback_price if unfilled within the
        timeout (rare for paper market orders, but fails safe)."""
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            try:
                refreshed = self.api.get_order(order.id)
            except Exception as exc:
                logger.warning("Could not poll order %s for fill price: %s", order.id, exc)
                break
            fill_price = getattr(refreshed, "filled_avg_price", None)
            if fill_price:
                return float(fill_price)
            time.sleep(poll_interval)
        logger.warning("Order %s not confirmed filled within %.1fs, using decision price %.4f", order.id, timeout_s, fallback_price)
        return fallback_price

    def _submit_order(self, broker: str, symbol: str, side: str, qty: float, fallback_price: float) -> Optional[float]:
        """Route an order to the right broker and return its fill price
        (or None on failure). 'side' is Alpaca-style ('buy'/'sell'); IBKR
        wants 'BUY'/'SELL', translated here so callers don't need to care."""
        if broker == "ibkr":
            if self.ibkr is None:
                logger.error("Order for %s needs IBKR but it isn't connected", symbol)
                return None
            try:
                return ibkr_client.submit_order(self.ibkr, symbol, side.upper(), qty, fallback_price)
            except Exception as exc:
                logger.error("IBKR order submission failed for %s: %s", symbol, exc)
                return None

        try:
            order = self.api.submit_order(
                symbol=symbol, qty=qty, side=side, type="market",
                time_in_force="gtc" if is_crypto(symbol) else "day",
            )
        except Exception as exc:
            logger.error("Order submission failed for %s: %s", symbol, exc)
            return None
        return self._wait_for_fill(order, fallback_price=fallback_price)

    def open_position(self, symbol: str, signal, equity: float):
        strategy_key = STRATEGY_MAP[symbol][0]
        broker = broker_for(symbol)

        if self.risk_manager.trading_halted:
            logger.warning("Trading halted by circuit breaker, skipping new position in %s", symbol)
            return

        if not self.risk_manager.check_correlation_filter(symbol, signal.action, self.portfolio.open_position_sides()):
            logger.info("Correlation filter blocked new %s position in %s (SPY & QQQ already long)", signal.action, symbol)
            return

        if signal.atr <= 0:
            logger.warning("ATR is zero/unavailable for %s, skipping sizing", symbol)
            return

        sizing = self.risk_manager.position_size(
            equity, signal.atr, signal.price, signal.action, self.portfolio.gross_exposure(),
        )
        qty = round(sizing.quantity, 6) if is_crypto(symbol) else int(sizing.quantity)
        if qty <= 0:
            logger.warning("Computed position size for %s rounds to zero (leverage cap or ATR), skipping", symbol)
            return

        side = "buy" if signal.action == "LONG" else "sell"

        fill_price = self._submit_order(broker, symbol, side, qty, fallback_price=signal.price)
        if fill_price is None:
            return
        # Re-anchor the hard stop to the actual fill, keeping the same
        # 1-ATR distance the risk manager sized against, so a fill that
        # drifted from the decision price doesn't silently change how much
        # is at risk.
        atr_distance = abs(signal.price - sizing.stop_loss_price)
        hard_stop = fill_price - atr_distance if signal.action == "LONG" else fill_price + atr_distance

        trailing_stop = getattr(signal, "stop_price", None)
        self.portfolio.open_position(
            symbol, signal.action, qty, fill_price, hard_stop, trailing_stop=trailing_stop,
            entry_reason=signal.reason, strategy_key=strategy_key, dollar_risk=sizing.dollar_risk,
            broker=broker,
        )
        logger.info(
            "Opened %s %s qty=%s @ %.4f (decision price %.4f, hard stop %.4f, risking %.2f = %.1f%% of equity, broker=%s)",
            signal.action, symbol, qty, fill_price, signal.price, hard_stop,
            sizing.dollar_risk, self.risk_manager.risk_per_trade_pct * 100, broker,
        )
        notifications.notify_trade_opened(
            symbol, signal.action, strategy_key, fill_price, qty, signal.reason,
            hard_stop, trailing_stop, sizing.dollar_risk, equity,
        )

    def close_position(self, symbol: str, exit_price: float, reason: str = "unspecified"):
        pos = self.portfolio.positions.get(symbol)
        if pos is None:
            return

        side = "sell" if pos.side == "LONG" else "buy"
        qty = round(pos.quantity, 6) if is_crypto(symbol) else int(pos.quantity)

        fill_price = self._submit_order(pos.broker, symbol, side, qty, fallback_price=exit_price)
        if fill_price is None:
            return
        pnl = self.portfolio.close_position(symbol, fill_price)
        logger.info("Closed %s %s @ %.4f (target %.4f), P&L=%.2f", pos.side, symbol, fill_price, exit_price, pnl or 0.0)
        notifications.notify_trade_closed(
            symbol, pos.side, pos.strategy_key, pos.entry_price, fill_price, pos.quantity,
            pos.entry_reason, reason, pnl or 0.0, pos.entry_time,
        )

    def check_circuit_breaker(self, equity: float):
        halted = self.risk_manager.update_drawdown(equity)
        if halted:
            logger.critical(
                "PORTFOLIO DRAWDOWN CIRCUIT BREAKER TRIPPED (peak=%.2f, current=%.2f, drawdown>=%.0f%%). "
                "Closing all positions and halting trading until manual review.",
                self.risk_manager.peak_equity, equity, self.risk_manager.max_drawdown_pct * 100,
            )
            for symbol in list(self.portfolio.positions.keys()):
                pos = self.portfolio.positions[symbol]
                try:
                    if pos.broker == "ibkr":
                        price = ibkr_client.get_latest_price(self.ibkr, symbol)
                    else:
                        price = get_latest_price(self.api, symbol)
                except Exception as exc:
                    logger.warning("Could not fetch latest price for %s, using entry price: %s", symbol, exc)
                    price = pos.entry_price
                self.close_position(
                    symbol, price,
                    reason=f"Portfolio drawdown circuit breaker tripped (>={self.risk_manager.max_drawdown_pct * 100:.0f}% drawdown from peak) - closed and trading halted",
                )

    def run_once(self):
        try:
            equity = self.get_equity()
        except Exception as exc:
            logger.error("Could not fetch account equity (API/connectivity issue), skipping cycle: %s", exc)
            return

        self.check_circuit_breaker(equity)
        self.portfolio.update_equity_tracking(equity)

        if self.risk_manager.trading_halted:
            logger.warning("Trading is halted by the drawdown circuit breaker. Call risk_manager.reset_halt() after manual review.")
            return

        for symbol in config.ALL_SYMBOLS:
            if not self.due_for_check(symbol):
                continue
            self._last_run[symbol] = time.time()
            try:
                self.evaluate_symbol(symbol, equity)
            except Exception as exc:
                logger.error("Unhandled error evaluating %s: %s", symbol, exc, exc_info=True)

    def run_forever(self, poll_seconds: int = 30):
        logger.info("Starting trading bot against %s (paper trading)", config.ALPACA_BASE_URL)
        while True:
            try:
                self.run_once()
            except Exception as exc:
                logger.error("Unhandled error in main loop: %s", exc, exc_info=True)
            time.sleep(poll_seconds)


if __name__ == "__main__":
    bot = TradingBot()
    bot.run_forever()
