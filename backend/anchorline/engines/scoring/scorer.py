"""Deterministic opportunity scoring (spec section 16). The AI never sets the final number:
categorical AI outputs are mapped through fixed tables; everything else is measured data."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.core.util import D, ensure_utc
from anchorline.database.models import EventEvidence, EventPerformanceStatistic, NewsSource

RUBRIC_VERSION = "v1"
WEIGHTS = {
    "source_reliability": Decimal("0.15"), "evidence_strength": Decimal("0.15"),
    "financial_significance": Decimal("0.20"), "news_freshness": Decimal("0.10"),
    "market_context": Decimal("0.15"), "risk_reward": Decimal("0.10"), "liquidity": Decimal("0.10"),
    "historical_signal_performance": Decimal("0.05"),
}
MANDATORY = {"liquidity", "market_context", "financial_significance"}
CONSERVATIVE_MISSING = Decimal("0")  # missing data never receives a favourable score


def band(score: Decimal, eligible: int = 85) -> str:
    if score >= eligible:
        return "ELIGIBLE_FOR_RISK_REVIEW"
    if score >= 70:
        return "MONITOR"
    if score >= 55:
        return "LOW_PRIORITY_MONITOR"
    return "REJECT"


def freshness_score(published: datetime | None, now: datetime) -> Decimal | None:
    if published is None:
        return None
    h = (now - ensure_utc(published)).total_seconds() / 3600
    for lim, sc in ((2, 100), (6, 85), (12, 70), (24, 55), (48, 35)):
        if h <= lim:
            return D(sc)
    return D(0)


def score_opportunity(s: Session, snapshot: dict, analyses: dict, now: datetime, eligible_threshold: int = 85) -> dict:
    crit: dict[str, dict] = {}
    missing: list[str] = []

    def put(name: str, value, basis: str):
        if value is None:
            missing.append(name)
            crit[name] = {"score": str(CONSERVATIVE_MISSING), "basis": basis + " (missing -> conservative 0)", "missing": True}
        else:
            crit[name] = {"score": str(D(value)), "basis": basis, "missing": False}

    ev_rows = s.execute(select(EventEvidence, NewsSource).join(NewsSource, NewsSource.source_id == EventEvidence.source_id)
                        .where(EventEvidence.event_id == snapshot["event_id"])).all()
    non_synd = [(e, src) for e, src in ev_rows if e.role != "SYNDICATED"]
    put("source_reliability", max((src.factual_reliability for _, src in non_synd), default=None),
        "max current factual reliability among non-syndicated sources")
    primary = any(e.role == "PRIMARY" for e, _ in non_synd)
    indep = len({src.ownership_group for _, src in non_synd if src.source_category != "UNVERIFIED_COMMENTARY"})
    n_facts = len(snapshot.get("verified_facts", []))
    ev_strength = (90 if primary else 85 if indep >= 3 else 75 if indep == 2 else 40) if n_facts else 0
    put("evidence_strength", ev_strength, f"primary={primary}, independent_groups={indep}, verified_facts={n_facts}")
    fin = analyses["financial"]
    put("financial_significance", {"HIGH": 90, "MEDIUM": 65, "LOW": 30, "NOT_MATERIAL": 0}[fin["financial_significance"]],
        f"financial analyst category {fin['financial_significance']}")
    put("news_freshness", freshness_score(min((ensure_utc(e.published_at) for e, _ in non_synd if e.published_at), default=None), now),
        "hours since earliest independent publication")
    mkt = analyses["market"]
    mc = {"UNLIKELY": 85, "PARTIAL": 60, "LIKELY": 25, "UNKNOWN": 40}[mkt["possible_pricing_in"]]
    bchg = snapshot.get("market_context", {}).get("benchmark_change_pct")
    if bchg is not None and D(bchg) <= Decimal("-1.5"):
        mc -= 15
    if mkt["directional_hypothesis"] != "UP":
        mc = min(mc, 20)
    put("market_context", None if snapshot.get("market_snapshot_id") is None else mc,
        f"pricing-in {mkt['possible_pricing_in']}, benchmark change {bchg}%, hypothesis {mkt['directional_hypothesis']}")
    risk = analyses["ai_risk"]
    rr = {"LOW": 85, "MEDIUM": 65, "HIGH": 35}[risk["risk_level"]]
    if analyses["decision"].get("uncertainty_level") == "HIGH":
        rr -= 20
    put("risk_reward", rr, f"analytical risk level {risk['risk_level']}, decision uncertainty {analyses['decision'].get('uncertainty_level')}")
    liq = snapshot.get("liquidity_context", {})
    if liq.get("insufficient_data"):
        liq_score = None
    elif not liq.get("adequate"):
        liq_score = 20
    else:
        tight = liq["spread_bps"] is not None and D(liq["spread_bps"]) <= 10
        deep = liq["avg_daily_volume_20d"] >= 5 * liq["min_adv"]
        liq_score = 100 if tight and deep else 80
    put("liquidity", liq_score, f"ADV {liq.get('avg_daily_volume_20d')}, spread {liq.get('spread_bps')}bps")
    stat = s.get(EventPerformanceStatistic, snapshot.get("event_type", "OTHER"))
    srcs = [src for _, src in non_synd]
    usefulness = sum((src.signal_usefulness for src in srcs), Decimal("0")) / len(srcs) if srcs else D(50)
    if stat is None or stat.sample_count < 3:
        hist = (D(50) + usefulness) / 2  # conservative prior until >= 3 observations
        basis = f"limited sample ({stat.sample_count if stat else 0}); prior 50 blended with source usefulness {usefulness:.1f}"
    else:
        hist = max(D(0), min(D(100), D(50) + stat.average_return * 1000))
        hist = (hist + usefulness) / 2
        basis = f"event-type avg return {stat.average_return} over {stat.sample_count} trades; usefulness {usefulness:.1f}"
    put("historical_signal_performance", hist.quantize(Decimal("0.01")), basis)
    total = sum((D(crit[k]["score"]) * w for k, w in WEIGHTS.items()), Decimal("0")).quantize(Decimal("0.01"))
    mandatory_missing = sorted(MANDATORY & set(missing))
    b = "REJECT" if mandatory_missing else band(total, eligible_threshold)
    return {"criteria": crit, "weights": {k: str(v) for k, v in WEIGHTS.items()}, "weighted_score": total,
            "band": b, "missing": missing, "mandatory_missing": mandatory_missing, "rubric_version": RUBRIC_VERSION,
            "note": "Score is a rubric ranking, not a calibrated probability of profit."}
