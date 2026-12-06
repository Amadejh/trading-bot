"""Email notifications for live trading: sent on every position open/close.

Uses only the Python standard library (smtplib + email) so it stays
lightweight -- no new dependency. Live trading only; the backtest never
imports this module. Every public function swallows its own exceptions and
logs them -- a bad password, a network blip, or Gmail being unreachable
must never crash the trading loop.
"""
import logging
import smtplib
from datetime import datetime, timezone
from email.mime.text import MIMEText
from typing import Optional

import config

logger = logging.getLogger("trading_bot")

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587

STRATEGY_LABELS = {
    "mean_reversion": "Mean Reversion",
    "momentum": "Momentum Breakout",
    "trend": "Trend Following",
}


def _send(subject: str, body: str) -> bool:
    if not config.EMAIL_NOTIFICATIONS_ENABLED:
        return False

    if not config.SMTP_EMAIL or not config.SMTP_APP_PASSWORD:
        logger.warning("Email notifications enabled but SMTP_EMAIL/SMTP_APP_PASSWORD not set, skipping")
        return False

    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"] = config.SMTP_EMAIL
    msg["To"] = config.SMTP_EMAIL

    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
            server.starttls()
            server.login(config.SMTP_EMAIL, config.SMTP_APP_PASSWORD)
            server.sendmail(config.SMTP_EMAIL, [config.SMTP_EMAIL], msg.as_string())
        logger.info("Sent notification email: %s", subject)
        return True
    except Exception as exc:
        logger.error("Failed to send notification email (%s): %s", subject, exc)
        return False


def _format_duration(entry_time: datetime) -> str:
    delta = datetime.utcnow() - entry_time
    total_seconds = max(int(delta.total_seconds()), 0)
    days, remainder = divmod(total_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, _ = divmod(remainder, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    return " ".join(parts)


def _signed(value: float) -> str:
    return f"+{value:.2f}" if value >= 0 else f"{value:.2f}"


def notify_trade_opened(symbol: str, side: str, strategy_key: str, entry_price: float,
                         quantity: float, trigger_reason: str, hard_stop_price: float,
                         trailing_stop_price: Optional[float], dollar_risk: float, equity: float):
    """Compose and send the trade-opened email. Never raises -- any failure
    (bad credentials, network issue, or even a bug in this function) is
    caught and logged so it can never take down the trading loop."""
    try:
        strategy_label = STRATEGY_LABELS.get(strategy_key, strategy_key)
        risk_pct = (dollar_risk / equity * 100) if equity else 0.0

        if trailing_stop_price is not None:
            trailing_line = f"${trailing_stop_price:.4f}"
        else:
            trailing_line = "n/a (this strategy exits on its own signal, not a trailing stop)"

        subject = f"Trade Opened: {side} {symbol} @ {entry_price:.2f}"
        body = (
            f"Opened {side} {symbol}\n\n"
            f"Strategy: {strategy_label}\n"
            f"Trigger: {trigger_reason}\n\n"
            f"Entry price: ${entry_price:.4f}\n"
            f"Position size: {quantity} units\n"
            f"Risking: ${dollar_risk:.2f} ({risk_pct:.2f}% of equity)\n"
            f"Hard stop: ${hard_stop_price:.4f} (fixed, caps loss at ~1% of equity, no exceptions)\n"
            f"Trailing stop: {trailing_line}\n\n"
            f"Time: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}\n"
        )
        _send(subject, body)
    except Exception as exc:
        logger.error("Failed to compose/send trade-opened email for %s: %s", symbol, exc)


def notify_trade_closed(symbol: str, side: str, strategy_key: str, entry_price: float,
                         exit_price: float, quantity: float, entry_reason: str, close_reason: str,
                         pnl_dollars: float, entry_time: datetime):
    """Compose and send the trade-closed email. Never raises -- same
    fail-safe guarantee as notify_trade_opened."""
    try:
        strategy_label = STRATEGY_LABELS.get(strategy_key, strategy_key)
        notional = entry_price * quantity
        pnl_pct = (pnl_dollars / notional * 100) if notional else 0.0
        duration = _format_duration(entry_time)

        subject = f"Trade Closed: {symbol} {side}, P&L {_signed(pnl_dollars)} ({_signed(pnl_pct)}%)"
        body = (
            f"Closed {side} {symbol}\n\n"
            f"Opened because: {entry_reason} ({strategy_label})\n"
            f"Closed because: {close_reason}\n\n"
            f"Entry: ${entry_price:.4f}  ->  Exit: ${exit_price:.4f}\n"
            f"Held: {duration}\n"
            f"P&L: {_signed(pnl_dollars)} USD ({_signed(pnl_pct)}% of position value)\n\n"
            f"Time: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}\n"
        )
        _send(subject, body)
    except Exception as exc:
        logger.error("Failed to compose/send trade-closed email for %s: %s", symbol, exc)
