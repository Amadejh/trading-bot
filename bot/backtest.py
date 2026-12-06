"""Backtests all 3 strategies against ~6 months of historical Alpaca data.

Runs each instrument through its strategy in isolation to produce
per-instrument performance stats (total trades, win rate, avg win/loss,
profit factor, max drawdown, Sharpe ratio, total return), then runs a
single chronologically-ordered joint simulation across all 5 instruments
--with the SPY/QQQ-vs-BTC correlation filter active-- to produce combined
portfolio performance and an equity curve chart.

Fills are simulated with 0.05% slippage against the trader and $0
commission. Position sizing and the hard stop loss use the same ATR-based
risk model as the live bot (bot/risk_manager.py).

Usage:
    python -m bot.backtest
"""
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Tuple

import matplotlib
import numpy as np
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt

import config
from bot.alpaca_client import get_bars, get_client
from bot.risk_manager import RiskManager
from bot.strategy_map import STRATEGY_MAP

SLIPPAGE = config.SLIPPAGE_PCT
PER_INSTRUMENT_STARTING_EQUITY = 100_000.0
COMBINED_STARTING_EQUITY = 100_000.0

# Approximate bars/year used only to annualize the Sharpe ratio. Equities
# trade ~6.5h/day on market days; crypto trades continuously.
PERIODS_PER_YEAR = {
    "15Min": 252 * 26,
    "1Hour": 365 * 24,
    "4Hour": 252 * 2,
    "mixed": 252 * 6,
}


@dataclass
class Trade:
    symbol: str
    side: str
    entry_time: object
    entry_price: float
    exit_time: object
    exit_price: float
    quantity: float
    pnl: float


@dataclass
class InstrumentResult:
    symbol: str
    timeframe: str
    trades: List[Trade] = field(default_factory=list)
    equity_curve: List[float] = field(default_factory=list)
    timestamps: List[object] = field(default_factory=list)

    @property
    def total_trades(self) -> int:
        return len(self.trades)

    @property
    def win_rate(self) -> float:
        if not self.trades:
            return 0.0
        wins = sum(1 for t in self.trades if t.pnl > 0)
        return wins / len(self.trades) * 100

    @property
    def avg_win(self) -> float:
        wins = [t.pnl for t in self.trades if t.pnl > 0]
        return float(np.mean(wins)) if wins else 0.0

    @property
    def avg_loss(self) -> float:
        losses = [t.pnl for t in self.trades if t.pnl <= 0]
        return float(np.mean(losses)) if losses else 0.0

    @property
    def profit_factor(self) -> float:
        gross_profit = sum(t.pnl for t in self.trades if t.pnl > 0)
        gross_loss = abs(sum(t.pnl for t in self.trades if t.pnl <= 0))
        if gross_loss == 0:
            return float("inf") if gross_profit > 0 else 0.0
        return gross_profit / gross_loss

    @property
    def max_drawdown_pct(self) -> float:
        if not self.equity_curve:
            return 0.0
        equity = np.array(self.equity_curve)
        peak = np.maximum.accumulate(equity)
        drawdown = np.where(peak > 0, (equity - peak) / peak, 0.0)
        return float(drawdown.min() * 100)

    @property
    def total_return_pct(self) -> float:
        if len(self.equity_curve) < 2 or self.equity_curve[0] == 0:
            return 0.0
        return (self.equity_curve[-1] / self.equity_curve[0] - 1) * 100

    @property
    def sharpe_ratio(self) -> float:
        if len(self.equity_curve) < 3:
            return 0.0
        returns = pd.Series(self.equity_curve).pct_change().dropna()
        if returns.empty or returns.std() == 0:
            return 0.0
        periods = PERIODS_PER_YEAR.get(self.timeframe, 252)
        return float(returns.mean() / returns.std() * np.sqrt(periods))


def compute_indicators_for(strategy_key: str, strategy_module, symbol: str, df: pd.DataFrame) -> pd.DataFrame:
    if strategy_key == "mean_reversion":
        return strategy_module.compute_indicators(df, symbol)
    return strategy_module.compute_indicators(df)


def decide_for(strategy_key: str, strategy_module, row, prev_row, position_side, trailing_stop):
    if strategy_key == "mean_reversion":
        return strategy_module.decide(row, position_side)
    if strategy_key == "momentum":
        return strategy_module.decide(row, position_side, trailing_stop)
    return strategy_module.decide(row, prev_row, position_side, trailing_stop)


def _apply_slippage(price: float, side: str, closing: bool) -> float:
    """Worse fills for the trader on both entry and exit."""
    is_buy_fill = (side == "LONG" and not closing) or (side == "SHORT" and closing)
    return price * (1 + SLIPPAGE) if is_buy_fill else price * (1 - SLIPPAGE)


def fetch_all_bars(api, symbols: List[str], months: int = config.BACKTEST_MONTHS) -> Dict[str, pd.DataFrame]:
    end = datetime.now(timezone.utc) - timedelta(minutes=20)
    start = end - timedelta(days=months * 30)
    data = {}
    for symbol in symbols:
        _, _, timeframe = STRATEGY_MAP[symbol]
        print(f"Fetching {months} months of {timeframe} bars for {symbol}...")
        try:
            df = get_bars(api, symbol, timeframe, start=start.isoformat(), end=end.isoformat(), limit=10000)
        except Exception as exc:
            print(f"  Failed to fetch data for {symbol}: {exc}")
            df = pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        print(f"  {len(df)} bars retrieved")
        data[symbol] = df
    return data


def run_backtest(symbols: List[str], bars: Dict[str, pd.DataFrame], starting_equity: float,
                  apply_correlation_filter: bool) -> Dict[str, InstrumentResult]:
    """Event-driven backtest across one or more symbols, walked in strict
    chronological order so cross-symbol state (for the correlation filter)
    is correct when >1 symbol is passed in."""
    risk_manager = RiskManager()

    indicator_dfs: Dict[str, pd.DataFrame] = {}
    for symbol in symbols:
        strategy_key, strategy_module, _ = STRATEGY_MAP[symbol]
        df = bars.get(symbol)
        if df is None or df.empty:
            continue
        indicator_dfs[symbol] = compute_indicators_for(strategy_key, strategy_module, symbol, df)

    events: List[Tuple[object, str, int]] = []
    for symbol, df in indicator_dfs.items():
        for i in range(len(df)):
            events.append((df.index[i], symbol, i))
    events.sort(key=lambda e: e[0])

    active_symbols = list(indicator_dfs.keys()) or symbols
    slice_equity = {s: starting_equity / max(len(active_symbols), 1) for s in active_symbols}
    positions: Dict[str, dict] = {}
    results = {s: InstrumentResult(symbol=s, timeframe=STRATEGY_MAP[s][2]) for s in symbols}

    # Mean reversion re-enters the instant price is still outside the bands,
    # which after a hard-stop-out in a persistent trend means immediately
    # re-buying (or re-shorting) into the same move and getting stopped out
    # again -- repeatedly, dozens of times in a single trend day. Once a
    # mean-reversion symbol is stopped out, block new entries until price
    # has closed back inside the bands (i.e. the "extreme" has cleared).
    awaiting_band_reset: Dict[str, bool] = {}

    # bot/main.py enforces the portfolio drawdown circuit breaker on every
    # live loop iteration; the backtest must simulate the same thing, or a
    # losing strategy is free to keep trading all the way to zero in the
    # simulation when live trading would have halted it at a 10% drawdown.
    last_known_price: Dict[str, float] = {}

    def record(symbol, timestamp):
        """Record this symbol's equity-curve point, then check the portfolio
        drawdown circuit breaker. If it trips, force-close every open
        position immediately (mirrors bot/main.py's live behavior) and stop
        opening any new ones for the rest of the backtest."""
        total_equity = sum(slice_equity.values())
        results[symbol].equity_curve.append(total_equity)
        results[symbol].timestamps.append(timestamp)

        if not risk_manager.trading_halted and risk_manager.update_drawdown(total_equity):
            for sym2, pos2 in list(positions.items()):
                exit_price2 = _apply_slippage(last_known_price[sym2], pos2["side"], closing=True)
                pnl2 = ((exit_price2 - pos2["entry_price"]) if pos2["side"] == "LONG"
                        else (pos2["entry_price"] - exit_price2)) * pos2["quantity"]
                slice_equity[sym2] += pnl2
                results[sym2].trades.append(Trade(
                    symbol=sym2, side=pos2["side"], entry_time=pos2["entry_time"],
                    entry_price=pos2["entry_price"], exit_time=timestamp, exit_price=exit_price2,
                    quantity=pos2["quantity"], pnl=pnl2,
                ))
                del positions[sym2]

    for timestamp, symbol, i in events:
        if risk_manager.trading_halted:
            record(symbol, timestamp)
            continue

        strategy_key, strategy_module, _ = STRATEGY_MAP[symbol]
        df = indicator_dfs[symbol]
        min_bars = getattr(strategy_module, "MIN_BARS", 1)
        if i < min_bars:
            continue

        row = df.iloc[i]
        prev_row = df.iloc[i - 1] if i > 0 else row
        pos = positions.get(symbol)
        last_known_price[symbol] = float(row["close"])

        # Hard stop loss (fixed at entry, 1 ATR away) takes priority over
        # any strategy logic, checked against this bar's intrabar range.
        if pos is not None:
            hard_stop_hit = RiskManager.hard_stop_breached(
                pos["side"], pos["hard_stop"], float(row["low"]), float(row["high"])
            )
            if hard_stop_hit:
                exit_price = _apply_slippage(pos["hard_stop"], pos["side"], closing=True)
                pnl = ((exit_price - pos["entry_price"]) if pos["side"] == "LONG"
                       else (pos["entry_price"] - exit_price)) * pos["quantity"]
                slice_equity[symbol] += pnl
                results[symbol].trades.append(Trade(
                    symbol=symbol, side=pos["side"], entry_time=pos["entry_time"],
                    entry_price=pos["entry_price"], exit_time=timestamp, exit_price=exit_price,
                    quantity=pos["quantity"], pnl=pnl,
                ))
                del positions[symbol]
                if strategy_key == "mean_reversion":
                    awaiting_band_reset[symbol] = True
                record(symbol, timestamp)
                continue

        # After a mean-reversion hard stop, stay out until price closes back
        # inside the bands, instead of re-evaluating for a fresh entry on
        # every bar while still in the same extreme.
        if pos is None and strategy_key == "mean_reversion" and awaiting_band_reset.get(symbol):
            price = float(row["close"])
            lower, upper = row.get("lower_band"), row.get("upper_band")
            if pd.notna(lower) and pd.notna(upper) and lower <= price <= upper:
                awaiting_band_reset[symbol] = False
            else:
                record(symbol, timestamp)
                continue

        current_side = pos["side"] if pos else None
        trailing_stop = pos["trailing_stop"] if pos else None

        try:
            signal = decide_for(strategy_key, strategy_module, row, prev_row, current_side, trailing_stop)
        except Exception:
            record(symbol, timestamp)
            continue

        if signal.action == "HOLD":
            if pos is not None:
                stop_price = getattr(signal, "stop_price", None)
                if stop_price is not None:
                    pos["trailing_stop"] = stop_price

        elif signal.action == "EXIT" and pos is not None:
            exit_price = _apply_slippage(signal.price, pos["side"], closing=True)
            pnl = ((exit_price - pos["entry_price"]) if pos["side"] == "LONG"
                   else (pos["entry_price"] - exit_price)) * pos["quantity"]
            slice_equity[symbol] += pnl
            results[symbol].trades.append(Trade(
                symbol=symbol, side=pos["side"], entry_time=pos["entry_time"],
                entry_price=pos["entry_price"], exit_time=timestamp, exit_price=exit_price,
                quantity=pos["quantity"], pnl=pnl,
            ))
            del positions[symbol]

        elif signal.action in ("LONG", "SHORT") and pos is None:
            blocked = apply_correlation_filter and not risk_manager.check_correlation_filter(
                symbol, signal.action, {s: p["side"] for s, p in positions.items()}
            )
            if not blocked and signal.atr > 0:
                # Size and place the hard stop off the actual (post-slippage)
                # fill price, not the pre-slippage decision price -- sizing
                # from signal.price while separately slipping the entry
                # silently widens every stop distance by the entry slippage
                # on top of the exit slippage, inflating realized hard-stop
                # losses well past the intended 1% of equity.
                entry_price = _apply_slippage(signal.price, signal.action, closing=False)
                sizing = risk_manager.position_size(slice_equity[symbol], signal.atr, entry_price, signal.action)
                if sizing.quantity > 0:
                    trailing_stop_price = getattr(signal, "stop_price", None)
                    positions[symbol] = {
                        "side": signal.action, "quantity": sizing.quantity, "entry_price": entry_price,
                        "entry_time": timestamp, "hard_stop": sizing.stop_loss_price,
                        "trailing_stop": trailing_stop_price,
                    }

        record(symbol, timestamp)

    # Force-close anything still open at the end of the data window.
    for symbol, pos in list(positions.items()):
        df = indicator_dfs[symbol]
        last_price = float(df["close"].iloc[-1])
        exit_price = _apply_slippage(last_price, pos["side"], closing=True)
        pnl = ((exit_price - pos["entry_price"]) if pos["side"] == "LONG"
               else (pos["entry_price"] - exit_price)) * pos["quantity"]
        slice_equity[symbol] += pnl
        results[symbol].trades.append(Trade(
            symbol=symbol, side=pos["side"], entry_time=pos["entry_time"],
            entry_price=pos["entry_price"], exit_time=df.index[-1], exit_price=exit_price,
            quantity=pos["quantity"], pnl=pnl,
        ))
        record(symbol, df.index[-1])

    return results


def merge_combined_curve(combined_run: Dict[str, InstrumentResult]) -> InstrumentResult:
    """Every InstrumentResult from a multi-symbol run() already records total
    portfolio equity (summed across all symbols' slices) at each of that
    symbol's own event times, so merging all points by timestamp yields the
    full-resolution combined equity curve."""
    combined = InstrumentResult(symbol="PORTFOLIO", timeframe="mixed")
    for r in combined_run.values():
        combined.trades.extend(r.trades)
    combined.trades.sort(key=lambda t: t.exit_time)

    points = []
    for r in combined_run.values():
        points.extend(zip(r.timestamps, r.equity_curve))
    points.sort(key=lambda p: p[0])
    combined.timestamps = [p[0] for p in points]
    combined.equity_curve = [p[1] for p in points]
    return combined


def print_table(results: Dict[str, InstrumentResult]):
    header = (
        f"{'Symbol':<10}{'Trades':>8}{'WinRate%':>10}{'AvgWin':>12}{'AvgLoss':>12}"
        f"{'ProfitFactor':>14}{'MaxDD%':>9}{'Sharpe':>9}{'Return%':>10}"
    )
    print(header)
    print("-" * len(header))
    for symbol, r in results.items():
        pf = r.profit_factor
        pf_str = "inf" if pf == float("inf") else f"{pf:.2f}"
        print(
            f"{symbol:<10}{r.total_trades:>8}{r.win_rate:>10.1f}{r.avg_win:>12.2f}"
            f"{r.avg_loss:>12.2f}{pf_str:>14}{r.max_drawdown_pct:>9.2f}"
            f"{r.sharpe_ratio:>9.2f}{r.total_return_pct:>10.2f}"
        )
        if r.sharpe_ratio < 0:
            print(f"  /!\\ WARNING: {symbol} has a NEGATIVE Sharpe ratio ({r.sharpe_ratio:.2f})")


def plot_equity_curves(individual_results: Dict[str, InstrumentResult], combined: InstrumentResult, path: str):
    fig, axes = plt.subplots(2, 1, figsize=(12, 10))

    ax1 = axes[0]
    for symbol, r in individual_results.items():
        if not r.equity_curve:
            continue
        normalized = np.array(r.equity_curve) / r.equity_curve[0] * 100
        ax1.plot(r.timestamps, normalized, label=symbol)
    ax1.set_title("Per-Instrument Equity Curves (indexed to 100)")
    ax1.set_ylabel("Equity (indexed)")
    ax1.legend()
    ax1.grid(True, alpha=0.3)

    ax2 = axes[1]
    if combined.equity_curve:
        ax2.plot(combined.timestamps, combined.equity_curve, color="black", label="Combined Portfolio")
    ax2.set_title("Combined Portfolio Equity Curve (correlation filter active)")
    ax2.set_ylabel("Equity ($)")
    ax2.set_xlabel("Date")
    ax2.legend()
    ax2.grid(True, alpha=0.3)

    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"\nSaved equity curve chart to {path}")


def main():
    if not config.ALPACA_API_KEY or not config.ALPACA_SECRET_KEY:
        print(
            "ALPACA_API_KEY / ALPACA_SECRET_KEY are not set.\n"
            "Copy .env.example to .env and add your Alpaca PAPER trading keys "
            "before running the backtest (historical data still requires an "
            "Alpaca account, even a free paper one)."
        )
        sys.exit(1)

    api = get_client()
    symbols = config.ALL_SYMBOLS

    print(f"=== Fetching {config.BACKTEST_MONTHS} months of historical data ===")
    bars = fetch_all_bars(api, symbols)

    if all(df.empty for df in bars.values()):
        print("No historical data retrieved for any symbol. Aborting backtest.")
        sys.exit(1)

    print("\n=== Running per-instrument backtests (isolated, no correlation filter) ===")
    individual_results: Dict[str, InstrumentResult] = {}
    for symbol in symbols:
        if bars[symbol].empty:
            individual_results[symbol] = InstrumentResult(symbol=symbol, timeframe=STRATEGY_MAP[symbol][2])
            continue
        single = run_backtest([symbol], {symbol: bars[symbol]}, PER_INSTRUMENT_STARTING_EQUITY,
                               apply_correlation_filter=False)
        individual_results[symbol] = single[symbol]

    print("\n--- Per-Instrument Performance ---")
    print_table(individual_results)

    print("\n=== Running combined portfolio backtest (correlation filter ACTIVE) ===")
    combined_run = run_backtest(symbols, bars, COMBINED_STARTING_EQUITY, apply_correlation_filter=True)
    combined = merge_combined_curve(combined_run)

    print("\n--- Combined Portfolio Performance ---")
    print_table({"PORTFOLIO": combined})

    plot_equity_curves(individual_results, combined, config.BACKTEST_CHART)

    negative_sharpe = [s for s, r in individual_results.items() if r.sharpe_ratio < 0]
    if negative_sharpe:
        print(f"\n/!\\ Strategies with NEGATIVE Sharpe ratio: {', '.join(negative_sharpe)}")
    else:
        print("\nNo strategies flagged with a negative Sharpe ratio.")


if __name__ == "__main__":
    main()
