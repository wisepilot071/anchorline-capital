"""Final deterministic evidence validation (spec section 15). Never relies on an LLM's say-so."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.core.util import ensure_utc
from anchorline.database.models import (
    CriticReview, DecisionProposal, EventEvidence, FinancialEvent, MarketSnapshot, NewsArticle, Opportunity,
)
from anchorline.engines.verification.verifier import quote_in_source
from anchorline.schemas.contracts import DecisionProposalModel


def validate_evidence(s: Session, opp: Opportunity, dec: DecisionProposal, policy_values: dict,
                      decision_time: datetime) -> tuple[bool, list[str], list[dict]]:
    codes: list[str] = []
    checks: list[dict] = []

    def check(name: str, ok: bool, code: str, detail=None):
        checks.append({"check": name, "passed": bool(ok), "code": None if ok else code, "detail": detail})
        if not ok:
            codes.append(code)

    try:
        model = DecisionProposalModel.model_validate(dec.payload)
        schema_ok = True
    except Exception as exc:  # noqa: BLE001
        model, schema_ok = None, False
        check("decision_schema_complete", False, "DECISION_SCHEMA_INVALID", str(exc)[:200])
    if schema_ok:
        check("decision_schema_complete", True, "")
    ev = s.get(FinancialEvent, opp.event_id)
    rows = {e.evidence_id: (e, a) for e, a in s.execute(
        select(EventEvidence, NewsArticle).join(NewsArticle, NewsArticle.news_id == EventEvidence.news_id)
        .where(EventEvidence.event_id == opp.event_id)).all()}
    if model is None:
        return False, codes, checks
    refs = set(model.supporting_evidence_ids) | set(model.contradictory_evidence_ids) | {
        eid for f in model.material_claims for eid in f.evidence_ids}
    missing = sorted(r for r in refs if r not in rows)
    check("evidence_ids_exist", not missing, "EVIDENCE_RECORD_MISSING", missing)
    check("has_supporting_evidence", bool(model.supporting_evidence_ids), "NO_SUPPORTING_EVIDENCE")
    unsupported = [f.statement for f in model.material_claims
                   if not f.evidence_ids or (f.quote and not any(
                       quote_in_source(f.quote, rows[eid][1].headline + ". " + rows[eid][1].extracted_content)
                       for eid in f.evidence_ids if eid in rows))]
    check("material_claims_referenced", not unsupported, "UNSUPPORTED_MATERIAL_CLAIM", unsupported[:5])
    late = [eid for eid in refs if eid in rows and rows[eid][1].published_at
            and ensure_utc(rows[eid][1].published_at) > decision_time]
    check("no_future_evidence", not late, "EVIDENCE_PUBLISHED_AFTER_DECISION", late)
    invalid = [eid for eid in refs if eid in rows and not rows[eid][0].valid]
    check("evidence_not_invalidated", not invalid, "EVIDENCE_INVALIDATED", invalid)
    check("event_verified", ev.verification_state == "VERIFIED", "EVENT_NOT_VERIFIED", ev.verification_state)
    tv = (opp.enriched_snapshot or {}).get("ticker_validation", {})
    check("ticker_matches_event", model.ticker == ev.ticker == opp.ticker and tv.get("valid") is True,
          "TICKER_MISMATCH_OR_INVALID", {"decision": model.ticker, "event": ev.ticker})
    snap = s.get(MarketSnapshot, opp.market_snapshot_id) if opp.market_snapshot_id else None
    check("market_snapshot_valid", snap is not None and snap.valid, "MARKET_SNAPSHOT_INVALID")
    check("holding_period_permitted", model.proposed_holding_period_sessions <= int(policy_values["max_holding_sessions"]),
          "HOLDING_PERIOD_NOT_PERMITTED", model.proposed_holding_period_sessions)
    check("action_allowed", model.proposed_action == "OPEN_LONG_CANDIDATE", "ACTION_NOT_ENTRY", model.proposed_action)
    review = s.execute(select(CriticReview).where(CriticReview.decision_id == dec.decision_id)
                       .order_by(CriticReview.cycle.desc())).scalars().first()
    check("critic_review_acceptable", review is not None and review.verdict == "PASS", "CRITIC_NOT_PASSED",
          review.verdict if review else None)
    known_urls = {a.canonical_url for _, a in rows.values()}
    invented_urls = [u for u in model.citations_urls if u.rstrip("/") not in {k.rstrip("/") for k in known_urls}]
    check("no_invented_urls", not invented_urls, "AI_INVENTED_URL", invented_urls)
    check("not_model_knowledge_only", bool(refs & set(rows)), "MODEL_KNOWLEDGE_ONLY")
    return not codes, codes, checks
