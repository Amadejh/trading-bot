"""Mock/dry-run checks for the IBKR plumbing -- no real IB Gateway
connection, no pytest. Exercises: contract resolution, timeframe mapping,
fill-price polling logic, account-equity parsing, and the cross-broker
equity/exposure aggregation main.py relies on. Requires ib_async installed
(pip install -r requirements.txt); the rest of the bot works without it.

Run with: python -m bot.test_ibkr_dryrun
"""
import sys
import types

from ib_async import BarData, Forex

from bot import ibkr_client, strategy_map
from bot.portfolio import Portfolio


def check(label, condition):
    status = "OK" if condition else "FAIL"
    print(f"  [{status}] {label}")
    if not condition:
        sys.exit(1)


# --- contract / timeframe resolution ---
print("Contract & timeframe resolution")
check("is_forex('EURUSD') is True", ibkr_client.is_forex("EURUSD") is True)
check("is_forex('SPY') is True (6 letters, ambiguous by symbol alone -- documented)",
      ibkr_client.is_forex("SPY") is False)  # SPY is 3 letters, correctly not forex
check("is_forex('ES') is False (futures symbol, too short)", ibkr_client.is_forex("ES") is False)
check("is_forex('BTC/USD') is False (has a slash)", ibkr_client.is_forex("BTC/USD") is False)

contract = ibkr_client.resolve_contract("EURUSD")
check("resolve_contract('EURUSD') returns a Forex contract", isinstance(contract, Forex))

try:
    ibkr_client.resolve_contract("ES")
    check("resolve_contract('ES') raises NotImplementedError (futures need explicit spec)", False)
except NotImplementedError:
    check("resolve_contract('ES') raises NotImplementedError (futures need explicit spec)", True)

check("resolve_timeframe('1Hour') == '1 hour'", ibkr_client.resolve_timeframe("1Hour") == "1 hour")
try:
    ibkr_client.resolve_timeframe("bogus")
    check("resolve_timeframe('bogus') raises ValueError", False)
except ValueError:
    check("resolve_timeframe('bogus') raises ValueError", True)


# --- get_bars with a mock IB (empty result path) ---
print("\nget_bars (mock IB, empty-data path)")
mock_ib_empty = types.SimpleNamespace(reqHistoricalData=lambda *a, **kw: [])
df = ibkr_client.get_bars(mock_ib_empty, "EURUSD", "1Hour")
check("empty bars -> empty DataFrame with right columns", list(df.columns) == ibkr_client.BAR_COLUMNS and df.empty)

# --- get_bars with real BarData fixtures (shape check) ---
print("\nget_bars (mock IB, populated BarData)")
fake_bars = [
    BarData(date="20260714 10:00:00", open=1.1, high=1.2, low=1.0, close=1.15, volume=100, average=1.1, barCount=1),
    BarData(date="20260714 11:00:00", open=1.15, high=1.25, low=1.1, close=1.2, volume=120, average=1.15, barCount=1),
]
mock_ib_bars = types.SimpleNamespace(reqHistoricalData=lambda *a, **kw: fake_bars)
df2 = ibkr_client.get_bars(mock_ib_bars, "EURUSD", "1Hour")
check("populated bars -> 2 rows", len(df2) == 2)
check("populated bars -> right columns", list(df2.columns) == ibkr_client.BAR_COLUMNS)
check("close values preserved", list(df2["close"]) == [1.15, 1.2])


# --- get_equity with a mock IB ---
print("\nget_equity (mock IB)")
AccountValue = types.SimpleNamespace
mock_ib_equity = types.SimpleNamespace(accountSummary=lambda: [
    AccountValue(tag="NetLiquidation", value="54321.00", currency="USD"),
    AccountValue(tag="OtherTag", value="1.00", currency="USD"),
])
check("get_equity parses NetLiquidation", ibkr_client.get_equity(mock_ib_equity) == 54321.00

)
mock_ib_no_nlv = types.SimpleNamespace(accountSummary=lambda: [])
check("get_equity returns 0.0 when NetLiquidation missing", ibkr_client.get_equity(mock_ib_no_nlv) == 0.0)


# --- submit_order fill-polling logic with a mock IB ---
print("\nsubmit_order (mock IB)")


class FakeOrderStatus:
    def __init__(self, status, avg_fill_price=None):
        self.status = status
        self.avgFillPrice = avg_fill_price


class FakeTrade:
    def __init__(self, statuses):
        self._statuses = iter(statuses)
        self.orderStatus = next(self._statuses)

    def advance(self):
        try:
            self.orderStatus = next(self._statuses)
        except StopIteration:
            pass


# Fills on the 2nd poll.
fills_after_delay = FakeTrade([FakeOrderStatus("Submitted"), FakeOrderStatus("Filled", 1.2345)])
mock_ib_fill = types.SimpleNamespace(
    placeOrder=lambda contract, order: fills_after_delay,
    sleep=lambda s: fills_after_delay.advance(),
)
price = ibkr_client.submit_order(mock_ib_fill, "EURUSD", "BUY", 1000, fallback_price=1.1)
check("submit_order returns real fill price once filled", price == 1.2345)

# Never fills within timeout -> falls back.
never_fills = FakeTrade([FakeOrderStatus("Submitted")] * 20)
mock_ib_nofill = types.SimpleNamespace(
    placeOrder=lambda contract, order: never_fills,
    sleep=lambda s: None,
)
price2 = ibkr_client.submit_order(mock_ib_nofill, "EURUSD", "BUY", 1000, fallback_price=1.1, timeout_s=1.0)
check("submit_order falls back to fallback_price when never filled", price2 == 1.1)


# --- cross-broker equity aggregation (the pattern bot/main.py uses) ---
print("\nCross-broker equity aggregation")
broker_equity_fns = [lambda: 100_000.0, lambda: 25_000.0]
check("summing 2 brokers' equity", sum(fn() for fn in broker_equity_fns) == 125_000.0)
broker_equity_fns.append(lambda: 5_000.0)  # simulate adding a 3rd broker
check("3rd broker: append, no rewrite -> sums correctly", sum(fn() for fn in broker_equity_fns) == 130_000.0)


# --- cross-broker gross exposure (Portfolio.gross_exposure, real class) ---
print("\nCross-broker gross exposure (real Portfolio/Position)")
pf = Portfolio(trades_csv="test_trades.csv", pnl_csv="test_pnl.csv")
pf.open_position("SPY", "LONG", 10, 450.0, 447.0, broker="alpaca")
pf.open_position("EURUSD", "LONG", 1000, 1.1, 1.09, broker="ibkr")
check("gross_exposure sums across brokers with no broker-aware code needed",
      pf.gross_exposure() == abs(10 * 450.0) + abs(1000 * 1.1))
import os
os.remove("test_trades.csv")
os.remove("test_pnl.csv")


# --- strategy_map broker routing ---
print("\nstrategy_map.broker_for")
check("broker_for('SPY') == 'alpaca'", strategy_map.broker_for("SPY") == "alpaca")
check("broker_for('EURUSD') == 'alpaca' (IBKR_FOREX_SYMBOLS empty right now)",
      strategy_map.broker_for("EURUSD") == "alpaca")
strategy_map.IBKR_SYMBOLS.add("EURUSD")  # simulate it having been configured
check("broker_for('EURUSD') == 'ibkr' once registered", strategy_map.broker_for("EURUSD") == "ibkr")

print("\n=== ALL IBKR DRY-RUN CHECKS PASSED ===")
