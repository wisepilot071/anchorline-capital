"""Live position monitoring (spec 20) and the independent exit engine (spec 21).

The mandatory part (prices, exposure breaches, cash, holding deadlines, policy exits, final pilot
close) is fully deterministic and never calls an LLM. Thesis review is a separate optional step:
if the AI is unavailable it is skipped and mandatory exits continue unaffected.

Exit precedence (lower number = higher priority):
1 position stop loss and permanent safety remediation · 2 mandatory holding deadline · 3 authorised policy exit ·
4 final pilot reconciliation · 5 verified thesis invalidation · 6 other discretionary exits.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.core.util import D, NY, ensure_utc, money
from anchorline.database.audit import audit, jsonable
from anchorline.database.models import (
    DecisionProposal, EventEvidence, FinancialEvent, NewsArticle, OrderIntent, PortfolioSnapshot, Position,
)
from anchorline.domain.policy import entry_target_fraction, exposure_limit_fraction, get_active_policy
from anchorline.domain.states import ORDER_TERMINAL
from anchorline.engines.execution.executor import ExecutionEngine
from anchorline.engines.intelligence.llm_runner import run_llm_task
from anchorline.engines.reliability.ops import (
    ai_budget_exhausted, clear_safe_mode_reason, enter_safe_mode, raise_incident, resolve_incident,
)
from anchorline.engines.execution.executor import planned_holding_sessions
from anchorline.scheduler.calendar import holding_deadline, session_on
from anchorline.schemas.contracts import ThesisCheck

STOP_LOSS_FRACTION = Decimal("0.10")
TAKE_PROFIT_FRACTION = Decimal("0.10")
PRIORITY = {"SAFETY_REMEDIATION": 1, "HOLDING_DEADLINE": 2, "POLICY_EXIT": 3, "PILOT_FINAL_CLOSE": 4,
            "THESIS_INVALIDATED": 5, "DISCRETIONARY": 6}
LIVE = ("OPEN", "PARTIALLY_OPEN", "PARTIALLY_CLOSED", "EXIT_REQUIRED", "PENDING_EXIT", "RECONCILIATION_REQUIRED")


class ExitEngine:
    component = "exit_engine"

    def __init__(self, ctx):
        self.ctx = ctx
        self.exe = ExecutionEngine(ctx)

    # ------------------------------------------------------------ L1/L2 monitoring
    def monitor(self, s: Session) -> dict:
        now = self.ctx.now()
        positions = s.execute(select(Position).where(Position.status.in_(LIVE))).scalars().all()
        stale = []
        for p in positions:
            try:
                q = self.ctx.market_data.latest_quote(p.ticker)
                px = q.last or q.bid
                if px is not None:
                    p.latest_price, p.latest_price_at = px, q.timestamp
                    p.latest_market_value = money(px * p.quantity_open)
                    if p.average_entry_price is not None:
                        p.unrealized_pnl = money((px - p.average_entry_price) * p.quantity_open)
            except Exception as exc:  # noqa: BLE001 - monitoring continues with last known price, labelled stale
                stale.append({"ticker": p.ticker, "error": str(exc)[:120]})
        if stale:
            raise_incident(s, severity="MEDIUM", component=self.component, dedupe_key="position_price_stale",
                           description=f"position prices could not be refreshed: {stale}")
        else:
            resolve_incident(s, "position_price_stale", "prices refreshed")
        s.commit()
        return {"positions": len(positions), "stale": stale}

    def snapshot_portfolio(self, s: Session) -> PortfolioSnapshot | None:
        try:
            acct = self.ctx.broker.get_account()
            bpos = self.ctx.broker.list_positions()
        except Exception as exc:  # noqa: BLE001
            raise_incident(s, severity="HIGH", component=self.component, dedupe_key="broker_account_unavailable",
                           description=f"broker account unavailable: {str(exc)[:200]}")
            s.commit()
            return None
        resolve_incident(s, "broker_account_unavailable", "broker reachable")
        snap = PortfolioSnapshot(taken_at=self.ctx.now(), equity=money(acct.equity), cash=money(acct.cash),
                                 positions_value=money(acct.equity - acct.cash), environment=self.ctx.mode,
                                 source="SIMULATED_BROKER" if self.ctx.mode == "SIMULATION" else "ALPACA_PAPER",
                                 positions=jsonable([{"ticker": p.ticker, "qty": p.qty, "market_value": p.market_value,
                                                      "avg_entry_price": p.avg_entry_price} for p in bpos]),
                                 reconciled=all(x.reconciliation_status != "MISMATCH" for x in s.execute(
                                     select(Position).where(Position.status.in_(LIVE))).scalars()))
        if self.ctx.mode == "PAPER":
            by_symbol = {b.ticker: b for b in bpos}
            for pos in s.scalars(select(Position).where(Position.status.in_(LIVE))):
                broker = by_symbol.get(pos.ticker)
                if not broker or pos.quantity_open != broker.qty:
                    snap.reconciled = False
                    continue
                if broker.current_price and broker.current_price > 0 and pos.average_entry_price:
                    pos.latest_price, pos.latest_price_at = broker.current_price, snap.taken_at
                    pos.latest_market_value = money(broker.market_value)
                    pos.unrealized_pnl = money(broker.market_value - pos.average_entry_price * broker.qty)
        s.add(snap)
        if acct.cash <= 0:
            enter_safe_mode(s, "cash_nonpositive", f"broker cash is {acct.cash}")
        else:
            clear_safe_mode_reason(s, "cash_nonpositive")
        s.commit()
        return snap

    # ------------------------------------------------------------ deterministic exit scan
    def mandatory_scan(self, s: Session) -> list[dict]:
        now = self.ctx.now()
        pv = get_active_policy(s)
        vals = pv.values
        actions = []
        try:
            acct = self.ctx.broker.get_account()
            equity = acct.equity
        except Exception:  # noqa: BLE001
            equity = None
        limit = exposure_limit_fraction(vals)
        today = now.astimezone(NY).date()
        pilot_end = self.ctx.settings.trading_end
        sess_today = session_on(s, today)
        flatten = ((int(vals["max_holding_sessions"]) == 1 or self.ctx.settings.RECURRING_PAPER_SESSIONS)
                   and sess_today is not None
                   and now >= sess_today.close_utc - timedelta(minutes=self.ctx.settings.EXIT_BUFFER_MINUTES))
        if flatten:
            # Cancel remaining buys before closing filled quantities. Repeat on every scan.
            if self.exe.cancel_open_entry_orders(s, "INTRADAY_CUTOFF"):
                self.exe.sync_orders(s)
                self.exe.sync_fills(s)
        positions = s.scalars(select(Position).where(Position.status.in_(LIVE))).all()
        marks = {}
        if positions and not flatten:
            try:
                marks = {b.ticker: b.current_price for b in self.ctx.broker.list_positions() if b.qty > 0}
            except Exception:
                # Other mandatory exits must still run when marks are unavailable.
                pass
        missing = []
        for p in positions:
            if p.quantity_open <= 0:
                continue
            if flatten:
                it = self.exe.create_exit(s, p, "MANDATORY_HOLDING_DEADLINE", PRIORITY["HOLDING_DEADLINE"])
                actions.append({"position": p.position_id, "reason": "HOLDING_DEADLINE",
                                "intent": it and it.order_intent_id})
                continue
            mark = marks.get(p.ticker)
            if not mark or mark <= 0 or not p.average_entry_price or p.average_entry_price <= 0:
                missing.append(p.ticker)
            elif mark <= p.average_entry_price * (1 - STOP_LOSS_FRACTION):
                p.latest_price, p.latest_price_at = mark, now
                it = self.exe.create_exit(s, p, "STOP_LOSS_10_PERCENT", PRIORITY["SAFETY_REMEDIATION"])
                actions.append({"position": p.position_id, "reason": "STOP_LOSS_10_PERCENT",
                                "intent": it and it.order_intent_id})
                continue
            elif self.ctx.mode == "PAPER" and mark >= p.average_entry_price * (1 + TAKE_PROFIT_FRACTION):
                p.latest_price, p.latest_price_at = mark, now
                it = self.exe.create_exit(s, p, "TAKE_PROFIT_10_PERCENT", PRIORITY["POLICY_EXIT"])
                actions.append({"position": p.position_id, "reason": "TAKE_PROFIT_10_PERCENT",
                                "intent": it and it.order_intent_id})
                continue
            # (1) permanent safety remediation: exposure above active limit
            if equity and p.latest_market_value is not None and p.latest_market_value > equity * limit:
                target_val = equity * entry_target_fraction(vals)
                px = p.latest_price or D(1)
                reduce_qty = ((p.latest_market_value - target_val) / px).to_integral_value(rounding=ROUND_UP)
                reduce_qty = min(max(reduce_qty, Decimal("1")), p.quantity_open)
                raise_incident(s, severity="HIGH", component="risk_monitor", dedupe_key=f"exposure_breach:{p.position_id}",
                               description=(f"{p.ticker} exposure {p.latest_market_value} exceeds "
                                            f"{limit * 100}% of equity {equity}; remediation sell {reduce_qty} pending confirmation"),
                               affected=[p.position_id])
                it = self.exe.create_exit(s, p, "SAFETY_REMEDIATION_EXPOSURE", PRIORITY["SAFETY_REMEDIATION"],
                                          qty=reduce_qty, purpose="REMEDIATION" if reduce_qty < p.quantity_open else "EXIT")
                actions.append({"position": p.position_id, "reason": "SAFETY_REMEDIATION", "intent": it and it.order_intent_id})
                continue
            elif equity:
                resolve_incident(s, f"exposure_breach:{p.position_id}", "exposure back within limit (confirmed by price/fill)")
            # (2) mandatory holding deadline — recomputed from first fill under the ACTIVE policy (may tighten)
            if p.entry_timestamp is not None:
                dl = holding_deadline(s, ensure_utc(p.entry_timestamp), planned_holding_sessions(s, p, vals),
                                      self.ctx.settings.EXIT_BUFFER_MINUTES)
                if dl and (p.exit_deadline_at is None or dl[1] < ensure_utc(p.exit_deadline_at)):
                    p.mandatory_exit_session, p.exit_deadline_at = dl[0], dl[1]
                if p.exit_deadline_at is not None and now >= ensure_utc(p.exit_deadline_at):
                    it = self.exe.create_exit(s, p, "MANDATORY_HOLDING_DEADLINE", PRIORITY["HOLDING_DEADLINE"])
                    actions.append({"position": p.position_id, "reason": "HOLDING_DEADLINE", "intent": it and it.order_intent_id})
                    continue
            # (3) authorised policy exits
            if p.ticker in set(vals.get("restricted_tickers", [])):
                it = self.exe.create_exit(s, p, "POLICY_RESTRICTED_TICKER", PRIORITY["POLICY_EXIT"])
                actions.append({"position": p.position_id, "reason": "POLICY_EXIT", "intent": it and it.order_intent_id})
                continue
            if p.position_id in set(vals.get("requested_closures", [])):
                it = self.exe.create_exit(s, p, "AUTHORIZED_CLOSURE_INSTRUCTION", PRIORITY["POLICY_EXIT"])
                actions.append({"position": p.position_id, "reason": "POLICY_EXIT", "intent": it and it.order_intent_id})
                continue
            # (4) final pilot reconciliation
            if today >= pilot_end and sess_today and now >= sess_today.close_utc - timedelta(
                    minutes=self.ctx.settings.EXIT_BUFFER_MINUTES):
                it = self.exe.create_exit(s, p, "PILOT_FINAL_CLOSE", PRIORITY["PILOT_FINAL_CLOSE"])
                actions.append({"position": p.position_id, "reason": "PILOT_FINAL_CLOSE", "intent": it and it.order_intent_id})
                continue
            if p.thesis_status == "THESIS_INVALIDATED":
                it = self.exe.create_exit(s, p, "VERIFIED_THESIS_INVALIDATION", PRIORITY["THESIS_INVALIDATED"])
                actions.append({"position": p.position_id, "reason": "THESIS", "intent": it and it.order_intent_id})
        if missing:
            raise_incident(s, severity="HIGH", component=self.component, dedupe_key="stop_mark_missing",
                           description=f"Cannot check loss threshold for {missing}")
        else:
            resolve_incident(s, "stop_mark_missing", "Broker marks available")
        # positions needing an exit but lacking an active exit intent (retries after cancel/reject/expiry)
        for p in s.execute(select(Position).where(Position.status == "EXIT_REQUIRED")).scalars().all():
            active = s.execute(select(OrderIntent).where(OrderIntent.position_id == p.position_id,
                                                         OrderIntent.purpose.in_(["EXIT", "REMEDIATION"]),
                                                         OrderIntent.state.notin_(list(ORDER_TERMINAL)))).first()
            if not active and p.quantity_open > 0:
                it = self.exe.create_exit(s, p, p.exit_reason or "EXIT_RETRY", PRIORITY["HOLDING_DEADLINE"])
                actions.append({"position": p.position_id, "reason": "RETRY", "intent": it and it.order_intent_id})
        s.commit()
        return actions

    def submit_exits(self, s: Session) -> list[str]:
        out = []
        intents = s.execute(select(OrderIntent).where(OrderIntent.purpose.in_(["EXIT", "REMEDIATION"]),
                                                      OrderIntent.state == "RISK_APPROVED")
                            .order_by(OrderIntent.exit_priority, OrderIntent.created_at)).scalars().all()
        for it in intents:
            out.append(self.exe.submit(s, it))
        self._halt_check(s)
        return out

    def _halt_check(self, s: Session) -> None:
        """Exit orders that cannot fill (halt / outage) -> critical incident with outstanding exposure."""
        now = self.ctx.now()
        for it in s.execute(select(OrderIntent).where(OrderIntent.purpose.in_(["EXIT", "REMEDIATION"]),
                                                      OrderIntent.state.in_(["SUBMITTED", "ACCEPTED", "PARTIALLY_FILLED",
                                                                             "SUBMISSION_UNCERTAIN"]))).scalars():
            age = (now - ensure_utc(it.submitted_at)).total_seconds() if it.submitted_at else 0
            asset = None
            try:
                asset = self.ctx.broker.get_asset(it.ticker)
            except Exception:  # noqa: BLE001
                pass
            if (asset is not None and not asset.tradable) or age > 600:
                pos = s.get(Position, it.position_id)
                raise_incident(s, severity="CRITICAL", component=self.component, dedupe_key=f"exit_blocked:{it.position_id}",
                               description=(f"exit for {it.ticker} not completed (tradable={getattr(asset, 'tradable', None)}, "
                                            f"order age {int(age)}s); outstanding qty {pos.quantity_open if pos else '?'}; "
                                            "position NOT marked closed; new entries blocked"),
                               affected=[it.position_id, it.order_intent_id], recovery=["recovery attempts continue each cycle"])
                enter_safe_mode(s, f"exit_blocked:{it.ticker}", f"exit for {it.ticker} cannot complete")
        for p in s.execute(select(Position).where(Position.status == "CLOSED")).scalars():
            clear_safe_mode_reason(s, f"exit_blocked:{p.ticker}") if not s.execute(
                select(Position).where(Position.ticker == p.ticker, Position.status != "CLOSED")).first() else None
        s.commit()

    # ------------------------------------------------------------ optional AI thesis review (spec 20 L3/L4)
    def thesis_review(self, s: Session) -> list[dict]:
        if ai_budget_exhausted(s, self.ctx):
            return [{"skipped": "AI budget reached; deterministic exits unaffected"}]
        out = []
        for p in s.execute(select(Position).where(Position.status.in_(("OPEN", "PARTIALLY_OPEN")))).scalars().all():
            entry = ensure_utc(p.entry_timestamp)
            if entry is None:
                continue
            new_rows = s.execute(select(EventEvidence, NewsArticle, FinancialEvent)
                                 .join(NewsArticle, NewsArticle.news_id == EventEvidence.news_id)
                                 .join(FinancialEvent, FinancialEvent.event_id == EventEvidence.event_id)
                                 .where(FinancialEvent.ticker == p.ticker, FinancialEvent.event_id != p.entry_event_id,
                                        FinancialEvent.verification_state == "VERIFIED",
                                        NewsArticle.published_at > entry)).all()
            if not new_rows:
                continue
            dec = s.get(DecisionProposal, p.opening_decision_id)
            res = run_llm_task(s, self.ctx, task="thesis", schema=ThesisCheck, opportunity_id=p.opportunity_id,
                               input_version=p.position_id, agent="THESIS_VALIDATOR",
                               payload={"original_rationale": dec.payload.get("decision_rationale"),
                                        "invalidation_conditions": dec.payload.get("thesis_invalidation_conditions"),
                                        "new_evidence": [{"evidence_id": e.evidence_id, "url": a.canonical_url,
                                                          "text": (a.headline + ". " + a.extracted_content)[:3000]}
                                                         for e, a, _ in new_rows[:5]]})
            if res.output is None:
                out.append({"position": p.position_id, "status": "AI_UNAVAILABLE"})
                continue
            known = {e.evidence_id for e, _, _ in new_rows}
            status = res.output.status
            if status == "THESIS_INVALIDATED" and not (set(res.output.evidence_ids) & known):
                status = "INSUFFICIENT_NEW_EVIDENCE"  # invalidation must be evidence-grounded
            if status != p.thesis_status:
                audit(s, component="thesis_validator", action="THESIS_STATUS", entity_type="POSITION",
                      entity_id=p.position_id, previous_state=p.thesis_status, new_state=status,
                      evidence=res.output.evidence_ids, details={"explanation": res.output.explanation})
                p.thesis_status = status
            out.append({"position": p.position_id, "status": status})
        s.commit()
        return out

    def check_flat(self, s: Session) -> None:
        now = self.ctx.now()
        session = session_on(s, now.astimezone(NY).date())
        if not session or now < session.close_utc - timedelta(minutes=5):
            return
        reason = "intraday_close_unconfirmed"
        try:
            positions = [p.ticker for p in self.ctx.broker.list_positions() if p.qty]
            orders = self.ctx.broker.list_open_orders()
            problem = f"Remaining positions {positions}, open orders {len(orders)}" if positions or orders else None
        except Exception:
            problem = "Broker could not verify a flat account"
        if problem:
            raise_incident(s, severity="CRITICAL", component=self.component, dedupe_key=reason, description=problem)
            enter_safe_mode(s, reason, problem)
        else:
            resolve_incident(s, reason, "Broker confirmed no open orders or positions")
            clear_safe_mode_reason(s, reason)
        s.commit()

    def run(self, s: Session) -> dict:
        now = self.ctx.now()
        session = session_on(s, now.astimezone(NY).date())
        closing = (self.ctx.mode == "PAPER" and session and
                   now >= session.close_utc - timedelta(minutes=self.ctx.settings.EXIT_BUFFER_MINUTES))
        # A slow market-data feed must not delay time-based sells.
        m = None if closing else self.monitor(s)
        actions = self.mandatory_scan(s)
        submitted = self.submit_exits(s)
        self.exe.sync_orders(s)
        if self.ctx.mode == "PAPER":
            self.check_flat(s)
        if m is None:
            m = {"positions": len(s.scalars(select(Position).where(Position.status.in_(LIVE))).all()), "stale": []}
        return {"monitor": m, "actions": actions, "submitted": submitted}
