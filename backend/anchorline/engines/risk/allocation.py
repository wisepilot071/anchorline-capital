"""Shared paper budgets. No path here creates a broker order or authorizes a symbol."""
from datetime import timedelta
from decimal import Decimal
import re

from sqlalchemy import select
from anchorline.database.audit import audit
from anchorline.database.models import Position
from anchorline.domain.policy import get_active_policy
from anchorline.engines.reliability.ops import get_meta, set_meta, safe_mode
from anchorline.scheduler.calendar import current_or_next_session
from anchorline.scheduler.locks import ACCOUNT_EXECUTION_LOCK, held_lock

KEY = "paper_allocation"


class BudgetError(ValueError):
    """Safe to display on the public dashboard."""


def allocations(s, session):
    saved = get_meta(s, KEY, {})
    return saved.get("items", {}) if session and saved.get("day") == str(session.day) else {}


def set_allocation(s, ctx, req):
    from anchorline.engines.risk.engine import assert_paper_environment
    ticker, amount = req.get("ticker"), req.get("usd")
    if ctx.mode != "PAPER" or not assert_paper_environment(ctx):
        raise BudgetError("Paper account unavailable.")
    if not isinstance(ticker, str) or not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,8}", ticker):
        raise BudgetError("Enter a valid stock symbol.")
    if type(amount) is not int or not (amount == 0 or 1000 <= amount <= 10000):
        raise BudgetError("Choose a whole dollar amount from $1,000 to $10,000.")
    if amount:
        asset = ctx.broker.get_asset(ticker)
        if not asset or not asset.tradable or asset.status != "active" or asset.asset_class != "us_equity":
            raise BudgetError("This symbol is not an active, tradable US equity.")
    with held_lock(ACCOUNT_EXECUTION_LOCK, ttl_seconds=30, wait_seconds=3):
        now = ctx.now()
        ss = current_or_next_session(s, now)
        if not ss or req.get("day") != str(ss.day) or now >= ss.close_utc - timedelta(minutes=max(15, ctx.settings.EXIT_BUFFER_MINUTES)):
            raise BudgetError("The session has changed or the entry window is closed.")
        items = allocations(s, ss)
        if amount:
            pv = get_active_policy(s)
            if (not pv.is_active or not pv.values.get("new_positions_enabled") or safe_mode(s)["active"]
                    or ticker in pv.values.get("restricted_tickers", []) or not pv.values.get("paper_trading_only")):
                raise BudgetError("The current policy prevents this allocation.")
            if s.scalar(select(Position).where(Position.status != "CLOSED", Position.ticker == ticker)):
                raise BudgetError("Already held or pending. No additional shares requested.")
            account = ctx.broker.get_account()
            items[ticker] = amount
            if (not account.is_paper or account.trading_blocked or len(items) > 20 or
                    sum(items.values()) > account.cash - Decimal(str(pv.values["min_cash_reserve_usd"]))):
                raise BudgetError("Check account availability, cash reserve and existing budgets.")
        else:
            items.pop(ticker, None)
        set_meta(s, KEY, {"day": str(ss.day), "items": items})
        audit(s, component="paper_dashboard", action="PAPER_BUDGET_SET" if amount else "PAPER_BUDGET_REMOVED",
              entity_type="TICKER", entity_id=ticker, details={"day": str(ss.day), "max_usd": amount})
        s.commit()
    return "Budget saved for this session. Waiting for an eligible AI buy." if amount else "Budget removed. Standard AI sizing applies."
