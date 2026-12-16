"""Outcome evaluation (spec 22) and the four validated feedback loops (spec 23).

No LLM fine-tuning. Updates are bounded shrinkage steps (<= 2 points on a 0-100 scale per
evaluation, scaled by each source's share of the event), use effective sample counts, never
count syndicated copies, and are idempotent through ``learning_applications`` uniqueness.
Learning can never touch protected policy (exposure, cash, paper-only, evidence, holding).
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anchorline.core.util import D, NY, ensure_utc
from anchorline.database.audit import audit, emit, transition
from anchorline.database.models import (
    CompletedTrade, DecisionLearningCase, DecisionProposal, EventEvidence, EventPerformanceStatistic,
    ExecutionQualityStatistic, FinancialEvent, LearningApplication, NewsSource, Opportunity, OrderIntent,
    SourceLearningUpdate, TradeEvaluation,
)
from anchorline.domain.states import WORKFLOW_TRANSITIONS
from anchorline.engines.enrichment.enricher import benchmark_ticker
from anchorline.engines.reliability.ops import get_meta, set_meta

MAX_STEP = Decimal("2")
PRIOR_STRENGTH = Decimal("10")  # pseudo-observations behind the prior
PROTECTED = {"max_stock_exposure_pct", "min_cash_reserve_usd", "paper_trading_only", "verified_news_required",
             "max_holding_sessions"}
EXECUTION_SETTING_BOUNDS = {"limit_slippage": (Decimal("0.002"), Decimal("0.010"))}


def bounded_update(current: Decimal, target: Decimal, samples: Decimal, weight: Decimal) -> Decimal:
    """Shrinkage step toward the observation, damped by evidence count, capped at MAX_STEP*weight."""
    raw = (target - current) * weight / (samples + weight + PRIOR_STRENGTH)
    cap = MAX_STEP * weight
    step = max(-cap, min(cap, raw))
    return max(Decimal("0"), min(Decimal("100"), (current + step).quantize(Decimal("0.0001"))))


class LearningEngine:
    component = "learning_engine"

    def __init__(self, ctx):
        self.ctx = ctx

    # ------------------------------------------------------------ evaluation
    def evaluate(self, s: Session, trade: CompletedTrade) -> TradeEvaluation:
        existing = s.execute(select(TradeEvaluation).where(TradeEvaluation.trade_id == trade.trade_id)).scalar_one_or_none()
        if existing:
            return existing
        dec = s.get(DecisionProposal, trade.opening_decision_id)
        unavailable: list[str] = []
        metrics: dict = {"realized_return": str(trade.realized_return), "realized_pnl": str(trade.realized_pnl),
                         "holding_sessions": trade.holding_sessions,
                         "holding_hours": round((ensure_utc(trade.exit_at) - ensure_utc(trade.entry_at)).total_seconds() / 3600, 2)}
        hyp = (dec.payload or {}).get("directional_hypothesis") if dec else None
        direction = None
        if hyp in ("UP", "DOWN"):
            direction = (trade.realized_return > 0) if hyp == "UP" else (trade.realized_return < 0)
        metrics["directional_accuracy"] = direction
        bench = self._benchmark_return(trade)
        if bench is None:
            unavailable.append("benchmark_relative_return")
        else:
            metrics["benchmark_return"] = str(bench)
            metrics["benchmark_relative_return"] = str((trade.realized_return - bench).quantize(Decimal("0.000001")))
        exc = self._excursions(trade)
        if exc is None:
            unavailable += ["maximum_favourable_excursion", "maximum_adverse_excursion"]
        else:
            metrics.update(exc)
        intents = s.execute(select(OrderIntent).where(OrderIntent.position_id == trade.position_id)).scalars().all()
        eq = {i.purpose: s.execute(select(ExecutionQualityStatistic).where(
            ExecutionQualityStatistic.order_intent_id == i.order_intent_id)).scalar_one_or_none() for i in intents}
        for side, key in (("ENTRY", "expected_entry_vs_actual_fill_bps"), ("EXIT", "expected_exit_vs_actual_fill_bps")):
            st = eq.get(side)
            if st is None or st.slippage_bps is None:
                unavailable.append(key)
            else:
                metrics[key] = str(st.slippage_bps)
        # error classification — evidence-based only; no causal story without support
        ev_invalid = s.execute(select(func.count()).select_from(EventEvidence).where(
            EventEvidence.event_id == trade.entry_event_id, EventEvidence.valid.is_(False))).scalar()
        entry_slip = D(metrics.get("expected_entry_vs_actual_fill_bps", "0"))
        if ev_invalid:
            cat = "FACTUAL_SOURCE_ERROR"
        elif direction is None:
            cat = "INSUFFICIENT_DATA"
        elif direction:
            cat = "NO_MATERIAL_ERROR_IDENTIFIED"
        elif entry_slip > 50:
            cat = "LATE_ENTRY"
        elif bench is not None and bench < Decimal("-0.01") and trade.realized_return >= bench:
            cat = "BROADER_MARKET_MOVEMENT"
        elif trade.exit_reason == "MANDATORY_HOLDING_DEADLINE" and exc and D(exc["maximum_favourable_excursion"]) > 0:
            cat = "EXIT_TIMING_ISSUE"
        else:
            cat = "UNEXPLAINED_OUTCOME"
        ev = TradeEvaluation(trade_id=trade.trade_id, metrics=metrics, unavailable_metrics=unavailable,
                             directional_accuracy=direction, error_category=cat,
                             notes="Original decision record is immutable; this evaluation does not rewrite it. "
                                   "A profitable trade does not prove the reasoning; a loss does not prove the source wrong.")
        s.add(ev)
        s.flush()
        audit(s, component=self.component, action="TRADE_EVALUATED", entity_type="TRADE", entity_id=trade.trade_id,
              new_state=cat, details={"metrics": metrics, "unavailable": unavailable})
        self._advance(s, trade, "OUTCOME_EVALUATED")
        return ev

    def _benchmark_return(self, trade: CompletedTrade) -> Decimal | None:
        try:
            entry_day = ensure_utc(trade.entry_at).astimezone(NY).date()
            exit_day = ensure_utc(trade.exit_at).astimezone(NY).date()
            bars = self.ctx.market_data.daily_bars(benchmark_ticker(self.ctx.mode), entry_day - timedelta(days=7), exit_day)
            before = [b for b in bars if b.day < entry_day]
            at_exit = [b for b in bars if b.day == exit_day]
            if not before or not at_exit:
                return None
            return (at_exit[-1].close / before[-1].close - 1).quantize(Decimal("0.000001"))
        except Exception:  # noqa: BLE001
            return None

    def _excursions(self, trade: CompletedTrade) -> dict | None:
        try:
            bars = self.ctx.market_data.intraday_bars(trade.ticker, ensure_utc(trade.entry_at), ensure_utc(trade.exit_at))
        except Exception:  # noqa: BLE001
            return None
        if not bars:
            return None
        hi, lo = max(b.high for b in bars), min(b.low for b in bars)
        return {"maximum_favourable_excursion": str(((hi / trade.avg_entry_price) - 1).quantize(Decimal("0.000001"))),
                "maximum_adverse_excursion": str(((lo / trade.avg_entry_price) - 1).quantize(Decimal("0.000001")))}

    def _advance(self, s: Session, trade: CompletedTrade, state: str) -> None:
        dec = s.get(DecisionProposal, trade.opening_decision_id)
        opp = s.get(Opportunity, dec.opportunity_id) if dec else None
        if opp is not None and state in WORKFLOW_TRANSITIONS.get(opp.workflow_state, set()):
            transition(s, opp, attr="workflow_state", new_state=state, table=WORKFLOW_TRANSITIONS, entity_type="OPPORTUNITY",
                       entity_id=opp.opportunity_id, component=self.component, correlation_id=opp.correlation_id)

    # ------------------------------------------------------------ validator
    def validate(self, s: Session, trade: CompletedTrade, ev: TradeEvaluation) -> list[str]:
        problems = []
        if s.get(CompletedTrade, trade.trade_id) is None:
            problems.append("TRADE_NOT_CONFIRMED")
        if not ev.metrics or "realized_return" not in ev.metrics:
            problems.append("EVALUATION_INVALID")
        dec = s.get(DecisionProposal, trade.opening_decision_id)
        if dec is None or not (dec.payload or {}).get("supporting_evidence_ids"):
            problems.append("EVIDENCE_INCOMPLETE")
        return problems

    def _apply_once(self, s: Session, ev: TradeEvaluation, dimension: str) -> bool:
        if dimension.split(":")[0] in PROTECTED:
            raise PermissionError(f"learning may not modify protected setting {dimension}")
        try:
            with s.begin_nested():
                s.add(LearningApplication(evaluation_id=ev.evaluation_id, dimension=dimension))
            return True
        except IntegrityError:
            return False

    # ------------------------------------------------------------ loops
    def apply(self, s: Session, trade: CompletedTrade) -> dict:
        ev = self.evaluate(s, trade)
        problems = self.validate(s, trade, ev)
        if problems:
            ev.learning_status = "REJECTED:" + ",".join(problems)
            audit(s, component=self.component, action="LEARNING_REJECTED", entity_type="TRADE", entity_id=trade.trade_id,
                  success=False, reason_code=problems[0])
            return {"applied": False, "problems": problems}
        self._advance(s, trade, "LEARNING_VALIDATED")
        out = {"source": self._loop_sources(s, trade, ev), "decision_case": self._loop_decisions(s, trade, ev),
               "event_type": self._loop_event_type(s, trade, ev), "execution": self._loop_execution(s, ev)}
        ev.learning_status = "APPLIED"
        self._advance(s, trade, "LEARNING_APPLIED")
        self._advance(s, trade, "AUDIT_AND_REPORT_UPDATED")
        emit(s, event_type="LEARNING_APPLIED", entity_id=ev.evaluation_id, producer=self.component, payload=out)
        s.flush()
        return {"applied": True, **out}

    def _loop_sources(self, s: Session, trade: CompletedTrade, ev: TradeEvaluation) -> list[dict]:
        rows = s.execute(select(EventEvidence, NewsSource).join(NewsSource, NewsSource.source_id == EventEvidence.source_id)
                         .where(EventEvidence.event_id == trade.entry_event_id, EventEvidence.role != "SYNDICATED")).all()
        if not rows:
            return []
        weight = (Decimal("1") / Decimal(len(rows))).quantize(Decimal("0.0001"))
        facts_held = s.execute(select(func.count()).select_from(EventEvidence).where(
            EventEvidence.event_id == trade.entry_event_id, EventEvidence.valid.is_(False))).scalar() == 0
        out = []
        for e, src in rows:
            for dim, target, attr, cnt in (
                ("factual_reliability", D(100) if facts_held else D(0), "factual_reliability", "factual_sample_count"),
                ("signal_usefulness", D(100) if ev.directional_accuracy else D(0), "signal_usefulness", "signal_sample_count"),
            ):
                if dim == "signal_usefulness" and ev.directional_accuracy is None:
                    continue
                if not self._apply_once(s, ev, f"source:{src.source_id}:{dim}"):
                    continue
                prev = getattr(src, attr)
                new = bounded_update(prev, target, getattr(src, cnt), weight)
                setattr(src, attr, new)
                setattr(src, cnt, getattr(src, cnt) + weight)
                src.version += 1
                s.add(SourceLearningUpdate(source_id=src.source_id, dimension=dim, evaluation_id=ev.evaluation_id,
                                           previous_weight=prev, updated_weight=new, sample_count=getattr(src, cnt),
                                           update_reason=f"trade {trade.trade_id} outcome; weight {weight}; "
                                                         f"{'facts held' if dim == 'factual_reliability' else 'direction ' + str(ev.directional_accuracy)}"))
                out.append({"source": src.publisher_name, "dimension": dim, "from": str(prev), "to": str(new)})
        audit(s, component=self.component, action="SOURCE_LEARNING", entity_type="TRADE", entity_id=trade.trade_id,
              details={"updates": out})
        return out

    def _loop_decisions(self, s: Session, trade: CompletedTrade, ev: TradeEvaluation) -> str | None:
        if not self._apply_once(s, ev, "decision_case"):
            return None
        dec = s.get(DecisionProposal, trade.opening_decision_id)
        fe = s.get(FinancialEvent, trade.entry_event_id)
        srcs = [e.source_id for e in s.execute(select(EventEvidence).where(EventEvidence.event_id == trade.entry_event_id)).scalars()]
        c = DecisionLearningCase(evaluation_id=ev.evaluation_id, trade_id=trade.trade_id,
                                 event_type=fe.event_type if fe else "OTHER", ticker=trade.ticker, source_ids=srcs,
                                 directional_hypothesis=(dec.payload or {}).get("directional_hypothesis", ""),
                                 original_uncertainty=(dec.payload or {}).get("uncertainty_level", ""),
                                 evidence_ids=(dec.payload or {}).get("supporting_evidence_ids", []),
                                 outcome_return=trade.realized_return, error_category=ev.error_category,
                                 shortcomings="" if ev.error_category == "NO_MATERIAL_ERROR_IDENTIFIED" else ev.error_category,
                                 available_from=trade.exit_at)
        s.add(c)
        s.flush()
        return c.case_id

    def _loop_event_type(self, s: Session, trade: CompletedTrade, ev: TradeEvaluation) -> dict | None:
        fe = s.get(FinancialEvent, trade.entry_event_id)
        et = fe.event_type if fe else "OTHER"
        if not self._apply_once(s, ev, f"event_type:{et}"):
            return None
        st = s.get(EventPerformanceStatistic, et) or EventPerformanceStatistic(event_type=et)
        s.add(st)
        st.sample_count = (st.sample_count or 0) + 1
        st.positive_outcomes = (st.positive_outcomes or 0) + (1 if trade.realized_return > 0 else 0)
        st.negative_outcomes = (st.negative_outcomes or 0) + (1 if trade.realized_return < 0 else 0)
        st.sum_return = (st.sum_return or Decimal("0")) + trade.realized_return
        # shrink the average toward 0 with a 5-observation prior: one trade cannot dominate
        st.average_return = (st.sum_return / (st.sample_count + 5)).quantize(Decimal("0.000001"))
        if "benchmark_relative_return" in ev.metrics:
            st.benchmark_samples = (st.benchmark_samples or 0) + 1
            st.sum_benchmark_relative = (st.sum_benchmark_relative or Decimal("0")) + D(ev.metrics["benchmark_relative_return"])
            st.benchmark_relative_return = (st.sum_benchmark_relative / (st.benchmark_samples + 5)).quantize(Decimal("0.000001"))
        st.uncertainty = "LIMITED_SAMPLE" if st.sample_count < 10 else "MODERATE_SAMPLE" if st.sample_count < 30 else "MATURE"
        s.flush()
        return {"event_type": et, "samples": st.sample_count, "avg_return_shrunk": str(st.average_return)}

    def _loop_execution(self, s: Session, ev: TradeEvaluation) -> dict | None:
        """Adjust only approved execution settings within fixed bounds (never risk limits)."""
        if not self._apply_once(s, ev, "execution_quality"):
            return None
        stats = s.execute(select(ExecutionQualityStatistic).where(ExecutionQualityStatistic.side == "buy")).scalars().all()
        if len(stats) < 5:
            return {"note": f"limited sample ({len(stats)}); no execution setting change"}
        partial_rate = Decimal(sum(1 for x in stats if x.partial_fill)) / len(stats)
        settings = get_meta(s, "execution_settings", {"limit_slippage": "0.005"})
        cur = D(settings.get("limit_slippage", "0.005"))
        lo, hi = EXECUTION_SETTING_BOUNDS["limit_slippage"]
        new = cur
        if partial_rate > Decimal("0.3"):
            new = min(hi, cur + Decimal("0.001"))
        elif partial_rate < Decimal("0.05"):
            new = max(lo, cur - Decimal("0.0005"))
        if new != cur:
            settings["limit_slippage"] = str(new)
            set_meta(s, "execution_settings", settings)
            audit(s, component=self.component, action="EXECUTION_SETTING_ADJUSTED", entity_type="SETTING",
                  entity_id="limit_slippage", previous_state=str(cur), new_state=str(new),
                  details={"partial_fill_rate": str(partial_rate), "samples": len(stats)})
        return {"partial_fill_rate": str(partial_rate), "limit_slippage": str(new)}

    def run(self, s: Session) -> list[dict]:
        out = []
        pending = s.execute(select(CompletedTrade).outerjoin(TradeEvaluation, TradeEvaluation.trade_id == CompletedTrade.trade_id)
                            .where((TradeEvaluation.evaluation_id.is_(None)) | (TradeEvaluation.learning_status != "APPLIED"))).scalars().all()
        for t in pending:
            # A manual or restored trade without a decision cannot teach the AI.
            # Keep its rejection on record without rewriting it every cycle.
            if not t.opening_decision_id:
                prior = s.scalar(select(TradeEvaluation).where(TradeEvaluation.trade_id == t.trade_id))
                if prior and prior.learning_status == "REJECTED:EVIDENCE_INCOMPLETE":
                    continue
            try:
                with s.begin_nested():
                    out.append(self.apply(s, t))
            except Exception as exc:  # noqa: BLE001 - learning failure never corrupts trade records; retried later
                audit(s, component=self.component, action="LEARNING_RETRY_REQUIRED", entity_type="TRADE",
                      entity_id=t.trade_id, success=False, reason_code="LEARNING_ERROR", details={"error": str(exc)[:300]})
                out.append({"trade": t.trade_id, "error": str(exc)[:200]})
        s.commit()
        return out
