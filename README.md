# Trading Bot (Educational — Paper Trading Only)

A Python trading bot that connects to the [Alpaca Markets](https://alpaca.markets/)
API and trades 5 instruments (SPY, QQQ, BTC/USD, GLD, USO) across 3 rule-based
strategies, with ATR-based position sizing, a hard per-trade stop loss, a
correlation filter, and a portfolio drawdown circuit breaker.

## ⚠️ Important disclaimers — read before doing anything else

- **This is an educational project, not investment advice.** It is a set of
  worked examples of mean reversion, momentum, and trend-following strategies
  wired up to a real broker API and a risk manager.
- **This bot defaults to, and is hardcoded to require, Alpaca's PAPER trading
  endpoint** (`https://paper-api.alpaca.markets`). `config.py` raises an
  error on startup if `ALPACA_BASE_URL` isn't the paper endpoint. Paper
  trading uses simulated money — no real orders are ever placed by this
  code as shipped.
- **Trading involves real financial risk.** If you ever repoint this at a
  live/funded Alpaca account, you are trading with real money and can lose
  it — including losing more than you expect if there are bugs in this
  code, gaps in the strategy logic, or market conditions the backtest
  didn't cover.
- **Paper-trade this extensively (weeks/months, multiple market regimes)
  before ever considering live use**, and only after you've personally
  read and understood every line of the strategy and risk-management code.
  Nothing here should be trusted blindly.
- None of the 3 strategies included are known to be profitable. Run the
  backtest (see below) and look critically at the results — a negative
  Sharpe ratio is flagged automatically and means that strategy lost
  risk-adjusted money over the backtest period.

## What's in here

```
trading-bot/
├── config.py                       # central config, loads .env, enforces paper endpoint
├── requirements.txt
├── .env.example                    # copy to .env and fill in your paper API keys
├── bot/
│   ├── main.py                     # continuous live (paper) trading loop
│   ├── backtest.py                 # 6-month historical backtest + report + chart
│   ├── risk_manager.py             # ATR position sizing, hard stop, correlation filter, drawdown breaker
│   ├── portfolio.py                # open position tracking, trades.csv / daily_pnl.csv logging
│   ├── alpaca_client.py            # Alpaca REST client + bar-fetching helper (equities & crypto)
│   ├── strategy_map.py             # symbol -> strategy/timeframe mapping
│   ├── indicators.py               # SMA, EMA, rolling std, ATR
│   └── strategies/
│       ├── mean_reversion.py       # Strategy 1: SPY & QQQ, 15-min candles
│       ├── momentum_breakout.py    # Strategy 2: BTC/USD, 1-hour candles
│       └── trend_following.py      # Strategy 3: GLD & USO, 4-hour candles
├── trades.csv                      # generated at runtime: every entry/exit
└── daily_pnl.csv                   # generated at runtime: end-of-day equity snapshots
```

## Strategies

**1. Mean Reversion — SPY, QQQ (15-min candles).** 20-period SMA and
standard deviation. Go long when price is more than 2.5σ (SPY) / 1.8σ (QQQ)
below the mean; go short when more than 2.5σ / 1.8σ above. Exit when price
reverts to the SMA. SPY additionally requires price to be on the correct
side of a 100-period long-term SMA before entering (only buy dips at/above
it, only short rallies at/below it) — a trend filter that blocks the
strategy's biggest observed failure mode: shorting into a sustained
uptrend and getting stopped out repeatedly. QQQ intentionally does *not*
use this filter or the wider threshold — see "Mean reversion tuning" below
for why, and for the backtest evidence behind both decisions.

**2. Momentum Breakout — BTC/USD (1-hour candles).** Tracks the 20-period
high/low. Breaks above the 20-period high with volume ≥ 1.5x the 20-period
average volume go long; breaks below the low with the same volume
confirmation go short (or exit an existing long). Trailing stop at 2x ATR.

**3. Trend Following — GLD, USO (4-hour candles).** 50/200 EMA crossover.
Go long when the 50 EMA crosses above the 200 EMA, exit/flip short on a
cross back below. Trailing stop at 3x ATR.

## Risk management (`bot/risk_manager.py`)

- **ATR-based position sizing.** Each position is sized so that a 1-ATR
  adverse move equals exactly 1% of total account equity — a quiet
  instrument gets a larger position, a volatile one gets a smaller one, so
  dollar risk per trade stays constant across instruments.
- **Hard stop loss, no exceptions.** The same 1-ATR distance used for
  sizing is used as a fixed hard stop, checked against each bar's
  high/low *before* any strategy logic runs. This caps every trade's loss
  at 1% of equity regardless of what the strategy's own (wider) trailing
  stop is doing.
- **Correlation filter.** If SPY and QQQ are both already long, new BTC/USD
  long entries are blocked, to avoid stacking risk-on exposure across
  correlated assets.
- **Portfolio drawdown circuit breaker.** If total equity drops more than
  10% from its peak, all open positions are closed and trading halts until
  a human calls `risk_manager.reset_halt()` after manual review.
- **Gross exposure cap: 1.0x equity, no margin.** `config.MAX_GROSS_LEVERAGE`.
  The 1%-ATR stop bounds loss *if the stop fills near its trigger price* —
  it does nothing for gap/halt/flash-crash risk, where loss scales with
  notional, not with the 1% figure. A low-ATR, high-price instrument (e.g.
  SPY on a quiet day) can otherwise need a share count worth several times
  equity to hit the 1%-risk target — that's not a deliberate leverage
  decision, it's what the sizing formula does by default when nothing caps
  notional. `risk_manager.position_size()` takes the dollar notional of all
  *other* currently open positions and caps the new one so **total**
  exposure across every open position never exceeds 1x equity — a
  per-position cap alone isn't enough, since 5 positions each individually
  under some limit could still sum past it.

  Why 1.0x and not some room for leverage (e.g. 1.3-1.5x, which a more
  actively risk-managed system could reasonably run): this project holds
  positions overnight/multi-day, checks its hard stop once per bar close
  (not tick-by-tick, so it can't protect against a gap-through), has no
  margin-call handling anywhere, and its 5-instrument spread has real
  correlation (SPY/QQQ near-perfectly, BTC episodically with equities, and
  even GLD/USO can sell off alongside equities in a genuine liquidity
  crunch — the existing correlation filter only covers one specific case
  of this, not general portfolio heat). None of that is improved by taking
  on leverage and several are made worse by it, so the cap stays at the
  simplest, most verifiable line: cash-only.

## Mean reversion tuning: what was tried, what worked, what didn't

An earlier 6-month backtest showed SPY and QQQ mean reversion with strongly
negative Sharpe ratios, largely from repeatedly shorting into a sustained
6-month uptrend. This was investigated as a proper train/holdout research
exercise, not by fitting to the full 6-month window directly:

- Real 15-min SPY/QQQ bars were split chronologically into a **70% train
  period** (Jan-May) and an untouched **30% holdout period** (May-Jul).
- All candidate changes were evaluated on train only, then re-checked on
  the holdout period before adopting anything — a change that only helps
  on train and hurts (or doesn't help) on holdout is overfitting and was
  discarded rather than shipped.
- Three ideas were tested in stages: a trend filter (ADX and a long-SMA
  directional filter), a grid of entry thresholds (1.0σ-3.0σ), and a
  time-based forced exit (8/16/32/96 bars).

**Result, per symbol:**

| Symbol | Change adopted | Train Sharpe | Holdout Sharpe | Holdout max drawdown |
|---|---|---|---|---|
| SPY | Long-SMA(100) trend filter + threshold 1.5σ→2.5σ | -3.05 → -1.66 | **-2.64 → -1.60** | -11.4% → **-7.1%** (avoided a full circuit-breaker trip) |
| QQQ | *(none — reverted to baseline)* | -2.85 → -1.34 (best tuned) | **-0.94 (baseline) vs -1.34 to -1.81 (every tuned variant)** | ~-11% for all variants |

SPY's improvement held up on data the tuning never saw — a real,
generalizing result, not curve-fitting. QQQ's tuned variants looked better
on train but every one of them *underperformed the untouched baseline* on
holdout data, so none were adopted; QQQ keeps its original 1.8σ threshold
and no trend filter. A time-based forced exit was tested for SPY too (8,
16, 32, 96 bars) but made no measurable difference on holdout data (the
16-bar variant produced results identical to no time exit — it never even
triggered), so it was dropped rather than adding interface complexity
(threading bar-count state through both the live loop and the backtest)
for an unvalidated gain.

**Honest read:** this is a legitimate, holdout-validated improvement for
SPY, not a "beat this one backtest" tune — but it is *not* a fix that
makes mean reversion profitable. Re-running the full 6-month backtest
after the change, SPY's Sharpe improved from -2.41 to -1.61 and combined
portfolio Sharpe from -1.35 to -1.07, but every strategy still shows a
negative Sharpe ratio over this window (correctly flagged by
`bot/backtest.py`). Mean reversion without a trend filter fundamentally
struggles in a sustained trending market, and even with the filter it's
still swimming upstream on SPY over this particular 6 months — the filter
reduces how much damage counter-trend trades do, it doesn't manufacture
positive edge from a real, persistent uptrend. Treat this as risk
reduction, not proof of profitability, and keep validating on fresh data
before ever considering live use.

## Setup

1. **Install dependencies** (Python 3.10+ recommended):

   ```bash
   cd trading-bot
   pip install -r requirements.txt
   ```

2. **Create an Alpaca account and get PAPER trading API keys** at
   https://app.alpaca.markets/paper/dashboard/overview (this is free and
   uses simulated money — do not use live keys).

3. **Configure your `.env` file:**

   ```bash
   cp .env.example .env
   # then edit .env and paste in your paper ALPACA_API_KEY / ALPACA_SECRET_KEY
   ```

   `.env` is git-ignored — never commit real API keys. `ALPACA_BASE_URL`
   should stay as `https://paper-api.alpaca.markets`.

4. **Run the backtest first** to sanity-check the strategies before running
   anything live-ish:

   ```bash
   python -m bot.backtest
   ```

   This pulls ~6 months of historical bars for all 5 instruments (at each
   strategy's own timeframe), simulates each strategy in isolation with
   0.05% slippage and $0 commission, prints a per-instrument performance
   table (trades, win rate, avg win/loss, profit factor, max drawdown,
   Sharpe ratio, total return), then runs a combined portfolio simulation
   with the correlation filter active and saves `backtest_results.png`
   (per-instrument + combined equity curves). Any strategy with a negative
   Sharpe ratio is flagged in the output.

5. **Only after reviewing the backtest results**, run the live paper
   trading loop:

   ```bash
   python -m bot.main
   ```

   This connects to your Alpaca **paper** account, checks each instrument
   for signals on its own timeframe (15-min for SPY/QQQ, 1-hour for
   BTC/USD, 4-hour for GLD/USO), applies the risk manager, and places
   paper orders. It runs forever until you stop it (Ctrl+C). Every trade
   is appended to `trades.csv`; end-of-day equity snapshots are appended
   to `daily_pnl.csv`.

## Adding IBKR (Interactive Brokers) — optional, for forex/futures

The bot supports Alpaca (equities/crypto) and, optionally, a second broker
(IBKR) for forex/futures. This is plumbing only right now — the client,
config, and cross-broker risk aggregation exist, but no forex pairs or
futures contracts are wired up yet (see "What's built vs. what's left"
below). Setup, when you're ready to enable it:

1. **Get a funded/verified IBKR account.** Unlike Alpaca, this requires
   real identity verification and can take longer than instant — start
   this well ahead of when you actually want to test.
2. **Enable a Paper Trading account** in Client Portal: Settings → Account
   Settings → Paper Trading Account. This gives you a separate paper
   account (username prefixed `DU...`) funded with simulated money,
   mirroring your real account's permissions.
3. **Request Futures and Forex trading permissions** on the account (Client
   Portal → Settings → Trading Permissions), if not already enabled — paper
   accounts inherit permissions from the linked live account.
4. **Install IB Gateway** (recommended over full TWS for a headless bot —
   much lighter weight, no chart/UI overhead): download from
   interactivebrokers.com → Trading Platforms → IBKR Desktop / IB Gateway.
5. **Log into IB Gateway with "Paper Trading" mode checked**, using your
   `DU`-prefixed paper username and its password.
6. **Enable API access**: in IB Gateway, Configure → Settings → API →
   Settings → check "Enable ActiveX and Socket Clients". Note the socket
   port shown there (default 4002 for Gateway paper, 7497 for TWS paper).
7. **Set the `.env` vars** (see `.env.example`):
   ```
   IBKR_ENABLED=true
   IBKR_HOST=127.0.0.1
   IBKR_PORT=4002
   IBKR_CLIENT_ID=1
   ```
   `config.py` refuses to connect on a live-account port (4001/7496)
   unless you explicitly set `IBKR_ALLOW_LIVE=true` — same paper-only
   guard philosophy as the Alpaca `ALPACA_BASE_URL` check.

**Important — unlike Alpaca's pure cloud API, IBKR has no hosted API.** IB
Gateway (or TWS) must be running locally (or on a host the bot can reach)
for `bot/ibkr_client.py` to connect at all. Whatever machine runs
`python -m bot.main` also needs IB Gateway logged in and running on it —
if IB Gateway isn't up, the bot logs a warning and runs Alpaca-only rather
than crashing (see below).

### What's built vs. what's left

Built now, without needing live IBKR credentials:
- `bot/ibkr_client.py` — connect, historical bars, latest price, account
  equity, positions, market order submission with fill-price polling.
  Mirrors `bot/alpaca_client.py`'s function shapes.
- `config.py` IBKR settings + paper-port guard.
- Cross-broker equity aggregation (`TradingBot._broker_equity_fns`, a list
  summed in `get_equity()`) — the drawdown circuit breaker and the
  gross-leverage cap both read from `get_equity()`, so both already cover
  IBKR the moment it's connected, with no changes needed to
  `risk_manager.py` (it only ever sees a single pre-summed float — it was
  broker-agnostic by construction already).
- `Position.broker` field + broker-dispatched order routing
  (`TradingBot._submit_order`) so the circuit breaker's force-close-all can
  actually close an IBKR position, not just an Alpaca one.
- Forex/futures slots in `config.py` (`IBKR_FOREX_SYMBOLS`,
  `IBKR_FUTURES_SYMBOLS`, comma-separated in `.env`) that register into
  `bot/strategy_map.py` against the existing strategies — no new
  forex/futures-specific strategy code, since mean_reversion /
  momentum_breakout / trend_following are already generic OHLCV-based
  patterns, not equity/crypto-specific.
- `bot/notifications.py` — already broker-agnostic, verified, no changes
  needed.

Needs a real IB Gateway paper connection to build/verify further:
- The live loop's data-fetch path (`evaluate_symbol` → `get_bars`) still
  assumes Alpaca. Wiring a symbol from `IBKR_FOREX_SYMBOLS`/
  `IBKR_FUTURES_SYMBOLS` into the actual per-symbol evaluation loop (not
  just `config.ALL_SYMBOLS`) needs a broker-dispatch there too — deferred
  since it can't be meaningfully tested without a live connection.
- `ibkr_client.py`'s actual runtime behavior against ib_async's real
  event loop (connection handshake, historical data pacing/limits, order
  fill event timing) is unverified beyond a mock-based dry run — see
  `bot/test_ibkr_dryrun.py`.
- Futures contract resolution is a deliberate stub
  (`ibkr_client.resolve_contract`) — futures need an explicit
  exchange + expiry month, which a bare symbol string can't carry and
  which weren't guessed. Forex resolves automatically for any 6-letter
  pair (e.g. `EURUSD`), since that format is fully standardized.
- **Open question, not guessed:** which specific forex pairs and futures
  contracts to actually trade. Needs a decision before `IBKR_FOREX_SYMBOLS`
  / `IBKR_FUTURES_SYMBOLS` get populated for real.

## Error handling & market hours

- API calls (bar fetches, order submission, account/clock lookups) are
  wrapped in try/except; failures are logged and that cycle is skipped
  rather than crashing the bot.
- Equity symbols (SPY, QQQ, GLD, USO) check Alpaca's market clock and are
  skipped while the market is closed. BTC/USD is treated as trading 24/7.
- The main loop itself is wrapped so an unexpected exception in one cycle
  doesn't kill the process — it logs the error and continues on the next
  iteration.
- Live bar fetches request an explicit historical window per strategy
  (`bot/main.py`'s `LOOKBACK_DAYS`), not just a bar count. Alpaca's
  `get_bars` ignores `limit` as "most recent N bars" when no `start` date
  is given -- it silently returns only bars from roughly the current UTC
  day, which is nowhere near enough for a 200-period EMA (trend_following)
  or even a 20-period SMA (mean_reversion) freshly on startup. GLD/USO
  specifically need a ~9-10 month lookback: equities only trade ~6.5h/day,
  so 4-hour candles produce ~1.6 bars/trading day, not the ~6/day a naive
  24h estimate would suggest.
- After submitting an order, the bot briefly polls for the actual fill
  price (up to 3 seconds) and uses that — not the pre-order decision
  price — for position sizing's hard-stop anchor and trade bookkeeping,
  matching how the backtest sizes off its simulated fill price rather than
  the pre-trade signal price.
- `daily_pnl.csv` only gets a row once a calendar day (UTC) rolls over —
  it summarizes the day that just *ended*, not a running total for today.
  If you start the bot and check the CSV the same day, it will still be
  empty (or missing today's row) until the next UTC midnight passes; this
  is expected, not a sign that logging is broken. `trades.csv`, by
  contrast, gets a row immediately on every entry/exit.

## Notes / limitations

- This is a compact, educational implementation, not a production trading
  system. It does not model borrow costs for shorting, partial fills,
  order rejections/retries beyond a single attempt, multi-leg orders, or
  tax implications.
- The backtest's combined-portfolio equity curve tracks realized P&L per
  instrument (not intra-trade mark-to-market), and its Sharpe ratio
  annualization uses approximate bars-per-year constants per timeframe —
  treat absolute Sharpe values as indicative, not precise.
- Position sizing and order quantities for equities are truncated to whole
  shares; crypto quantities support fractional sizing.
- The backtest enforces the same two safeguards the live loop does, since
  omitting either one lets a losing strategy's *simulated* results look far
  worse than what would actually happen live:
  - **Portfolio drawdown circuit breaker.** If an instrument's (or the
    combined portfolio's) simulated equity draws down >10% from its peak,
    the backtest force-closes its position(s) and stops opening new ones
    for the rest of the run — the equity curve will visibly flatline at
    that point. This is expected, not a bug: it's the same halt the live
    bot performs at a 10% drawdown.
  - **Mean-reversion re-entry cooldown.** After a hard-stop-out, mean
    reversion (SPY/QQQ) will not open a new position in that instrument
    until price has closed back inside the bands. Without this, the
    strategy re-buys (or re-shorts) into the same extreme on every
    subsequent bar during a sustained trend and racks up many consecutive
    near-full stop-losses in a row — a real failure mode observed in this
    project's own backtests before the cooldown was added.
