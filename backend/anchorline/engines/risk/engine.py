"""Three-layer deterministic risk engine (spec section 17). No AI input can override a failed check.

Layer 1 policy & compliance · Layer 2 portfolio & exposure (Decimal, reservations included) ·
Layer 3 live broker account validation (fresh account, positions, open orders, quote, policy,
market state, safe mode). All monetary arithmetic uses Decimal.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from anchorline.core.config import ALPACA_PAPER_TRADING_HOST, PERMANENT
from anchorline.core.util import D, NY, ensure_utc, money
from anchorline.database.audit import audit, jsonable
from anchorline.database.models import (
    CapitalReservation, DecisionProposal, FinancialEvent, Opportunity, OrderIntent, Position, RiskCheck,
)
from anchorline.domain.policy import entry_target_fraction, exposure_limit_fraction, get_active_policy
from anchorline.engines.enrichment.enricher import validate_quote
from anchorline.engines.reliability.ops import safe_mode
from anchorline.scheduler.calendar import current_or_next_session, holding_deadline, market_state

MIN_ENTRY_USD = Decimal("1000")
MAX_ENTRY_USD = Decimal("10000")
LIMIT_SLIPPAGE = Decimal("0.005")  # marketable-limit cap: entry limit = ask * (1 + 0.5%)
COST_BUFFER = Decimal("0")  # Alpaca paper equities: commission-free; regulatory fees apply to sells only
OPEN_ORDER_STATES = ("INTENT_CREATED", "RISK_APPROVED", "SUBMITTING", "SUBMISSION_UNCERTAIN", "SUBMITTED",
                     "ACCEPTED", "PARTIALLY_FILLED", "CANCEL_REQUESTED", "RECONCILIATION_REQUIRED")


@dataclass
class RiskResult:
    approved: bool
    quantity: Decimal = Decimal("0")
    notional: Decimal = Decimal("0")
    limit_price: Decimal | None = None
    reference_price: Decimal | None = None
    checks: list[dict] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)
    account: dict = field(default_factory=dict)
    exposure_before: Decimal = Decimal("0")
    exposure_after: Decimal = Decimal("0")
    cash_before: Decimal = Decimal("0")
    projected_cash_after: Decimal = Decimal("0")
    policy_version_id: str = ""
    risk_check_id: str | None = None


def _check(res: RiskResult, name: str, ok: bool, code: str, detail=None):
    res.checks.append({"check": name, "passed": bool(ok), "code": None if ok else code, "detail": jsonable(detail)})
    if not ok:
        res.codes.append(code)


def assert_paper_environment(ctx) -> bool:
    b = ctx.broker
    if ctx.mode == "SIMULATION":
        return b.mode == "SIMULATION"
    base = getattr(b, "base", "")
    return (urlparse(base).hostname or "").lower() == ALPACA_PAPER_TRADING_HOST


class RiskEngine:
    component = "risk_engine"

    def __init__(self, ctx):
        self.ctx = ctx

    # ---------------------------------------------------------------- Layer 1
    def _layer1(self, s: Session, res: RiskResult, opp: Opportunity, dec: DecisionProposal, pv,
                exclude_position_id: str | None = None) -> None:
        now = self.ctx.now()
        vals = pv.values
        _check(res, "paper_account_only", assert_paper_environment(self.ctx) and vals.get("paper_trading_only") is True,
               "LIVE_TRADING_FORBIDDEN")
        ev = s.get(FinancialEvent, opp.event_id)
        _check(res, "verified_news_catalyst", ev is not None and ev.verification_state == "VERIFIED"
               and bool((opp.enriched_snapshot or {}).get("evidence_ids")), "NO_VERIFIED_CATALYST")
        _check(res, "active_policy_authorized", pv.is_active is True, "POLICY_NOT_ACTIVE")
        tv = (opp.enriched_snapshot or {}).get("ticker_validation", {})
        _check(res, "instrument_allowed", opp.ticker not in set(vals.get("restricted_tickers", [])) and tv.get("valid") is True,
               "INSTRUMENT_RESTRICTED_OR_INVALID", opp.ticker)
        restricted_sectors = set(vals.get("restricted_sectors", []))
        sector = (tv.get("sector") or "").upper() or None
        _check(res, "sector_allowed", not restricted_sectors or (sector is not None and sector not in restricted_sectors),
               "SECTOR_RESTRICTED_OR_UNKNOWN", sector)
        _check(res, "action_allowed", dec.proposed_action == "OPEN_LONG_CANDIDATE"
               and dec.proposed_action in PERMANENT.allowed_actions, "ACTION_NOT_ALLOWED", dec.proposed_action)
        _check(res, "score_threshold", opp.score is not None and opp.score >= self.ctx.settings.SCORE_ELIGIBLE_THRESHOLD,
               "SCORE_BELOW_THRESHOLD", str(opp.score))
        mstate = market_state(s, now)
        sess = current_or_next_session(s, now)
        buffer = timedelta(minutes=max(self.ctx.settings.EXIT_BUFFER_MINUTES, 15 if self.ctx.mode == "PAPER" else 0))
        _check(res, "trading_session_eligible", mstate == "OPEN" and sess is not None and now < sess.close_utc - buffer,
               "OUTSIDE_ENTRY_WINDOW", mstate)
        hold = int(dec.payload.get("proposed_holding_period_sessions", 99))
        max_hold = min(int(vals["max_holding_sessions"]), PERMANENT.max_holding_trading_sessions)
        _check(res, "holding_period_permitted", hold <= max_hold, "HOLDING_PERIOD_EXCEEDS_POLICY", hold)
        dl = holding_deadline(s, now, min(hold, max_hold) if hold >= 1 else max_hold, self.ctx.settings.EXIT_BUFFER_MINUTES)
        pilot_end = self.ctx.settings.trading_end
        today = now.astimezone(NY).date()
        _check(res, "within_pilot_window", self.ctx.settings.PILOT_START_DATE <= today <= pilot_end,
               "OUTSIDE_PILOT_WINDOW", today.isoformat())
        _check(res, "exit_completable_in_pilot", dl is not None and dl[0] <= pilot_end,
               "EXIT_DEADLINE_AFTER_PILOT_END", dl[0].isoformat() if dl else None)
        _check(res, "new_positions_enabled", vals.get("new_positions_enabled") is True, "NEW_POSITIONS_DISABLED")
        sm = safe_mode(s)
        _check(res, "not_in_safe_mode", not sm["active"], "SAFE_MODE_ACTIVE", list(sm["reasons"]))
        q = select(func.count()).select_from(Position).where(Position.ticker == opp.ticker, Position.status != "CLOSED")
        if exclude_position_id:
            q = q.where(Position.position_id != exclude_position_id)
        existing = s.execute(q).scalar()
        _check(res, "no_existing_position_in_ticker", existing == 0, "EXISTING_POSITION_IN_TICKER")

    # ---------------------------------------------------------------- Layers 2 + 3
    def _account_state(self, s: Session, res: RiskResult) -> dict | None:
        try:
            acct = self.ctx.broker.get_account()
            positions = self.ctx.broker.list_positions()
            open_orders = self.ctx.broker.list_open_orders()
        except Exception as exc:  # noqa: BLE001
            _check(res, "broker_account_available", False, "BROKER_STATE_UNAVAILABLE", str(exc)[:200])
            return None
        _check(res, "broker_account_available", acct.status in ("ACTIVE", "active") and not acct.trading_blocked,
               "BROKER_ACCOUNT_UNAVAILABLE", acct.status)
        _check(res, "broker_is_paper", acct.is_paper, "BROKER_NOT_PAPER")
        reserved_total = s.execute(select(func.coalesce(func.sum(CapitalReservation.amount), 0)).where(
            CapitalReservation.status == "ACTIVE")).scalar()
        state = {"account_id": acct.account_id, "cash": acct.cash, "equity": acct.equity,
                 "buying_power_ignored": acct.buying_power, "reserved_total": D(reserved_total),
                 "positions": {p.ticker: {"qty": p.qty, "market_value": p.market_value} for p in positions},
                 "broker_open_orders": [{"client_order_id": o.client_order_id, "ticker": o.ticker, "side": o.side,
                                         "qty": o.qty, "filled_qty": o.filled_qty} for o in open_orders]}
        res.account = jsonable(state)
        # broker vs local reconciliation precondition: every broker open order must be known locally
        known = {c for (c,) in s.execute(select(OrderIntent.client_order_id))}
        unknown = [o.client_order_id for o in open_orders if o.client_order_id not in known]
        _check(res, "broker_local_state_reconciled", not unknown, "RECONCILIATION_REQUIRED", unknown)
        return state

    def _size(self, s: Session, res: RiskResult, ticker: str, state: dict, pv, ask: Decimal,
              exclude_intent_id: str | None = None) -> None:
        vals = pv.values
        equity, cash = D(state["equity"]), D(state["cash"])
        limit_frac, target_frac = exposure_limit_fraction(vals), entry_target_fraction(vals)
        max_exposure = (equity * limit_frac).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        target = (equity * target_frac).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        cur_mv = D(state["positions"].get(ticker, {}).get("market_value", 0))
        q = select(func.coalesce(func.sum(CapitalReservation.amount), 0)).where(
            CapitalReservation.status == "ACTIVE", CapitalReservation.ticker == ticker)
        q_all = select(func.coalesce(func.sum(CapitalReservation.amount), 0)).where(CapitalReservation.status == "ACTIVE")
        if exclude_intent_id:
            q = q.where(CapitalReservation.order_intent_id != exclude_intent_id)
            q_all = q_all.where(CapitalReservation.order_intent_id != exclude_intent_id)
        reserved_ticker, reserved_all = D(s.execute(q).scalar()), D(s.execute(q_all).scalar())
        exposure_before = cur_mv + reserved_ticker
        limit_price = (ask * (1 + LIMIT_SLIPPAGE)).quantize(Decimal("0.01"))
        room = min(target, max_exposure - exposure_before)
        min_reserve = max(D(vals["min_cash_reserve_usd"]), Decimal("0.01"))  # cash must stay strictly positive
        cash_room = cash - reserved_all - min_reserve - COST_BUFFER
        budget = min(room, cash_room, MAX_ENTRY_USD)
        if self.ctx.mode == "PAPER":
            from anchorline.engines.risk.allocation import allocations
            caps = allocations(s, current_or_next_session(s, self.ctx.now()))
            if ticker in caps:
                budget = min(budget, D(caps[ticker]))
                _check(res, "owner_budget", MIN_ENTRY_USD <= D(caps[ticker]) <= MAX_ENTRY_USD,
                       "INVALID_OWNER_BUDGET", caps[ticker])
        qty = (budget / limit_price).to_integral_value(rounding=ROUND_DOWN) if budget > 0 else Decimal("0")
        adv = (self._opp_snapshot or {}).get("liquidity_context", {}).get("avg_daily_volume_20d")
        liquidity_cap = (D(adv) * self.ctx.settings.MAX_ORDER_PCT_OF_ADV).to_integral_value(rounding=ROUND_DOWN) if adv else Decimal("0")
        qty = min(qty, liquidity_cap)  # safely reduce size rather than exceed liquidity budget
        notional = money(qty * limit_price)
        res.exposure_before, res.cash_before = money(exposure_before), money(cash)
        res.exposure_after = money(exposure_before + notional)
        res.projected_cash_after = money(cash - reserved_all - notional - COST_BUFFER)
        res.quantity, res.notional, res.limit_price, res.reference_price = qty, notional, limit_price, ask
        _check(res, "equity_positive", equity > 0, "EQUITY_NOT_POSITIVE", equity)
        _check(res, "stock_exposure_within_limit", qty >= 1 and res.exposure_after <= max_exposure,
               "STOCK_EXPOSURE_LIMIT", {"exposure_after": res.exposure_after, "max": max_exposure,
                                        "existing": exposure_before})
        _check(res, "cash_remains_positive", qty >= 1 and res.projected_cash_after > 0
               and res.projected_cash_after >= min_reserve, "CASH_WOULD_BE_NONPOSITIVE",
               {"projected_cash_after": res.projected_cash_after, "min_reserve": min_reserve})
        _check(res, "entry_value_usd", qty * ask >= MIN_ENTRY_USD and notional <= MAX_ENTRY_USD,
               "ENTRY_OUTSIDE_USD_RANGE", {"at_ask": qty * ask, "at_limit": notional})
        _check(res, "minimum_one_share", qty >= 1, "SIZE_BELOW_ONE_SHARE", str(qty))
        _check(res, "order_size_vs_liquidity", adv is not None and qty <= liquidity_cap,
               "LIQUIDITY_DATA_MISSING", {"qty": qty, "adv": adv, "cap": liquidity_cap})

    def _fresh_quote(self, s: Session, res: RiskResult, ticker: str) -> Decimal | None:
        now = self.ctx.now()
        try:
            q = self.ctx.market_data.latest_quote(ticker)
        except Exception as exc:  # noqa: BLE001
            _check(res, "fresh_quote", False, "MARKET_DATA_UNAVAILABLE", str(exc)[:200])
            return None
        chk = validate_quote(q, now, self.ctx.settings.MAX_QUOTE_AGE_SECONDS, market_state(s, now))
        _check(res, "fresh_quote", chk["usable_for_execution"] and q.ask is not None, "STALE_OR_INVALID_QUOTE", chk)
        if q.ask is not None and q.bid is not None and q.bid > 0:
            spread = (q.ask - q.bid) / ((q.ask + q.bid) / 2) * 10000
            _check(res, "spread_acceptable", spread <= self.ctx.settings.MAX_SPREAD_BPS, "SPREAD_TOO_WIDE", spread)
        if self.ctx.mode == "PAPER":
            _check(res, "two_sided_realtime", bool(q.realtime and q.bid and q.ask and q.bid > 0 and q.ask >= q.bid),
                   "REALTIME_QUOTE_REQUIRED")
        return q.ask

    def evaluate_entry(self, s: Session, opp: Opportunity, dec: DecisionProposal, stage: str = "PRE_TRADE",
                       exclude_intent_id: str | None = None, exclude_position_id: str | None = None) -> RiskResult:
        """Full three-layer validation. Caller must hold the account execution lock."""
        pv = get_active_policy(s)
        res = RiskResult(approved=False, policy_version_id=pv.policy_version_id)
        self._opp_snapshot = opp.enriched_snapshot
        self._layer1(s, res, opp, dec, pv, exclude_position_id)
        state = self._account_state(s, res)
        ask = self._fresh_quote(s, res, opp.ticker)
        if state is not None and ask is not None:
            if self.ctx.mode == "PAPER":
                context = self._opp_snapshot.get("market_context", {})
                snapshot = self._opp_snapshot.get("market_snapshot", {})
                last = D(snapshot.get("last") or 0)
                vwap = D(context.get("session_vwap") or 0)
                try:
                    bar_age = self.ctx.now() - ensure_utc(datetime.fromisoformat(context["last_bar"]))
                    recent = timedelta(0) <= bar_age <= timedelta(minutes=5)
                except (KeyError, TypeError, ValueError):
                    recent = False
                _check(res, "recent_intraday_bar", recent, "STALE_INTRADAY_BAR")
                _check(res, "relative_strength", D(context.get("company_specific_move_pct") or 0) > 0,
                       "RELATIVE_STRENGTH_UNCONFIRMED")
                _check(res, "vwap_confirmation", 0 < vwap < min(ask, last), "VWAP_UNCONFIRMED")
                _check(res, "entry_not_extended", ask <= last * (1 + LIMIT_SLIPPAGE), "PRICE_MOVED")
                _check(res, "liquid_setup", bool(self._opp_snapshot.get("liquidity_context", {}).get("adequate")),
                       "LIQUIDITY_UNCONFIRMED")
            self._size(s, res, opp.ticker, state, pv, ask, exclude_intent_id)
            if exclude_intent_id and not res.codes:
                intent = s.get(OrderIntent, exclude_intent_id)
                # Submission keeps the original limit and quantity unless downsizing.
                if intent and intent.quantity <= res.quantity:
                    if self.ctx.mode == "PAPER":
                        from anchorline.engines.risk.allocation import allocations
                        caps = allocations(s, current_or_next_session(s, self.ctx.now()))
                        if opp.ticker in caps:
                            _check(res, "retained_owner_budget", intent.limit_price is not None
                                   and intent.quantity * intent.limit_price <= D(caps[opp.ticker]),
                                   "OWNER_BUDGET_EXCEEDED")
                    _check(res, "retained_entry_value_usd",
                           intent.limit_price is not None
                           and intent.quantity * min(ask, intent.limit_price) >= MIN_ENTRY_USD
                           and intent.quantity * intent.limit_price <= MAX_ENTRY_USD,
                           "ENTRY_OUTSIDE_USD_RANGE")
        res.approved = not res.codes
        if not res.approved:
            res.quantity = Decimal("0")
            res.notional = Decimal("0")
        now = self.ctx.now()
        rc = RiskCheck(opportunity_id=opp.opportunity_id, decision_id=dec.decision_id, ticker=opp.ticker, stage=stage,
                       approved=res.approved, approved_quantity=res.quantity, approved_notional=res.notional,
                       policy_version_id=pv.policy_version_id, account_snapshot=res.account,
                       exposure_before=res.exposure_before, exposure_after=res.exposure_after,
                       cash_before=res.cash_before, projected_cash_after=res.projected_cash_after,
                       check_results=res.checks, rejection_codes=res.codes, validation_timestamp=now,
                       approval_expiry=now + timedelta(seconds=self.ctx.settings.RISK_APPROVAL_TTL_SECONDS)
                       if res.approved else None)
        s.add(rc)
        s.flush()
        res.risk_check_id = rc.risk_check_id
        audit(s, component=self.component, action=f"RISK_{stage}", entity_type="OPPORTUNITY", entity_id=opp.opportunity_id,
              correlation_id=opp.correlation_id, new_state="APPROVED" if res.approved else "REJECTED",
              policy_version_id=pv.policy_version_id, success=res.approved, reason_code=res.codes[0] if res.codes else None,
              details={"risk_check_id": rc.risk_check_id, "qty": res.quantity, "notional": res.notional,
                       "exposure_after": res.exposure_after, "projected_cash_after": res.projected_cash_after,
                       "codes": res.codes})
        return res

    @staticmethod
    def approval_valid(s: Session, rc: RiskCheck, now, active_policy_id: str) -> tuple[bool, str | None]:
        if rc.invalidated:
            return False, "APPROVAL_INVALIDATED"
        if rc.policy_version_id != active_policy_id:
            return False, "POLICY_VERSION_STALE"
        if rc.approval_expiry is None or ensure_utc(rc.approval_expiry) < now:
            return False, "APPROVAL_EXPIRED"
        return True, None
