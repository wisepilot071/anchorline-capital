"""News verification engine (spec section 11).

L1 source authentication · L2 deduplication (URL, hash, normalised headline, semantic
similarity, shared-event fingerprint) · L3 cross-source independence (ownership groups,
syndication) · L4 AI fact extraction (evidence-ID grounded) · L5 deterministic contradiction
detection · L6 deterministic evidence validation of extracted facts.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime, timedelta

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.database.base import research_checkpoint
from anchorline.core.util import ensure_utc, normalize_body, normalize_headline, utcnow
from anchorline.database.audit import audit, emit, transition
from anchorline.database.models import ArticleClaim, EventEvidence, FinancialEvent, NewsArticle, NewsSource
from anchorline.domain.states import WORKFLOW_TRANSITIONS
from anchorline.engines.intelligence.llm_runner import run_llm_task
from anchorline.schemas.contracts import FactExtraction

STOP = set("the a an of to in on for and or with by at from as is are was be has have its it this that inc corp co ltd".split())
SEMANTIC_THRESHOLD = 0.55
EVENT_WINDOW_HOURS = 36
_NUMTOK = re.compile(r"(\$?\d[\d,]*(?:\.\d+)?)\s?(%|percent|million|billion|bn|m)?", re.I)

LABEL_WORDS = ("revenue", "sales", "eps", "earnings per share", "guidance", "net income", "contract", "deal",
               "price", "dividend", "margin")


def tokens(text: str) -> list[str]:
    return [w for w in normalize_headline(text).split() if w not in STOP and len(w) > 1]


def cosine(a: str, b: str) -> float:
    ca, cb = Counter(tokens(a)), Counter(tokens(b))
    if not ca or not cb:
        return 0.0
    dot = sum(ca[k] * cb[k] for k in ca)
    return dot / (math.sqrt(sum(v * v for v in ca.values())) * math.sqrt(sum(v * v for v in cb.values())))


def event_fingerprint(ticker: str, headline: str, published: datetime | None) -> str:
    day = (published or utcnow()).date().isoformat()
    key = " ".join(sorted(set(tokens(headline)))[:8])
    return f"{ticker}|{day}|{key}"[:128]


def _norm_number(num: str, unit: str | None) -> float | None:
    try:
        v = float(num.replace("$", "").replace(",", ""))
    except ValueError:
        return None
    u = (unit or "").lower()
    if u in ("billion", "bn"):
        v *= 1e9
    elif u in ("million", "m"):
        v *= 1e6
    return v


def _unit_class(num: str, unit: str | None) -> str:
    u = (unit or "").lower()
    if u in ("%", "percent"):
        return "pct"
    if num.startswith("$") or u in ("million", "billion", "bn", "m"):
        return "usd"
    return "num"


def labelled_numbers(text: str) -> dict[tuple[str, str], set[float]]:
    """Map (label word, unit class) -> numbers in the same sentence. Unit classes (USD, %, plain)
    are never compared with each other, so '$1.2 billion revenue' vs 'revenue rose 12%' is not a conflict."""
    out: dict[tuple[str, str], set[float]] = {}
    for sent in re.split(r"(?<=[.!?])\s+", text):
        low = sent.lower()
        for label in LABEL_WORDS:
            if label in low:
                for num, unit in _NUMTOK.findall(sent):
                    v = _norm_number(num, unit)
                    if v is not None and v not in (2025.0, 2026.0, 2027.0):
                        out.setdefault((label, _unit_class(num, unit)), set()).add(round(v, 4))
    return out


def detect_contradictions(articles: list[tuple[str, str]]) -> list[dict]:
    """articles: [(evidence_id, text)]. A contradiction = same label, disjoint number sets, numbers
    differing by > 2% between two independent pieces of evidence."""
    found = []
    maps = [(eid, labelled_numbers(t)) for eid, t in articles]
    for i in range(len(maps)):
        for j in range(i + 1, len(maps)):
            (ea, ma), (eb, mb) = maps[i], maps[j]
            for label in set(ma) & set(mb):
                if ma[label] & mb[label]:
                    continue
                a, b = max(ma[label]), max(mb[label])
                if a and b and abs(a - b) / max(abs(a), abs(b)) > 0.02:
                    found.append({"label": "/".join(label), "evidence_a": ea, "values_a": sorted(ma[label]),
                                  "evidence_b": eb, "values_b": sorted(mb[label]), "consequential": True})
    return found


def evidence_rows_count(ev: FinancialEvent, s: Session) -> list:
    return s.execute(select(EventEvidence.evidence_id).where(EventEvidence.event_id == ev.event_id)).all()


def quote_in_source(quote: str, source_text: str) -> bool:
    q, t = normalize_body(quote).lower(), normalize_body(source_text).lower()
    return bool(q) and q in t


class VerificationEngine:
    component = "verification_engine"

    def __init__(self, ctx):
        self.ctx = ctx

    # ------------------------------------------------------------ L2 dedup / event formation
    def group_articles(self, s: Session) -> list[str]:
        """Attach every COLLECTED article to exactly one financial_event. Returns touched event ids."""
        touched: set[str] = set()
        arts = s.execute(select(NewsArticle).where(NewsArticle.verification_state == "COLLECTED")
                         .order_by(NewsArticle.published_at)).scalars().all()
        for art in arts:
            art.verification_state = "VALIDATING"
            for ticker in art.candidate_tickers[:3]:
                ev = self._match_event(s, art, ticker)
                if ev is None:
                    ev = FinancialEvent(fingerprint=event_fingerprint(ticker, art.headline, ensure_utc(art.published_at)),
                                        ticker=ticker, event_type="OTHER", title=art.headline,
                                        event_timestamp=art.published_at, workflow_state="RAW_NEWS_COLLECTED")
                    existing = s.execute(select(FinancialEvent).where(FinancialEvent.fingerprint == ev.fingerprint)).scalar_one_or_none()
                    if existing:
                        ev = existing
                    else:
                        s.add(ev)
                        s.flush()
                        emit(s, event_type="FINANCIAL_EVENT_CREATED", entity_id=ev.event_id, producer=self.component,
                             correlation_id=ev.correlation_id, payload={"ticker": ticker})
                if not s.execute(select(EventEvidence).where(EventEvidence.event_id == ev.event_id,
                                                             EventEvidence.news_id == art.news_id)).first():
                    s.add(EventEvidence(event_id=ev.event_id, news_id=art.news_id, source_id=art.source_id,
                                        url=art.canonical_url, role="PENDING", published_at=art.published_at))
                if art.event_id is None:
                    art.event_id = ev.event_id
                touched.add(ev.event_id)
        s.flush()
        return sorted(touched)

    def _match_event(self, s: Session, art: NewsArticle, ticker: str) -> FinancialEvent | None:
        pub = ensure_utc(art.published_at) or utcnow()
        lo, hi = pub - timedelta(hours=EVENT_WINDOW_HOURS), pub + timedelta(hours=EVENT_WINDOW_HOURS)
        cands = s.execute(select(FinancialEvent).where(FinancialEvent.ticker == ticker,
                                                       FinancialEvent.event_timestamp.between(lo, hi))).scalars().all()
        best, best_sim = None, 0.0
        for ev in cands:
            ev_arts = s.execute(select(NewsArticle).join(EventEvidence, EventEvidence.news_id == NewsArticle.news_id)
                                .where(EventEvidence.event_id == ev.event_id)).scalars().all()
            for other in ev_arts:
                if other.content_hash == art.content_hash or other.normalized_headline == art.normalized_headline:
                    return ev
                sim = max(cosine(other.headline, art.headline),
                          cosine(other.extracted_content[:1500], art.extracted_content[:1500]))
                if sim > best_sim:
                    best, best_sim = ev, sim
        return best if best_sim >= SEMANTIC_THRESHOLD else None

    # ------------------------------------------------------------ L1/L3/L4/L5/L6 per event
    def verify_event(self, s: Session, event_id: str) -> str:
        ev = s.get(FinancialEvent, event_id)
        if ev.workflow_state not in ("RAW_NEWS_COLLECTED", "NEWS_VALIDATING"):
            return ev.verification_state
        if ev.workflow_state == "RAW_NEWS_COLLECTED":
            transition(s, ev, attr="workflow_state", new_state="NEWS_VALIDATING", table=WORKFLOW_TRANSITIONS,
                       entity_type="EVENT", entity_id=ev.event_id, component=self.component, correlation_id=ev.correlation_id)
        now = self.ctx.now()
        rows = s.execute(select(EventEvidence, NewsArticle, NewsSource)
                         .join(NewsArticle, NewsArticle.news_id == EventEvidence.news_id)
                         .join(NewsSource, NewsSource.source_id == EventEvidence.source_id)
                         .where(EventEvidence.event_id == ev.event_id)
                         .order_by(NewsArticle.published_at)).all()
        if ev.verification_state == "PARTIALLY_VERIFIED" and ev.facts.get("evidence_count") == len(rows) \
                and (ensure_utc(ev.event_timestamp) or now) >= now - timedelta(hours=self.ctx.settings.NEWS_FRESHNESS_HOURS):
            return ev.verification_state  # nothing new to corroborate; avoid re-running extraction
        reasons: list[str] = []
        # L3: independence — one vote per ownership group; syndicated copies are marked as such.
        groups: dict[str, str] = {}
        primary = False
        for evid, art, src in rows:
            if src.source_category in ("OFFICIAL_REGULATORY", "OFFICIAL_CORPORATE"):
                primary = True
            if src.ownership_group in groups:
                evid.role = "SYNDICATED"
            else:
                groups[src.ownership_group] = evid.evidence_id
                evid.role = "PRIMARY" if src.source_category in ("OFFICIAL_REGULATORY", "OFFICIAL_CORPORATE") else "INDEPENDENT"
        credible_groups = {g for g, eid in groups.items() for evid, art, src in rows
                           if evid.evidence_id == eid and src.source_category != "UNVERIFIED_COMMENTARY"}
        ev.independent_source_count = len(credible_groups)
        ev.ownership_groups = sorted(groups)
        ev.has_primary_evidence = primary
        latest_pub = max((ensure_utc(a.published_at) for _, a, _ in rows if a.published_at), default=None)
        earliest_pub = min((ensure_utc(a.published_at) for _, a, _ in rows if a.published_at), default=None)
        ev.event_timestamp = earliest_pub
        if earliest_pub is None:
            reasons.append("INVALID_EVENT_TIMESTAMP")
        elif earliest_pub < now - timedelta(hours=self.ctx.settings.NEWS_FRESHNESS_HOURS):
            reasons.append("STALE_EVENT")
        # L5 deterministic contradictions between independent (non-syndicated) evidence
        indep = [(e.evidence_id, a.headline + ". " + a.extracted_content) for e, a, src in rows if e.role != "SYNDICATED"]
        contradictions = detect_contradictions(indep)
        # L4 AI fact extraction over the evidence (untrusted content passed as delimited data)
        evidence_payload = [{"evidence_id": e.evidence_id, "url": a.canonical_url, "publisher": src.publisher_name,
                             "category": src.source_category, "published_at": ensure_utc(a.published_at).isoformat() if a.published_at else None,
                             "text": (a.headline + ". " + a.extracted_content)[:6000]}
                            for e, a, src in rows if e.role != "SYNDICATED"][:6]
        extraction = None
        if not reasons:
            # NEWS_VALIDATING is resumable. Do not hold the SQLite writer during inference.
            if self.ctx.mode == "PAPER":
                research_checkpoint(s, local_only=True)
            res = run_llm_task(s, self.ctx, task="fact_extraction", schema=FactExtraction, opportunity_id=None,
                               payload={"event": {"ticker": ev.ticker, "title": ev.title}, "evidence": evidence_payload},
                               input_version=ev.event_id)
            if res.output is None:
                reasons.append("FACT_EXTRACTION_FAILED")
            else:
                extraction = res.output
        if extraction is not None:
            reasons += self._validate_extraction(s, ev, extraction, {e["evidence_id"]: e for e in evidence_payload}, now)
            contradictions += [{"label": "model_reported", "detail": c, "consequential": False} for c in extraction.contradictions]
        ev.contradictions = contradictions
        # Verification decision
        consequential = [c for c in contradictions if c.get("consequential")]
        if "STALE_EVENT" in reasons:
            state = "STALE"
        elif consequential:
            state = "VERIFICATION_BLOCKED"
            reasons.append("UNRESOLVED_CONSEQUENTIAL_CONTRADICTION")
        elif reasons:
            state = "REJECTED"
        elif primary:
            state = "VERIFIED"  # authentic official source establishes factual existence
        elif ev.independent_source_count >= 2:
            state = "VERIFIED"
        elif ev.independent_source_count == 1:
            state = "PARTIALLY_VERIFIED"
            reasons.append("NEEDS_INDEPENDENT_CORROBORATION")
        else:
            state = "REJECTED"
            reasons.append("NO_CREDIBLE_SOURCE")
        ev.verification_state = state
        ev.rejection_reasons = reasons
        for e, a, src in rows:
            a.verification_state = state if state in ("VERIFIED", "PARTIALLY_VERIFIED") else (
                "CONTRADICTED" if state == "VERIFICATION_BLOCKED" else state)
            src.verification_history = (list(src.verification_history or []) + [
                {"event_id": ev.event_id, "state": state, "at": now.isoformat()}])[-50:]
        if state == "VERIFIED":
            ev.event_type = extraction.event_type if extraction else ev.event_type
            transition(s, ev, attr="workflow_state", new_state="NEWS_VERIFIED", table=WORKFLOW_TRANSITIONS,
                       entity_type="EVENT", entity_id=ev.event_id, component=self.component, correlation_id=ev.correlation_id)
            transition(s, ev, attr="workflow_state", new_state="FINANCIAL_EVENT_CREATED", table=WORKFLOW_TRANSITIONS,
                       entity_type="EVENT", entity_id=ev.event_id, component=self.component, correlation_id=ev.correlation_id)
            emit(s, event_type="EVENT_VERIFIED", entity_id=ev.event_id, producer=self.component,
                 correlation_id=ev.correlation_id, payload={"ticker": ev.ticker})
        elif state != "PARTIALLY_VERIFIED":
            transition(s, ev, attr="workflow_state", new_state="NEWS_REJECTED", table=WORKFLOW_TRANSITIONS,
                       entity_type="EVENT", entity_id=ev.event_id, component=self.component,
                       correlation_id=ev.correlation_id, reason=",".join(reasons)[:500])
        audit(s, component=self.component, action="EVENT_VERIFICATION", entity_type="EVENT", entity_id=ev.event_id,
              correlation_id=ev.correlation_id, new_state=state, success=state == "VERIFIED",
              reason_code=reasons[0] if reasons else None, evidence=[a.canonical_url for _, a, _ in rows],
              details={"reasons": reasons, "independent_sources": ev.independent_source_count,
                       "primary": primary, "contradictions": contradictions})
        ev.updated_at = utcnow()
        s.flush()
        return state

    def _validate_extraction(self, s: Session, ev: FinancialEvent, fx: FactExtraction, evidence: dict, now: datetime) -> list[str]:
        """L6: every fact must cite existing evidence and its quote must appear verbatim in that evidence."""
        reasons: list[str] = []
        good_facts = []
        for f in fx.verified_facts:
            if any(eid not in evidence for eid in f.evidence_ids):
                reasons.append("FACT_CITES_NONEXISTENT_EVIDENCE")
                continue
            if f.quote and not any(quote_in_source(f.quote, evidence[eid]["text"]) for eid in f.evidence_ids):
                reasons.append("FACT_QUOTE_NOT_IN_SOURCE")
                continue
            good_facts.append(f)
            s.add(ArticleClaim(news_id=s.get(EventEvidence, f.evidence_ids[0]).news_id, event_id=ev.event_id,
                               claim_type="VERIFIED_FACT", claim_text=f.statement, evidence_quote=f.quote,
                               quote_matches_source=True))
        for n in fx.numerical_claims:
            ok = all(eid in evidence for eid in n.evidence_ids) and any(
                quote_in_source(n.quote, evidence[eid]["text"]) and n.value.replace(" ", "") in evidence[eid]["text"].replace(" ", "")
                for eid in n.evidence_ids if eid in evidence)
            s.add(ArticleClaim(news_id=s.get(EventEvidence, n.evidence_ids[0]).news_id if n.evidence_ids[0] in evidence else
                               s.get(EventEvidence, next(iter(evidence))).news_id, event_id=ev.event_id,
                               claim_type="NUMERICAL", claim_text=n.statement, evidence_quote=n.quote,
                               numeric_value=n.value, quote_matches_source=ok))
            if not ok:
                reasons.append("UNSUPPORTED_NUMERICAL_CLAIM")
        for u in fx.unverified_claims:
            s.add(ArticleClaim(news_id=s.get(EventEvidence, next(iter(evidence))).news_id, event_id=ev.event_id,
                               claim_type="UNVERIFIED", claim_text=u))
        if not good_facts:
            reasons.append("NO_VERIFIABLE_FACTS")
        if fx.event_timestamp and ensure_utc(fx.event_timestamp) > now + timedelta(minutes=5):
            reasons.append("EVENT_TIMESTAMP_IN_FUTURE")
        ev.facts = {"verified_facts": [f.model_dump() for f in good_facts],
                    "numerical_claims": [n.model_dump() for n in fx.numerical_claims],
                    "unverified_claims": fx.unverified_claims, "uncertainties": fx.uncertainties,
                    "event_type": fx.event_type, "evidence_count": len(evidence_rows_count(ev, s))}
        return sorted(set(reasons))

    def run(self, s: Session) -> dict:
        touched = self.group_articles(s)
        pending = s.execute(select(FinancialEvent.event_id).where(
            FinancialEvent.workflow_state.in_(["RAW_NEWS_COLLECTED", "NEWS_VALIDATING"]))).scalars().all()
        results = {}
        for eid in sorted(set(touched) | set(pending)):
            results[eid] = self.verify_event(s, eid)
            if self.ctx.mode == "PAPER":
                research_checkpoint(s)
        return results


__all__ = ["VerificationEngine", "detect_contradictions", "cosine", "event_fingerprint", "quote_in_source",
           "ValidationError"]
