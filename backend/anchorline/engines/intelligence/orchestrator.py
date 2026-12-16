"""Multi-agent intelligence (spec 13), independent critic (14), evidence validation (15) and
scoring (16) as one explicit state machine per opportunity.

Agent graph: research -> {financial, market} -> ai_risk -> [barrier: all mandatory outputs
schema-valid] -> decision -> critic (<= 2 revision cycles) -> deterministic evidence validation
-> deterministic score. Agents never see broker tools; the output is only a proposal.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.database.base import research_checkpoint
from anchorline.database.audit import audit, emit, jsonable, transition
from anchorline.database.models import CriticReview, DecisionProposal, Opportunity, OpportunityScore
from anchorline.domain.policy import get_active_policy
from anchorline.domain.states import WORKFLOW_TRANSITIONS
from anchorline.engines.evidence.validator import validate_evidence
from anchorline.engines.intelligence.llm_runner import run_llm_task
from anchorline.engines.scoring.scorer import score_opportunity
from anchorline.schemas.contracts import (
    CriticReviewModel, DecisionProposalModel, FinancialAnalysis, MarketAnalysis, ResearchAnalysis, RiskObservations,
)

MAX_REVISION_CYCLES = 2


class IntelligenceEngine:
    component = "intelligence_engine"

    def __init__(self, ctx):
        self.ctx = ctx

    def _to(self, s: Session, opp: Opportunity, state: str, reason: str | None = None, pv: str | None = None):
        transition(s, opp, attr="workflow_state", new_state=state, table=WORKFLOW_TRANSITIONS, entity_type="OPPORTUNITY",
                   entity_id=opp.opportunity_id, component=self.component, correlation_id=opp.correlation_id,
                   reason=reason, policy_version_id=pv)

    def _agent(self, s, opp, task, schema, payload, agent):
        return run_llm_task(s, self.ctx, task=task, schema=schema, payload=payload, opportunity_id=opp.opportunity_id,
                            input_version=opp.snapshot_version, agent=agent)

    def analyze(self, s: Session, opp: Opportunity) -> str:
        if opp.workflow_state not in ("DATA_ENRICHED", "OPPORTUNITY_MONITORING"):
            return opp.workflow_state
        pv = get_active_policy(s)
        snap = opp.enriched_snapshot
        self._to(s, opp, "AI_ANALYSIS_RUNNING", pv=pv.policy_version_id)
        research = self._agent(s, opp, "research", ResearchAnalysis, snap, "RESEARCH_ANALYST")
        if research.output is None:
            return self._incomplete(s, opp, "RESEARCH_ANALYST", research.errors)
        fin_in = {"research": research.output.model_dump(), "fundamentals": snap["fundamentals"], "title": snap["title"],
                  "ticker": snap["ticker"], "verified_facts": snap["verified_facts"], "evidence_ids": snap["evidence_ids"],
                  "missing_data": snap["missing_data"]}
        financial = self._agent(s, opp, "financial", FinancialAnalysis, fin_in, "FINANCIAL_ANALYST")
        mkt_in = {k: snap[k] for k in ("title", "ticker", "verified_facts", "evidence_ids", "market_snapshot",
                                         "historical_context", "market_context", "liquidity_context", "missing_data")}
        market = self._agent(s, opp, "market", MarketAnalysis, mkt_in, "MARKET_ANALYST")
        # ---- workflow barrier: risk analyst requires both upstream outputs
        if financial.output is None or market.output is None:
            failed = [n for n, r in (("FINANCIAL_ANALYST", financial), ("MARKET_ANALYST", market)) if r.output is None]
            return self._incomplete(s, opp, ",".join(failed), financial.errors + market.errors)
        risk_in = {"title": snap["title"], "ticker": snap["ticker"], "verified_facts": snap["verified_facts"],
                   "evidence_ids": snap["evidence_ids"], "financial": financial.output.model_dump(),
                   "market": market.output.model_dump(), "market_context": snap["market_context"],
                   "liquidity_context": snap["liquidity_context"]}
        ai_risk = self._agent(s, opp, "ai_risk", RiskObservations, risk_in, "AI_RISK_ANALYST")
        if ai_risk.output is None:
            return self._incomplete(s, opp, "AI_RISK_ANALYST", ai_risk.errors)
        analyses = {"research": research.output.model_dump(), "financial": financial.output.model_dump(),
                    "market": market.output.model_dump(), "ai_risk": ai_risk.output.model_dump()}
        critic_feedback = None
        prev_decision: DecisionProposal | None = None
        for cycle in range(0, MAX_REVISION_CYCLES + 1):
            dec_in = {"event": snap, **analyses, "learning_context": snap.get("learning_context", {}),
                      "critic_feedback": critic_feedback}
            if self.ctx.mode == "PAPER":
                dec_in["execution_policy"] = {
                    "sessions": 1, "stop_loss_pct": 10, "take_profit_pct": 10,
                    "last_entry_minutes_before_close": max(15, self.ctx.settings.EXIT_BUFFER_MINUTES),
                    "begin_exit_minutes_before_close": self.ctx.settings.EXIT_BUFFER_MINUTES,
                    "max_spread_bps": self.ctx.settings.MAX_SPREAD_BPS,
                    "entry_limit": "at most 0.5% above current ask", "max_usd": 10000}
            decision = self._agent(s, opp, "decision", DecisionProposalModel, dec_in, "DECISION_AGENT")
            if decision.output is None:
                return self._incomplete(s, opp, "DECISION_AGENT", decision.errors)
            dm = decision.output
            dec = DecisionProposal(opportunity_id=opp.opportunity_id, event_id=opp.event_id, ticker=dm.ticker,
                                   proposed_action=dm.proposed_action, revision=cycle,
                                   revision_of=prev_decision.decision_id if prev_decision else None,
                                   payload=jsonable(dm.model_dump()), model_version=f"{decision.provider}:{decision.model}",
                                   policy_version_id=pv.policy_version_id)
            s.add(dec)
            s.flush()
            opp.final_decision_id = dec.decision_id
            audit(s, component=self.component, action="DECISION_PROPOSED", entity_type="DECISION", entity_id=dec.decision_id,
                  correlation_id=opp.correlation_id, new_state=dm.proposed_action, policy_version_id=pv.policy_version_id,
                  evidence=dm.supporting_evidence_ids, details={"revision": cycle, "rationale": dm.decision_rationale})
            self._to(s, opp, "AI_ANALYSIS_COMPLETE")
            if dm.proposed_action != "OPEN_LONG_CANDIDATE":
                self._to(s, opp, "OPPORTUNITY_MONITORING", reason=f"DECISION_{dm.proposed_action}")
                return opp.workflow_state
            self._to(s, opp, "CRITIC_REVIEW")
            review = self._critic(s, opp, dec, snap, cycle)
            if review.verdict == "PASS":
                break
            if review.verdict == "REVISE" and cycle < MAX_REVISION_CYCLES:
                critic_feedback = {"material_issues": review.material_issues,
                                   "suggested_corrections": review.suggested_corrections,
                                   "unsupported_claims": review.unsupported_claims}
                prev_decision = dec
                self._to(s, opp, "AI_ANALYSIS_RUNNING", reason="CRITIC_REVISE")
                continue
            self._to(s, opp, "CRITIC_REJECTED", reason=f"CRITIC_{review.verdict}")
            opp.rejection_codes = [f"CRITIC_{review.verdict}"] + review.material_issues[:3]
            return opp.workflow_state
        # ---- deterministic evidence validation
        ok, codes, checks = validate_evidence(s, opp, dec, pv.values, self.ctx.now())
        audit(s, component="evidence_validator", action="EVIDENCE_VALIDATION", entity_type="DECISION",
              entity_id=dec.decision_id, correlation_id=opp.correlation_id, success=ok,
              reason_code=codes[0] if codes else None, details={"checks": checks})
        if not ok:
            opp.rejection_codes = codes
            self._to(s, opp, "EVIDENCE_REJECTED", reason=",".join(codes))
            return opp.workflow_state
        self._to(s, opp, "EVIDENCE_VALIDATED")
        # ---- deterministic scoring
        analyses["decision"] = dec.payload
        sc = score_opportunity(s, snap, analyses, self.ctx.now(), self.ctx.settings.SCORE_ELIGIBLE_THRESHOLD)
        s.add(OpportunityScore(opportunity_id=opp.opportunity_id, decision_id=dec.decision_id,
                               criteria=jsonable(sc["criteria"]), weighted_score=sc["weighted_score"], band=sc["band"],
                               missing=sc["missing"], rubric_version=sc["rubric_version"]))
        opp.score = sc["weighted_score"]
        self._to(s, opp, "OPPORTUNITY_SCORED", reason=f"{sc['weighted_score']} {sc['band']}")
        if sc["band"] == "ELIGIBLE_FOR_RISK_REVIEW":
            emit(s, event_type="OPPORTUNITY_ELIGIBLE", entity_id=opp.opportunity_id, producer=self.component,
                 correlation_id=opp.correlation_id, payload={"decision_id": dec.decision_id, "score": sc["weighted_score"]})
        elif sc["band"] == "REJECT":
            opp.rejection_codes = ["SCORE_BELOW_THRESHOLD"] + [f"MISSING_{m.upper()}" for m in sc["mandatory_missing"]]
            self._to(s, opp, "SCORE_REJECTED", reason=str(sc["weighted_score"]))
        else:
            opp.rejection_codes = [f"SCORE_{sc['band']}"]
            self._to(s, opp, "OPPORTUNITY_MONITORING", reason=f"score {sc['weighted_score']}")
        return opp.workflow_state

    def _critic(self, s: Session, opp: Opportunity, dec: DecisionProposal, snap: dict, cycle: int) -> CriticReviewModel:
        independent = self.ctx.llm_secondary is not None and not self.ctx.llm_secondary.awaiting_credentials
        provider = self.ctx.llm_secondary if independent else self.ctx.llm_primary
        payload = {"decision": dec.payload, "event_ticker": snap["ticker"], "known_evidence_ids": snap["evidence_ids"],
                   "evidence": snap["evidence"], "verified_facts": snap["verified_facts"],
                   "market_snapshot": snap["market_snapshot"], "market_context": snap["market_context"],
                   "liquidity_context": snap["liquidity_context"], "missing_data": snap["missing_data"],
                   "event_timestamp_note": "evidence published_at values are in the evidence list"}
        res = run_llm_task(s, self.ctx, task="critic", schema=CriticReviewModel, payload=payload,
                           opportunity_id=opp.opportunity_id, input_version=opp.snapshot_version, provider=provider,
                           agent="CRITIC", allow_fallback=False)
        review = res.output or CriticReviewModel(verdict="INSUFFICIENT_EVIDENCE", material_issues=["critic unavailable"],
                                                 unsupported_claims=[], evidence_conflicts=[], missing_information=[],
                                                 suggested_corrections=[], review_summary="Critic failed; fail closed.")
        s.add(CriticReview(decision_id=dec.decision_id, opportunity_id=opp.opportunity_id, cycle=cycle,
                           provider=res.provider or provider.name, model=res.model or getattr(provider, "model", ""),
                           independent_provider=independent, verdict=review.verdict, output=jsonable(review.model_dump())))
        audit(s, component="critic", action="CRITIC_REVIEW", entity_type="DECISION", entity_id=dec.decision_id,
              correlation_id=opp.correlation_id, new_state=review.verdict, success=review.verdict == "PASS",
              details={"independent_provider": independent, "issues": review.material_issues,
                       "note": None if independent else "same-provider isolated review; not independent confirmation"})
        s.flush()
        return review

    def _incomplete(self, s: Session, opp: Opportunity, agent: str, errors: list[str]) -> str:
        opp.rejection_codes = [f"ANALYSIS_INCOMPLETE:{agent}"]
        self._to(s, opp, "ANALYSIS_INCOMPLETE", reason=f"{agent} failed: {'; '.join(errors)[-300:]}")
        return opp.workflow_state

    def run(self, s: Session) -> dict:
        out = {}
        for opp in s.execute(select(Opportunity).where(Opportunity.workflow_state == "DATA_ENRICHED")).scalars().all():
            out[opp.opportunity_id] = self.analyze(s, opp)
            if self.ctx.mode == "PAPER":
                research_checkpoint(s)
        return out
