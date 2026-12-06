"""Tracks open positions and writes trades.csv / daily_pnl.csv."""
import csv
import os
from dataclasses import dataclass
from datetime import datetime, date
from typing import Dict, Optional

import config


@dataclass
class Position:
    symbol: str
    side: str  # "LONG" or "SHORT"
    quantity: float
    entry_price: float
    stop_loss_price: float  # fixed hard stop, 1 ATR from entry
    entry_time: datetime
    trailing_stop: Optional[float] = None  # strategy-specific adaptive stop
    entry_reason: str = ""    # the signal/trigger that opened this trade (for notifications)
    strategy_key: str = ""    # mean_reversion / momentum / trend (for notifications)
    dollar_risk: float = 0.0  # $ risked at entry (for notifications)
    broker: str = "alpaca"    # which broker this position is with -- routes close orders correctly


TRADE_FIELDS = [
    "timestamp", "instrument", "direction", "entry_price",
    "exit_price", "profit_loss", "position_size",
]

PNL_FIELDS = ["date", "starting_equity", "ending_equity", "daily_pnl", "daily_pnl_pct"]


class Portfolio:
    def __init__(self, trades_csv: str = config.TRADES_CSV, pnl_csv: str = config.DAILY_PNL_CSV):
        self.trades_csv = trades_csv
        self.pnl_csv = pnl_csv
        self.positions: Dict[str, Position] = {}
        self._ensure_csv(self.trades_csv, TRADE_FIELDS)
        self._ensure_csv(self.pnl_csv, PNL_FIELDS)
        self._current_day: Optional[date] = None
        self._day_start_equity: Optional[float] = None

    @staticmethod
    def _ensure_csv(path: str, fields):
        if not os.path.exists(path):
            with open(path, "w", newline="") as f:
                csv.DictWriter(f, fieldnames=fields).writeheader()

    def open_position(self, symbol: str, side: str, quantity: float, entry_price: float,
                       stop_loss_price: float, trailing_stop: Optional[float] = None,
                       entry_reason: str = "", strategy_key: str = "", dollar_risk: float = 0.0,
                       broker: str = "alpaca"):
        self.positions[symbol] = Position(
            symbol=symbol, side=side, quantity=quantity, entry_price=entry_price,
            stop_loss_price=stop_loss_price, entry_time=datetime.utcnow(), trailing_stop=trailing_stop,
            entry_reason=entry_reason, strategy_key=strategy_key, dollar_risk=dollar_risk, broker=broker,
        )

    def has_position(self, symbol: str) -> bool:
        return symbol in self.positions

    def gross_exposure(self) -> float:
        """Dollar notional (entry-price basis) of all currently open positions, summed."""
        return sum(abs(p.entry_price * p.quantity) for p in self.positions.values())

    def position_side(self, symbol: str) -> Optional[str]:
        pos = self.positions.get(symbol)
        return pos.side if pos else None

    def open_position_sides(self) -> Dict[str, str]:
        return {sym: pos.side for sym, pos in self.positions.items()}

    def close_position(self, symbol: str, exit_price: float) -> Optional[float]:
        pos = self.positions.pop(symbol, None)
        if pos is None:
            return None

        if pos.side == "LONG":
            pnl = (exit_price - pos.entry_price) * pos.quantity
        else:
            pnl = (pos.entry_price - exit_price) * pos.quantity

        self.log_trade(pos.symbol, pos.side, pos.entry_price, exit_price, pnl, pos.quantity)
        return pnl

    def log_trade(self, symbol: str, side: str, entry_price: float, exit_price: float,
                   pnl: float, quantity: float):
        with open(self.trades_csv, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=TRADE_FIELDS)
            writer.writerow({
                "timestamp": datetime.utcnow().isoformat(),
                "instrument": symbol,
                "direction": side,
                "entry_price": round(entry_price, 4),
                "exit_price": round(exit_price, 4),
                "profit_loss": round(pnl, 4),
                "position_size": round(quantity, 6),
            })

    def update_equity_tracking(self, current_equity: float):
        """Call once per main-loop iteration. Writes a daily_pnl.csv row each
        time the calendar day rolls over, summarizing the day that just ended."""
        today = datetime.utcnow().date()

        if self._current_day is None:
            self._current_day = today
            self._day_start_equity = current_equity
            return

        if today != self._current_day:
            self._write_daily_pnl(self._current_day, self._day_start_equity, current_equity)
            self._current_day = today
            self._day_start_equity = current_equity

    def _write_daily_pnl(self, day: date, starting_equity: float, ending_equity: float):
        daily_pnl = ending_equity - starting_equity
        daily_pnl_pct = (daily_pnl / starting_equity * 100) if starting_equity else 0.0
        with open(self.pnl_csv, "a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=PNL_FIELDS)
            writer.writerow({
                "date": day.isoformat(),
                "starting_equity": round(starting_equity, 2),
                "ending_equity": round(ending_equity, 2),
                "daily_pnl": round(daily_pnl, 2),
                "daily_pnl_pct": round(daily_pnl_pct, 4),
            })
