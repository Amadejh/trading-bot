"""Risk management shared by all strategies:

- ATR-based position sizing so a 1-ATR adverse move always equals exactly
  RISK_PER_TRADE_PCT of account equity, regardless of how volatile the
  instrument is.
- A hard stop loss (the 1-ATR sizing distance) that caps every trade's loss
  at RISK_PER_TRADE_PCT of equity, with no exceptions. This is separate
  from - and checked before - any strategy-specific trailing stop, which
  may be wider and is only used to manage winning trades.
- A correlation filter blocking new BTC/USD longs when SPY and QQQ are both
  already long, to avoid stacking risk-on exposure.
- A portfolio-wide drawdown circuit breaker.
"""
from dataclasses import dataclass
from typing import Dict, Optional

import config


@dataclass
class SizingResult:
    quantity: float
    dollar_risk: float
    stop_loss_price: float


class RiskManager:
    def __init__(self, risk_per_trade_pct: float = config.RISK_PER_TRADE_PCT,
                 max_drawdown_pct: float = config.MAX_DRAWDOWN_PCT):
        self.risk_per_trade_pct = risk_per_trade_pct
        self.max_drawdown_pct = max_drawdown_pct
        self.peak_equity: Optional[float] = None
        self.trading_halted = False

    def position_size(self, equity: float, atr_value: float, entry_price: float, side: str,
                       current_gross_exposure: float = 0.0) -> SizingResult:
        """Size the position so a 1-ATR move against it equals risk_per_trade_pct of equity,
        then cap notional so TOTAL exposure (this position + whatever else is already open)
        never exceeds config.MAX_GROSS_LEVERAGE x equity. A low-ATR instrument can otherwise
        need a huge share count to hit the 1%-risk target -- capping quantity here (not
        refusing the trade) means the position just gets smaller, taking on less than the
        full 1% risk rather than blowing through the leverage cap. current_gross_exposure is
        the dollar notional of all OTHER currently open positions; passing 0.0 (the default)
        applies only the per-position cap."""
        if atr_value <= 0 or equity <= 0:
            return SizingResult(0.0, 0.0, entry_price)

        dollar_risk = equity * self.risk_per_trade_pct
        quantity = dollar_risk / atr_value

        remaining_capacity = max(equity * config.MAX_GROSS_LEVERAGE - current_gross_exposure, 0.0)
        max_quantity = remaining_capacity / entry_price if entry_price > 0 else 0.0
        quantity = min(quantity, max_quantity)

        if side == "LONG":
            stop_loss_price = entry_price - atr_value
        else:
            stop_loss_price = entry_price + atr_value

        return SizingResult(quantity=quantity, dollar_risk=dollar_risk, stop_loss_price=stop_loss_price)

    @staticmethod
    def hard_stop_breached(side: str, hard_stop_price: float, bar_low: float, bar_high: float) -> bool:
        """Check whether a bar's range breached the fixed 1-ATR hard stop."""
        if side == "LONG":
            return bar_low <= hard_stop_price
        return bar_high >= hard_stop_price

    def check_correlation_filter(self, symbol: str, side: str, open_positions: Dict[str, str]) -> bool:
        """Return True if this trade is allowed. Blocks new BTC/USD longs when
        SPY and QQQ are both already long (avoids stacking risk-on exposure)."""
        if symbol == "BTC/USD" and side == "LONG":
            spy_long = open_positions.get("SPY") == "LONG"
            qqq_long = open_positions.get("QQQ") == "LONG"
            if spy_long and qqq_long:
                return False
        return True

    def update_drawdown(self, current_equity: float) -> bool:
        """Update peak equity and return True if the circuit breaker should be (or already is) tripped."""
        if self.peak_equity is None or current_equity > self.peak_equity:
            self.peak_equity = current_equity

        if self.peak_equity and self.peak_equity > 0:
            drawdown = (self.peak_equity - current_equity) / self.peak_equity
            if drawdown >= self.max_drawdown_pct:
                self.trading_halted = True

        return self.trading_halted

    def reset_halt(self):
        """Manual override to resume trading after a human has reviewed the account."""
        self.trading_halted = False
