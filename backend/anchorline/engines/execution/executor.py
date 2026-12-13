"""Alpaca paper execution engine, fill ledger and reconciliation (spec sections 18-19).

Critical rules implemented here:
* client_order_id is derived from the persistent order intent and is DB-unique.
* The intent is committed in state SUBMITTING *before* the broker call; a crash or timeout leaves
  a durable marker that recovery resolves by querying the broker with the same client_order_id.
* Never resubmit after an ambiguous result until the order's absence is established.
* Submitted/accepted != filled. Positions change only from confirmed fills (fill_id PK dedupe).
* Realised P&L uses FIFO lot matching. A completed trade = one fully closed position (unique).
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anchorline.core.resilience import ErrorClass, ProviderError
from anchorline.core.util import NY, ensure_utc, money, utcnow
from anchorline.database.audit import audit, emit, transition
from anchorline.database.models import (
    BrokerFill, BrokerOrder, CapitalReservation, CompletedTrade, DecisionProposal, ExecutionQualityStatistic,
    LotClosure, Opportunity, OrderIntent, Position, PositionLot, RiskCheck,
)
from anchorline.domain.policy import get_active_policy
from anchorline.domain.states import (
    ALPACA_STATUS_MAP, ORDER_TERMINAL, ORDER_TRANSITIONS, POSITION_TRANSITIONS, WORKFLOW_TRANSITIONS,
)
from anchorline.engines.reliability.ops import get_meta, raise_incident, record_usage, set_meta
from anchorline.engines.risk.engine import RiskEngine
from anchorline.scheduler import locks
from anchorline.scheduler.calendar import holding_deadline, session_index_of


def planned_holding_sessions(s: Session, pos: Position, policy_values: dict) -> int:
    """Holding period = min(policy maximum (<=3), the opening decision's proposed period)."""
    limit = int(policy_values["max_holding_sessions"])
    dec = s.get(DecisionProposal, pos.opening_decision_id) if pos.opening_decision_id else None
    try:
        proposed = int((dec.payload or {}).get("proposed_holding_period_sessions") or limit) if dec else limit
    except (TypeError, ValueError):
        proposed = limit
    return max(1, min(limit, proposed))


def client_order_id_for(intent_id: str) -> str:
    return "al-" + hashlib.sha256(intent_id.encode()).hexdigest()[:28]


class ExecutionEngine:
    component = "execution_engine"

    def __init__(self, ctx):
        self.ctx = ctx
        self.risk = RiskEngine(ctx)

    # ------------------------------------------------------------ helpers
    def _order_to(self, s: Session, it: OrderIntent, state: str, reason: str | None = None):
        if it.state == state:
            return
        transition(s, it, attr="state", new_state=state, table=ORDER_TRANSITIONS, entity_type="ORDER",
                   entity_id=it.order_intent_id, component=self.component, reason=reason,
                   policy_version_id=it.policy_version_id)

    def _pos_to(self, s: Session, p: Position, state: str, reason: str | None = None):
        if p.status == state:
            return
        transition(s, p, attr="status", new_state=state, table=POSITION_TRANSITIONS, entity_type="POSITION",
                   entity_id=p.position_id, component=self.component, reason=reason)

    def _opp_to(self, s: Session, opp: Opportunity | None, state: str, reason: str | None = None):
        if opp is None or opp.workflow_state == state:
            return
        transition(s, opp, attr="workflow_state", new_state=state, table=WORKFLOW_TRANSITIONS, entity_type="OPPORTUNITY",
                   entity_id=opp.opportunity_id, component=self.component, correlation_id=opp.correlation_id, reason=reason)

    def _release_reservation(self, s: Session, it: OrderIntent, reason: str, consumed: bool = False) -> None:
        r = s.execute(select(CapitalReservation).where(CapitalReservation.order_intent_id == it.order_intent_id,
                                                       CapitalReservation.status == "ACTIVE")).scalar_one_or_none()
        if r:
            r.status, r.released_at, r.release_reason = ("CONSUMED" if consumed else "RELEASED"), utcnow(), reason
            audit(s, component=self.component, action="RESERVATION_" + r.status, entity_type="RESERVATION",
                  entity_id=r.reservation_id, previous_state="ACTIVE", new_state=r.status, reason_code=reason[:64])

    # ------------------------------------------------------------ entry: risk -> intent (atomic under account lock)
    def approve_and_create_entry(self, s: Session, opp: Opportunity) -> OrderIntent | None:
        """Atomic risk validation + order-intent + capital reservation creation."""
        if opp.workflow_state != "OPPORTUNITY_SCORED":
            return None
        dec = s.get(DecisionProposal, opp.final_decision_id)
        with locks.held_lock(locks.ACCOUNT_EXECUTION_LOCK, ttl_seconds=60) as (owner, token):
            s.refresh(opp)
            if opp.workflow_state != "OPPORTUNITY_SCORED":
                return None
            self._opp_to(s, opp, "RISK_VALIDATING")
            res = self.risk.evaluate_entry(s, opp, dec, "PRE_TRADE")
            if not res.approved:
                opp.rejection_codes = res.codes
                self._opp_to(s, opp, "RISK_REJECTED", ",".join(res.codes)[:500])
                s.commit()
                return None
            if not locks.verify(locks.ACCOUNT_EXECUTION_LOCK, owner, token):
                s.rollback()
                raise locks.LockLost("account lock lost during risk validation")
            self._opp_to(s, opp, "RISK_APPROVED")
            pos = Position(ticker=opp.ticker, entry_event_id=opp.event_id, opening_decision_id=dec.decision_id,
                           opportunity_id=opp.opportunity_id, status="PENDING_ENTRY",
                           current_policy_version=res.policy_version_id,
                           thesis_status="THESIS_VALID")
            s.add(pos)
            s.flush()
            it = OrderIntent(client_order_id="pending", idempotency_key=f"ENTRY:{opp.opportunity_id}",
                             opportunity_id=opp.opportunity_id, decision_id=dec.decision_id, position_id=pos.position_id,
                             risk_check_id=res.risk_check_id, ticker=opp.ticker, side="buy", quantity=res.quantity,
                             order_type="limit", limit_price=res.limit_price, time_in_force="day", purpose="ENTRY",
                             state="INTENT_CREATED", policy_version_id=res.policy_version_id,
                             decision_price=D_or_none(opp.enriched_snapshot.get("market_snapshot", {}).get("last")))
            s.add(it)
            s.flush()
            it.client_order_id = client_order_id_for(it.order_intent_id)
            s.add(CapitalReservation(order_intent_id=it.order_intent_id, ticker=opp.ticker, amount=res.notional))
            self._order_to(s, it, "RISK_APPROVED")
            self._opp_to(s, opp, "ORDER_INTENT_CREATED")
            emit(s, event_type="ORDER_INTENT_CREATED", entity_id=it.order_intent_id, producer=self.component,
                 correlation_id=opp.correlation_id, payload={"ticker": it.ticker, "qty": it.quantity})
            s.commit()
            return it

    # ------------------------------------------------------------ submission
    def submit(self, s: Session, it: OrderIntent) -> str:
        if it.state not in ("RISK_APPROVED",):
            return it.state
        if it.purpose == "ENTRY":
            return self._submit_entry(s, it)
        return self._submit_exit(s, it)

    def _submit_entry(self, s: Session, it: OrderIntent) -> str:
        opp = s.get(Opportunity, it.opportunity_id)
        dec = s.get(DecisionProposal, it.decision_id)
        with locks.held_lock(locks.ACCOUNT_EXECUTION_LOCK, ttl_seconds=60) as (owner, token):
            s.refresh(it)
            if it.state != "RISK_APPROVED":
                return it.state
            now = self.ctx.now()
            pv = get_active_policy(s)
            rc = s.get(RiskCheck, it.risk_check_id)
            ok, why = RiskEngine.approval_valid(s, rc, now, pv.policy_version_id)
            # Final pre-order validation (layer 3) is always repeated immediately before submission.
            res = self.risk.evaluate_entry(s, opp, dec, "PRE_SUBMISSION", exclude_intent_id=it.order_intent_id,
                                           exclude_position_id=it.position_id)
            if not ok:
                rc.invalidated = True
            if not res.approved or res.quantity < it.quantity:
                if res.approved and res.quantity >= 1:
                    # conditions tightened (e.g. lower exposure limit): reduce rather than breach
                    it.quantity, it.limit_price = res.quantity, res.limit_price
                    r = s.execute(select(CapitalReservation).where(
                        CapitalReservation.order_intent_id == it.order_intent_id)).scalar_one()
                    r.amount = res.notional
                    audit(s, component=self.component, action="ORDER_SIZE_REDUCED", entity_type="ORDER",
                          entity_id=it.order_intent_id, reason_code=why or "REVALIDATION", details={"qty": res.quantity})
                else:
                    code = "POLICY_VERSION_STALE" if why == "POLICY_VERSION_STALE" and not res.approved else (
                        res.codes[0] if res.codes else (why or "REVALIDATION_FAILED"))
                    self._order_to(s, it, "CANCELED", code)
                    self._release_reservation(s, it, code)
                    pos = s.get(Position, it.position_id)
                    pos.exit_reason = "ENTRY_NOT_SUBMITTED:" + code
                    self._pos_to(s, pos, "CLOSED", code)
                    opp.rejection_codes = res.codes or [code]
                    self._opp_to(s, opp, "RISK_REJECTED" if code != "POLICY_VERSION_STALE" else "POLICY_VERSION_STALE", code)
                    s.commit()
                    return it.state
            it.risk_check_id = res.risk_check_id
            it.policy_version_id = res.policy_version_id
            it.submission_quote = res.reference_price
            self._opp_to(s, opp, "PRE_EXECUTION_VALIDATED")
            if not locks.verify(locks.ACCOUNT_EXECUTION_LOCK, owner, token):
                s.rollback()
                raise locks.LockLost("account lock lost before submission")
            return self._send(s, it, opp)

    def _send(self, s: Session, it: OrderIntent, opp: Opportunity | None) -> str:
        self._order_to(s, it, "SUBMITTING")
        it.submit_attempts += 1
        it.submitted_at = self.ctx.now()
        s.commit()  # durable marker BEFORE the external call
        try:
            info = self.ctx.broker.submit_order(client_order_id=it.client_order_id, ticker=it.ticker, side=it.side,
                                                qty=it.quantity, order_type=it.order_type,
                                                time_in_force=it.time_in_force, limit_price=it.limit_price)
            record_usage(s, provider=self.ctx.broker.name, mode=self.ctx.mode, category="broker", request_type="submit_order")
        except ProviderError as exc:
            if exc.retryable:
                self._order_to(s, it, "SUBMISSION_UNCERTAIN", str(exc)[:200])
                it.last_error = str(exc)[:500]
                if opp is not None:
                    self._opp_to(s, opp, "SUBMISSION_UNCERTAIN")
                s.commit()
                return self.reconcile_uncertain(s, it)
            self._order_to(s, it, "REJECTED", exc.error_class.value)
            it.last_error = str(exc)[:500]
            self._after_rejection(s, it, opp, exc.error_class.value)
            s.commit()
            return it.state
        self._record_broker_order(s, it, info)
        if opp is not None and opp.workflow_state in ("PRE_EXECUTION_VALIDATED", "SUBMISSION_UNCERTAIN"):
            self._opp_to(s, opp, "ORDER_SUBMITTED" if it.state != "REJECTED" else "ORDER_REJECTED")
        s.commit()
        self.sync_fills(s)
        return it.state

    def _after_rejection(self, s: Session, it: OrderIntent, opp: Opportunity | None, code: str) -> None:
        self._release_reservation(s, it, f"ORDER_REJECTED:{code}")
        self._exec_quality(s, it, rejected=True)
        if it.purpose == "ENTRY":
            pos = s.get(Position, it.position_id)
            if pos and pos.quantity_open == 0 and pos.status == "PENDING_ENTRY":
                pos.exit_reason = "ENTRY_REJECTED"
                self._pos_to(s, pos, "CLOSED", "ENTRY_REJECTED")
            if opp is not None:
                self._opp_to(s, opp, "ORDER_REJECTED", code)
        else:
            pos = s.get(Position, it.position_id)
            if pos and pos.status == "PENDING_EXIT":
                self._pos_to(s, pos, "EXIT_REQUIRED", "EXIT_ORDER_REJECTED")
            o = s.get(Opportunity, pos.opportunity_id) if pos and pos.opportunity_id else None
            if o is not None and o.workflow_state == "EXIT_ORDER_SUBMITTED":
                self._opp_to(s, o, "EXIT_RETRY_REQUIRED", code)
            raise_incident(s, severity="HIGH", component=self.component, dedupe_key=f"exit_rejected:{it.position_id}",
                           description=f"exit order for {it.ticker} rejected ({code}); retry scheduled",
                           affected=[it.position_id])

    def _record_broker_order(self, s: Session, it: OrderIntent, info) -> None:
        bo = s.get(BrokerOrder, info.broker_order_id)
        if bo is None:
            bo = BrokerOrder(broker_order_id=info.broker_order_id, order_intent_id=it.order_intent_id,
                             client_order_id=info.client_order_id, ticker=info.ticker, side=info.side, qty=info.qty,
                             status=info.status, submitted_at=info.submitted_at, raw=_safe_raw(info.raw))
            s.add(bo)
        bo.filled_qty, bo.filled_avg_price, bo.status, bo.updated_at = info.filled_qty, info.filled_avg_price, info.status, utcnow()
        target = ALPACA_STATUS_MAP.get(info.status, "RECONCILIATION_REQUIRED")
        # Our ledger state for fills is driven by confirmed fill records, so cap at broker status but
        # never mark FILLED before fill records exist (handled in sync_fills).
        if target in ("FILLED", "PARTIALLY_FILLED"):
            target = "ACCEPTED" if it.state in ("SUBMITTING", "SUBMISSION_UNCERTAIN", "SUBMITTED") else it.state
        if it.state in ("SUBMITTING", "SUBMISSION_UNCERTAIN") and target not in ("REJECTED",):
            self._order_to(s, it, "SUBMITTED")
        if target not in (it.state,) and target in ORDER_TRANSITIONS.get(it.state, set()):
            self._order_to(s, it, target)
        if it.state == "REJECTED":
            opp = s.get(Opportunity, it.opportunity_id) if it.opportunity_id else None
            self._after_rejection(s, it, opp, "BROKER_REJECTED")
        s.flush()

    # ------------------------------------------------------------ ambiguous submission recovery
    def reconcile_uncertain(self, s: Session, it: OrderIntent) -> str:
        """Query the broker by client_order_id; only return to RISK_APPROVED (eligible to resubmit with
        the same client_order_id) when absence is established by two consecutive lookups."""
        try:
            info = self.ctx.broker.get_order_by_client_id(it.client_order_id)
            if info is None:
                info = self.ctx.broker.get_order_by_client_id(it.client_order_id)
        except Exception as exc:  # noqa: BLE001 - stays uncertain; retried by reconciliation job
            it.last_error = f"lookup failed: {str(exc)[:300]}"
            s.commit()
            return it.state
        opp = s.get(Opportunity, it.opportunity_id) if it.opportunity_id else None
        if info is not None:
            self._record_broker_order(s, it, info)
            if opp is not None and opp.workflow_state == "SUBMISSION_UNCERTAIN":
                self._opp_to(s, opp, "ORDER_SUBMITTED" if it.state != "REJECTED" else "ORDER_REJECTED")
            audit(s, component=self.component, action="UNCERTAIN_SUBMISSION_RESOLVED", entity_type="ORDER",
                  entity_id=it.order_intent_id, new_state=it.state, details={"broker_order_id": info.broker_order_id})
            s.commit()
            self.sync_fills(s)
            return it.state
        audit(s, component=self.component, action="UNCERTAIN_SUBMISSION_ABSENT", entity_type="ORDER",
              entity_id=it.order_intent_id, new_state="RISK_APPROVED",
              details={"note": "absence confirmed by two broker lookups; eligible for revalidated resubmission"})
        self._order_to(s, it, "RISK_APPROVED", "BROKER_CONFIRMED_ABSENT")
        if opp is not None and opp.workflow_state == "SUBMISSION_UNCERTAIN":
            self._opp_to(s, opp, "PRE_EXECUTION_VALIDATED", "BROKER_CONFIRMED_ABSENT")
        s.commit()
        return it.state

    # ------------------------------------------------------------ fills & ledger
    def sync_orders(self, s: Session) -> None:
        active = s.execute(select(OrderIntent).where(OrderIntent.state.in_(
            ["SUBMITTED", "ACCEPTED", "PARTIALLY_FILLED", "CANCEL_REQUESTED", "RECONCILIATION_REQUIRED",
             "SUBMISSION_UNCERTAIN", "SUBMITTING"]))).scalars().all()
        for it in active:
            if it.state in ("SUBMISSION_UNCERTAIN", "SUBMITTING"):
                if it.state == "SUBMITTING":
                    self._order_to(s, it, "SUBMISSION_UNCERTAIN", "RECOVERED_AFTER_CRASH")
                    s.commit()
                self.reconcile_uncertain(s, it)
                continue
            try:
                info = self.ctx.broker.get_order_by_client_id(it.client_order_id)
            except Exception as exc:  # noqa: BLE001
                it.last_error = str(exc)[:300]
                continue
            if info is None:
                self._order_to(s, it, "RECONCILIATION_REQUIRED", "BROKER_ORDER_NOT_FOUND")
                raise_incident(s, severity="HIGH", component=self.component, dedupe_key=f"order_missing:{it.order_intent_id}",
                               description=f"broker has no order for {it.client_order_id}", affected=[it.order_intent_id])
                continue
            self._record_broker_order(s, it, info)
        s.commit()
        self.sync_fills(s)

    def sync_fills(self, s: Session) -> int:
        cursor = get_meta(s, "fill_cursor")
        since = ensure_utc(datetime.fromisoformat(cursor)) - timedelta(minutes=5) if cursor else self.ctx.now() - timedelta(days=7)
        try:
            fills = self.ctx.broker.fills_since(since)
        except Exception as exc:  # noqa: BLE001
            raise_incident(s, severity="MEDIUM", component=self.component, dedupe_key="fill_sync_failure",
                           description=f"fill sync failed: {str(exc)[:200]}")
            s.commit()
            return 0
        n = 0
        for f in sorted(fills, key=lambda x: ensure_utc(x.executed_at)):
            n += self.apply_fill(s, f)
        set_meta(s, "fill_cursor", max([ensure_utc(f.executed_at) for f in fills], default=since + timedelta(minutes=5)).isoformat())
        self._finalize_orders(s)
        s.commit()
        return n

    def apply_fill(self, s: Session, f) -> int:
        """Idempotent: a fill_id already in the ledger is ignored (duplicate / out-of-order delivery)."""
        if s.get(BrokerFill, f.fill_id) is not None:
            return 0
        bo = s.get(BrokerOrder, f.broker_order_id)
        if bo is None:
            info_it = s.execute(select(OrderIntent).where(OrderIntent.ticker == f.ticker)).scalars().all()
            raise_incident(s, severity="HIGH", component=self.component, dedupe_key=f"unknown_fill:{f.fill_id}",
                           description=f"fill {f.fill_id} for unknown broker order {f.broker_order_id}",
                           affected=[i.order_intent_id for i in info_it][:5])
            return 0
        it = s.get(OrderIntent, bo.order_intent_id)
        try:
            with s.begin_nested():
                s.add(BrokerFill(fill_id=f.fill_id, broker_order_id=f.broker_order_id, order_intent_id=it.order_intent_id,
                                 ticker=f.ticker, side=f.side, qty=f.qty, price=f.price, executed_at=f.executed_at,
                                 raw=_safe_raw(f.raw)))
        except IntegrityError:
            return 0
        pos = s.get(Position, it.position_id)
        if f.side == "buy":
            self._apply_entry_fill(s, pos, it, f)
        else:
            self._apply_exit_fill(s, pos, it, f)
        audit(s, component=self.component, action="FILL_RECORDED", entity_type="FILL", entity_id=f.fill_id[:64],
              correlation_id=it.opportunity_id, new_state=f.side, details={"qty": f.qty, "price": f.price,
                                                                           "order_intent_id": it.order_intent_id})
        s.flush()
        return 1

    def _apply_entry_fill(self, s: Session, pos: Position, it: OrderIntent, f) -> None:
        s.add(PositionLot(position_id=pos.position_id, fill_id=f.fill_id, quantity_original=f.qty,
                          quantity_remaining=f.qty, price=f.price, opened_at=f.executed_at))
        prev_q = pos.quantity_open
        pos.quantity_open = prev_q + f.qty
        pos.quantity_opened_total = pos.quantity_opened_total + f.qty
        pos.average_entry_price = ((pos.average_entry_price or Decimal("0")) * prev_q + f.price * f.qty) / pos.quantity_open
        if pos.entry_timestamp is None:
            pos.entry_timestamp = f.executed_at
            sess = session_index_of(s, ensure_utc(f.executed_at))
            pos.entry_session = sess.day if sess else None
            pv = get_active_policy(s)
            dl = holding_deadline(s, ensure_utc(f.executed_at), planned_holding_sessions(s, pos, pv.values),
                                  self.ctx.settings.EXIT_BUFFER_MINUTES)
            if dl:
                pos.mandatory_exit_session, pos.exit_deadline_at = dl[0], dl[1]
        self._pos_to(s, pos, "PARTIALLY_OPEN" if pos.status == "PENDING_ENTRY" else pos.status)
        opp = s.get(Opportunity, it.opportunity_id) if it.opportunity_id else None
        if opp is not None and opp.workflow_state in ("ORDER_SUBMITTED", "SUBMISSION_UNCERTAIN", "RECONCILIATION_REQUIRED"):
            self._opp_to(s, opp, "FILL_CONFIRMED")

    def _apply_exit_fill(self, s: Session, pos: Position, it: OrderIntent, f) -> None:
        remaining = f.qty
        lots = s.execute(select(PositionLot).where(PositionLot.position_id == pos.position_id,
                                                   PositionLot.quantity_remaining > 0)
                         .order_by(PositionLot.opened_at, PositionLot.lot_id)).scalars().all()
        realized = Decimal("0")
        for lot in lots:  # FIFO
            if remaining <= 0:
                break
            q = min(lot.quantity_remaining, remaining)
            pnl = (f.price - lot.price) * q
            s.add(LotClosure(lot_id=lot.lot_id, closing_fill_id=f.fill_id, quantity=q, open_price=lot.price,
                             close_price=f.price, realized_pnl=money(pnl)))
            lot.quantity_remaining -= q
            remaining -= q
            realized += pnl
        if remaining > 0:
            raise_incident(s, severity="CRITICAL", component=self.component, dedupe_key=f"oversell:{pos.position_id}",
                           description=f"sell fill exceeds open lots for {pos.ticker}", affected=[pos.position_id])
        pos.realized_pnl = money(pos.realized_pnl + realized)
        pos.quantity_open = pos.quantity_open - (f.qty - remaining)
        if pos.quantity_open <= 0:
            pos.quantity_open = Decimal("0")
            pos.closed_at = f.executed_at
            self._pos_to(s, pos, "CLOSED", pos.exit_reason)
            self._complete_trade(s, pos)
        else:
            self._pos_to(s, pos, "PARTIALLY_CLOSED")

    def _complete_trade(self, s: Session, pos: Position) -> None:
        if pos.quantity_opened_total <= 0:
            return  # never opened: not a trade
        closes = s.execute(select(LotClosure).join(PositionLot, PositionLot.lot_id == LotClosure.lot_id)
                           .where(PositionLot.position_id == pos.position_id)).scalars().all()
        qty = sum((c.quantity for c in closes), Decimal("0"))
        exit_px = sum((c.close_price * c.quantity for c in closes), Decimal("0")) / qty
        cost = sum((c.open_price * c.quantity for c in closes), Decimal("0"))
        realized = sum((c.realized_pnl for c in closes), Decimal("0"))
        from anchorline.scheduler.calendar import sessions

        held = len(sessions(s, pos.entry_session, ensure_utc(pos.closed_at).astimezone(NY).date())) if pos.entry_session else 0
        try:
            with s.begin_nested():
                t = CompletedTrade(position_id=pos.position_id, ticker=pos.ticker, entry_event_id=pos.entry_event_id,
                                   opening_decision_id=pos.opening_decision_id, quantity=qty,
                                   avg_entry_price=money(cost / qty), avg_exit_price=money(exit_px),
                                   realized_pnl=money(realized), realized_return=(realized / cost).quantize(Decimal("0.000001")),
                                   entry_at=pos.entry_timestamp, exit_at=pos.closed_at, holding_sessions=held,
                                   exit_reason=pos.exit_reason or "UNSPECIFIED")
                s.add(t)
        except IntegrityError:
            return  # already counted: a round trip is never counted twice
        emit(s, event_type="TRADE_COMPLETED", entity_id=t.trade_id, producer=self.component,
             payload={"position_id": pos.position_id, "realized_pnl": t.realized_pnl})
        audit(s, component=self.component, action="TRADE_COMPLETED", entity_type="TRADE", entity_id=t.trade_id,
              new_state="COMPLETED", details={"ticker": t.ticker, "pnl": t.realized_pnl, "return": t.realized_return,
                                              "exit_reason": t.exit_reason})
        opp = s.get(Opportunity, pos.opportunity_id) if pos.opportunity_id else None
        if opp is not None:
            for st in ("EXIT_FILL_CONFIRMED", "TRADE_COMPLETED"):
                if st in WORKFLOW_TRANSITIONS.get(opp.workflow_state, set()):
                    self._opp_to(s, opp, st)

    def _finalize_orders(self, s: Session) -> None:
        """Move intents to FILLED / terminal states from broker status + confirmed fills; settle reservations."""
        for it in s.execute(select(OrderIntent).where(OrderIntent.state.in_(
                ["SUBMITTED", "ACCEPTED", "PARTIALLY_FILLED", "CANCEL_REQUESTED", "RECONCILIATION_REQUIRED"]))).scalars():
            bo = s.execute(select(BrokerOrder).where(BrokerOrder.order_intent_id == it.order_intent_id)).scalar_one_or_none()
            if bo is None:
                continue
            filled = s.execute(select(func.coalesce(func.sum(BrokerFill.qty), 0)).where(
                BrokerFill.order_intent_id == it.order_intent_id)).scalar()
            filled = Decimal(str(filled))
            broker_state = ALPACA_STATUS_MAP.get(bo.status, "RECONCILIATION_REQUIRED")
            if filled >= it.quantity:
                new = "FILLED"
            elif broker_state in ("CANCELED", "EXPIRED", "REJECTED"):
                new = broker_state
            elif filled > 0:
                new = "PARTIALLY_FILLED"
            else:
                continue
            if new == "PARTIALLY_FILLED" and it.state == "PARTIALLY_FILLED":
                continue
            if new in ORDER_TRANSITIONS.get(it.state, set()):
                self._order_to(s, it, new)
            if it.state in ORDER_TERMINAL:
                self._release_reservation(s, it, f"ORDER_{it.state}", consumed=filled > 0)
                self._exec_quality(s, it)
                pos = s.get(Position, it.position_id)
                if it.purpose == "ENTRY" and pos is not None:
                    if pos.quantity_open > 0 and pos.status in ("PENDING_ENTRY", "PARTIALLY_OPEN"):
                        self._pos_to(s, pos, "OPEN")
                        opp = s.get(Opportunity, it.opportunity_id) if it.opportunity_id else None
                        if opp is not None and opp.workflow_state == "FILL_CONFIRMED":
                            self._opp_to(s, opp, "POSITION_OPEN")
                            self._opp_to(s, opp, "POSITION_MONITORING")
                    elif pos.quantity_open == 0 and pos.status == "PENDING_ENTRY":
                        pos.exit_reason = f"ENTRY_{it.state}_UNFILLED"
                        self._pos_to(s, pos, "CLOSED", pos.exit_reason)
                elif it.purpose == "EXIT" and pos is not None and pos.status in ("PENDING_EXIT", "PARTIALLY_CLOSED") \
                        and pos.quantity_open > 0:
                    self._pos_to(s, pos, "EXIT_REQUIRED", f"EXIT_ORDER_{it.state}_WITH_REMAINDER")
                    o = s.get(Opportunity, pos.opportunity_id) if pos.opportunity_id else None
                    if o is not None and o.workflow_state == "EXIT_ORDER_SUBMITTED":
                        self._opp_to(s, o, "EXIT_RETRY_REQUIRED", f"EXIT_{it.state}")

    def _exec_quality(self, s: Session, it: OrderIntent, rejected: bool = False) -> None:
        if s.execute(select(ExecutionQualityStatistic.stat_id).where(
                ExecutionQualityStatistic.order_intent_id == it.order_intent_id)).first():
            return
        fills = s.execute(select(BrokerFill).where(BrokerFill.order_intent_id == it.order_intent_id)).scalars().all()
        qty = sum((f.qty for f in fills), Decimal("0"))
        avg = (sum((f.price * f.qty for f in fills), Decimal("0")) / qty) if qty else None
        ref = it.submission_quote or it.decision_price
        slip = None
        if avg is not None and ref:
            sign = 1 if it.side == "buy" else -1
            slip = ((avg - ref) / ref * 10000 * sign).quantize(Decimal("0.01"))
        lat = None
        if fills and it.submitted_at:
            lat = int((ensure_utc(min(f.executed_at for f in fills)) - ensure_utc(it.submitted_at)).total_seconds() * 1000)
        s.add(ExecutionQualityStatistic(order_intent_id=it.order_intent_id, ticker=it.ticker, side=it.side,
                                        decision_price=it.decision_price, submission_quote=it.submission_quote,
                                        fill_price=avg, slippage_bps=slip, latency_ms=lat,
                                        partial_fill=0 < qty < it.quantity, rejected=rejected))

    # ------------------------------------------------------------ exits (no AI dependency)
    def create_exit(self, s: Session, pos: Position, reason: str, priority: int, qty: Decimal | None = None,
                    purpose: str = "EXIT") -> OrderIntent | None:
        if pos.quantity_open <= 0:
            return None
        open_exit = s.execute(select(OrderIntent).where(OrderIntent.position_id == pos.position_id,
                                                        OrderIntent.purpose.in_(["EXIT", "REMEDIATION"]),
                                                        OrderIntent.state.notin_(list(ORDER_TERMINAL)))).scalars().first()
        if open_exit is not None:
            return None
        n = s.execute(select(func.count()).select_from(OrderIntent).where(
            OrderIntent.position_id == pos.position_id, OrderIntent.purpose.in_(["EXIT", "REMEDIATION"]))).scalar()
        qty = min(qty or pos.quantity_open, pos.quantity_open)
        pv = get_active_policy(s)
        it = OrderIntent(client_order_id="pending", idempotency_key=f"{purpose}:{pos.position_id}:{n + 1}",
                         opportunity_id=pos.opportunity_id, decision_id=pos.opening_decision_id, position_id=pos.position_id,
                         ticker=pos.ticker, side="sell", quantity=qty, order_type="market", time_in_force="day",
                         purpose=purpose, exit_reason=reason, exit_priority=priority, state="INTENT_CREATED",
                         policy_version_id=pv.policy_version_id, decision_price=pos.latest_price)
        s.add(it)
        s.flush()
        it.client_order_id = client_order_id_for(it.order_intent_id)
        self._order_to(s, it, "RISK_APPROVED", f"EXIT:{reason}")  # exits reduce risk; no entry checks apply
        if purpose == "EXIT":
            pos.exit_reason = reason
        if purpose == "EXIT" and pos.status in ("OPEN", "PARTIALLY_OPEN", "PARTIALLY_CLOSED", "RECONCILIATION_REQUIRED"):
            self._pos_to(s, pos, "EXIT_REQUIRED", reason)
        opp = s.get(Opportunity, pos.opportunity_id) if pos.opportunity_id else None
        if purpose == "EXIT" and opp is not None and opp.workflow_state in ("POSITION_MONITORING", "EXIT_RETRY_REQUIRED"):
            self._opp_to(s, opp, "EXIT_REQUIRED")
        audit(s, component="exit_engine", action="EXIT_INTENT_CREATED", entity_type="POSITION", entity_id=pos.position_id,
              new_state="EXIT_REQUIRED", reason_code=reason, details={"qty": qty, "priority": priority, "purpose": purpose})
        s.commit()
        return it

    def _submit_exit(self, s: Session, it: OrderIntent) -> str:
        with locks.held_lock(locks.ACCOUNT_EXECUTION_LOCK, ttl_seconds=60):
            s.refresh(it)
            if it.state != "RISK_APPROVED":
                return it.state
            pos = s.get(Position, it.position_id)
            try:
                broker_pos = {p.ticker: p for p in self.ctx.broker.list_positions()}
            except Exception as exc:  # noqa: BLE001
                it.last_error = str(exc)[:300]
                s.commit()
                return it.state
            held = broker_pos.get(it.ticker).qty if it.ticker in broker_pos else Decimal("0")
            if held < it.quantity:  # never sell more than the broker shows (no accidental short)
                it.quantity = held
                if held <= 0:
                    self._order_to(s, it, "CANCELED", "NO_BROKER_POSITION")
                    self._pos_to(s, pos, "RECONCILIATION_REQUIRED", "BROKER_SHOWS_NO_SHARES")
                    s.commit()
                    return it.state
            if pos.status == "EXIT_REQUIRED":
                self._pos_to(s, pos, "PENDING_EXIT")
            opp = s.get(Opportunity, pos.opportunity_id) if pos.opportunity_id else None
            if opp is not None and opp.workflow_state == "EXIT_REQUIRED" and it.purpose == "EXIT":
                self._opp_to(s, opp, "EXIT_ORDER_SUBMITTED")
            state = self._send(s, it, None)
            s.commit()
            return state

    def cancel_open_entry_orders(self, s: Session, reason: str, ticker: str | None = None) -> list[str]:
        """Policy synchronisation: request cancellation of incompatible pending entries (not assumed done)."""
        out = []
        q = select(OrderIntent).where(OrderIntent.purpose == "ENTRY", OrderIntent.state.in_(
            ["RISK_APPROVED", "SUBMITTED", "ACCEPTED", "PARTIALLY_FILLED"]))
        if ticker:
            q = q.where(OrderIntent.ticker == ticker)
        for it in s.execute(q).scalars().all():
            if it.state == "RISK_APPROVED":
                self._order_to(s, it, "CANCELED", reason)
                self._release_reservation(s, it, reason)
                pos = s.get(Position, it.position_id)
                if pos and pos.status == "PENDING_ENTRY":
                    pos.exit_reason = "ENTRY_CANCELED:" + reason
                    self._pos_to(s, pos, "CLOSED", reason)
            else:
                bo = s.execute(select(BrokerOrder).where(BrokerOrder.order_intent_id == it.order_intent_id)).scalar_one_or_none()
                if bo:
                    try:
                        self.ctx.broker.cancel_order(bo.broker_order_id)
                        self._order_to(s, it, "CANCEL_REQUESTED", reason)
                    except Exception as exc:  # noqa: BLE001
                        it.last_error = f"cancel failed: {str(exc)[:200]}"
            out.append(it.order_intent_id)
        s.commit()
        return out

    # ------------------------------------------------------------ reconciliation (layer 7)
    def reconcile(self, s: Session) -> dict:
        """Compare broker positions/cash/orders with the internal ledger; broker is authoritative."""
        self.sync_orders(s)
        try:
            bpos = {p.ticker: p for p in self.ctx.broker.list_positions()}
            acct = self.ctx.broker.get_account()
        except Exception as exc:  # noqa: BLE001
            raise_incident(s, severity="HIGH", component="reconciliation", dedupe_key="reconcile_broker_unavailable",
                           description=f"broker unavailable for reconciliation: {str(exc)[:200]}")
            s.commit()
            return {"ok": False, "error": str(exc)[:200]}
        local: dict[str, Decimal] = {}
        for p in s.execute(select(Position).where(Position.status != "CLOSED")).scalars():
            local[p.ticker] = local.get(p.ticker, Decimal("0")) + p.quantity_open
        diffs = []
        for t in set(local) | set(bpos):
            b = bpos[t].qty if t in bpos else Decimal("0")
            if b != local.get(t, Decimal("0")):
                diffs.append({"ticker": t, "broker_qty": b, "local_qty": local.get(t, Decimal("0"))})
        from anchorline.engines.reliability.ops import clear_safe_mode_reason, enter_safe_mode

        for p in s.execute(select(Position).where(Position.status != "CLOSED")).scalars():
            bad = any(d["ticker"] == p.ticker for d in diffs)
            p.reconciliation_status = "MISMATCH" if bad else "RECONCILED"
        if diffs:
            enter_safe_mode(s, "reconciliation_mismatch", f"broker/ledger position mismatch: {diffs}")
            audit(s, component="reconciliation", action="RECONCILIATION_MISMATCH", entity_type="SYSTEM",
                  entity_id="reconciliation", success=False, reason_code="POSITION_MISMATCH", details={"diffs": diffs})
        else:
            clear_safe_mode_reason(s, "reconciliation_mismatch")
        s.commit()
        return {"ok": not diffs, "diffs": diffs, "cash": acct.cash, "equity": acct.equity}


def D_or_none(v):
    from anchorline.core.util import D

    return D(v) if v not in (None, "") else None


def _safe_raw(raw: dict) -> dict:
    from anchorline.database.audit import jsonable

    return jsonable({k: v for k, v in (raw or {}).items() if "secret" not in k.lower() and "key" not in k.lower()})
