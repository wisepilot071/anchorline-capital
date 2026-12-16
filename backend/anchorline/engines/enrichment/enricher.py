"""Financial data enrichment engine (spec section 12).

Produces one immutable, versioned EnrichedFinancialEvent snapshot per opportunity; every
downstream agent receives exactly that snapshot (same snapshot_version).
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.database.base import research_checkpoint
from anchorline.core.util import D, NY, ensure_utc, new_id, sha256_text
from anchorline.database.audit import audit, emit, jsonable, transition
from anchorline.database.models import (
    DecisionLearningCase, EventEvidence, EventPerformanceStatistic, FinancialEvent, FundamentalSnapshot, HistoricalBar,
    MarketSnapshot, NewsArticle, NewsSource, Opportunity,
)
from anchorline.domain.states import WORKFLOW_TRANSITIONS
from anchorline.engines.reliability.ops import record_usage
from anchorline.scheduler.calendar import market_state
from anchorline.schemas.contracts import EnrichedFinancialEvent, Fact


def benchmark_ticker(mode: str) -> str:
    return "SIMSPY" if mode == "SIMULATION" else "SPY"


def validate_quote(q, now: datetime, max_age_s: int, mkt_state: str) -> dict:
    checks = {}
    checks["has_price"] = q.last is not None or (q.bid is not None and q.ask is not None)
    checks["nonnegative"] = all(x is None or x >= 0 for x in (q.bid, q.ask, q.last))
    checks["bid_le_ask"] = q.bid is None or q.ask is None or q.bid <= q.ask
    ts = ensure_utc(q.timestamp)
    age = (now - ts).total_seconds() if ts else None
    checks["timestamp_present"] = ts is not None
    checks["not_future"] = ts is None or ts <= now + timedelta(seconds=5)
    checks["fresh"] = age is not None and age <= max_age_s
    checks["age_seconds"] = age
    checks["market_state"] = mkt_state
    checks["feed"] = q.feed
    checks["feed_realtime"] = q.realtime
    checks["feed_limitation"] = ("IEX single-venue feed (not consolidated SIP)" if q.feed == "iex"
                                 else "15-minute delayed" if q.feed == "delayed_sip" else None)
    valid_struct = all(checks[k] for k in ("has_price", "nonnegative", "bid_le_ask", "timestamp_present", "not_future"))
    checks["usable_for_execution"] = valid_struct and checks["fresh"] and mkt_state == "OPEN"
    checks["structurally_valid"] = valid_struct
    return checks


class EnrichmentEngine:
    component = "enrichment_engine"

    def __init__(self, ctx):
        self.ctx = ctx

    def _validate_ticker(self, ticker: str) -> dict:
        v = {"ticker": ticker, "in_official_registry": False, "broker_asset": False, "tradable": False,
             "asset_class": None, "exchange": None, "company_name": None}
        try:
            tm = self.ctx.filings.ticker_map()
            info = tm.get(ticker)
            v["in_official_registry"] = info is not None
            v["company_name"] = info["name"] if info else None
            v["registry_cik"] = info["cik"] if info else None
        except Exception as exc:  # noqa: BLE001
            v["registry_error"] = str(exc)[:200]
        try:
            a = self.ctx.broker.get_asset(ticker)
            if a:
                v.update(broker_asset=True, tradable=a.tradable and a.status == "active",
                         asset_class=a.asset_class, exchange=a.exchange, fractionable=a.fractionable,
                         broker_name=a.name, sector=a.sector)
        except Exception as exc:  # noqa: BLE001
            v["broker_error"] = str(exc)[:200]
        v["valid"] = bool(v["in_official_registry"] and v["broker_asset"] and v["tradable"]
                          and v["asset_class"] == "us_equity")
        return v

    def _history(self, s: Session, ticker: str, today) -> dict:
        start = today - timedelta(days=45)
        md = self.ctx.market_data
        if self.ctx.mode == "PAPER" and getattr(md, "feed", None) == "iex":
            # Historical SIP captures market-wide volume. Live prices remain on IEX.
            from copy import copy
            md = copy(md)
            md.feed = "sip"
        try:
            bars = md.daily_bars(ticker, start, today - timedelta(days=1))
        except Exception:
            if md is self.ctx.market_data:
                raise
            md = self.ctx.market_data
            bars = md.daily_bars(ticker, start, today - timedelta(days=1))
        feed = getattr(md, "feed", "simulated")
        existing = set(s.scalars(select(HistoricalBar.bar_date).where(
            HistoricalBar.ticker == ticker, HistoricalBar.feed == feed, HistoricalBar.bar_date >= start)))
        for b in bars:
            if b.day not in existing:
                existing.add(b.day)
                s.add(HistoricalBar(ticker=ticker, bar_date=b.day, open=b.open, high=b.high, low=b.low,
                                    close=b.close, volume=b.volume, feed=feed))
        bars = [b for b in bars if b.day < today][-21:]
        if len(bars) < 6:
            return {"available": False, "bars": len(bars)}
        from anchorline.scheduler.calendar import sessions
        from .breakout import window
        dates = [ss.day for ss in sessions(s, today - timedelta(days=25), today - timedelta(days=1))][-7:]
        closes = [float(b.close) for b in bars]
        rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
        return {"available": True, "bars": len(bars), "seven_sessions": window(bars, dates, feed), "feed": feed, "previous_close": bars[-1].close, "last_close_date": bars[-1].day.isoformat(),
                "avg_daily_volume_20d": int(sum(b.volume for b in bars[-20:]) / min(20, len(bars))),
                "volatility_20d_pct": round(statistics.pstdev(rets) * 100, 3),
                "return_5d_pct": round((closes[-1] / closes[-6] - 1) * 100, 3)}

    def enrich_event(self, s: Session, event_id: str, *, refresh=False) -> Opportunity | None:
        ev = s.get(FinancialEvent, event_id)
        states = {"DATA_ENRICHED", "ENRICHMENT_FAILED"} if refresh else {"FINANCIAL_EVENT_CREATED"}
        if ev.workflow_state not in states or ev.verification_state != "VERIFIED":
            return None
        opp = s.execute(select(Opportunity).where(Opportunity.event_id == ev.event_id,
                                                  Opportunity.ticker == ev.ticker)).scalar_one_or_none()
        if refresh:
            if not opp or opp.workflow_state not in ("ENRICHMENT_FAILED", "OPPORTUNITY_MONITORING"):
                return None
            opp.rejection_codes = []
            opp.score = None
            opp.final_decision_id = None
        if opp is None:
            opp = Opportunity(event_id=ev.event_id, ticker=ev.ticker, workflow_state="FINANCIAL_EVENT_CREATED",
                              correlation_id=ev.correlation_id)
            s.add(opp)
            s.flush()
        for target in ("DATA_ENRICHING",):
            transition(s, ev, attr="workflow_state", new_state=target, table=WORKFLOW_TRANSITIONS, entity_type="EVENT",
                       entity_id=ev.event_id, component=self.component, correlation_id=ev.correlation_id)
            transition(s, opp, attr="workflow_state", new_state=target, table=WORKFLOW_TRANSITIONS,
                       entity_type="OPPORTUNITY", entity_id=opp.opportunity_id, component=self.component,
                       correlation_id=opp.correlation_id)
        now = self.ctx.now()
        today = now.astimezone(NY).date()
        missing: list[str] = []
        failures: list[str] = []
        tv = self._validate_ticker(ev.ticker)
        if not tv["valid"]:
            failures.append("TICKER_VALIDATION_FAILED")
        mstate = market_state(s, now)
        snap_row = None
        quote_dict: dict = {}
        try:
            q = self.ctx.market_data.latest_quote(ev.ticker)
            record_usage(s, provider=self.ctx.market_data.name, mode=self.ctx.mode, category="market_data", request_type="quote")
            checks = validate_quote(q, now, self.ctx.settings.MAX_QUOTE_AGE_SECONDS, mstate)
            hist = self._history(s, ev.ticker, today)
            prev_close = hist.get("previous_close")
            px = q.last or ((q.bid + q.ask) / 2 if q.bid and q.ask else None)
            chg = round((px / prev_close - 1) * 100, 3) if px and prev_close else None
            spread_bps = round((q.ask - q.bid) / ((q.ask + q.bid) / 2) * 10000, 2) if q.bid and q.ask else None
            snap_row = MarketSnapshot(ticker=ev.ticker, feed=q.feed, feed_is_realtime=q.realtime, bid=q.bid, ask=q.ask,
                                      last_price=px, quote_timestamp=q.timestamp, prev_close=prev_close,
                                      avg_daily_volume=hist.get("avg_daily_volume_20d"), tradable=tv.get("tradable", False),
                                      fractionable=tv.get("fractionable", False), validation=jsonable(checks),
                                      valid=checks["structurally_valid"])
            s.add(snap_row)
            s.flush()
            quote_dict = {"snapshot_id": snap_row.snapshot_id, "bid": q.bid, "ask": q.ask, "last": px,
                          "quote_timestamp": q.timestamp, "prev_close": prev_close, "session_change_pct": chg,
                          "spread_bps": spread_bps, "validation": checks}
            if not checks["structurally_valid"]:
                failures.append("MARKET_DATA_INVALID")
            if not checks["fresh"]:
                missing.append("fresh_quote (execution will require a fresh quote)")
            if prev_close is None:
                missing.append("previous_close")
        except Exception as exc:  # noqa: BLE001
            failures.append("MARKET_DATA_UNAVAILABLE")
            hist = {"available": False, "error": str(exc)[:200]}
        if not hist.get("available"):
            missing.append("historical_bars")
        try:
            fnd = self.ctx.fundamentals.fundamentals(ev.ticker)
            record_usage(s, provider=self.ctx.fundamentals.name, mode=self.ctx.mode, category="fundamentals", request_type="fundamentals")
            s.add(FundamentalSnapshot(ticker=ev.ticker, cik=fnd.get("cik"), data=jsonable(fnd.get("data", {})),
                                      missing=fnd.get("missing", []), source=fnd.get("source", self.ctx.fundamentals.name)))
            missing += [f"fundamentals.{m}" for m in fnd.get("missing", [])]
        except Exception as exc:  # noqa: BLE001
            fnd = {"available": False, "error": str(exc)[:200]}
            missing.append("fundamentals")
        bench = benchmark_ticker(self.ctx.mode)
        mctx: dict = {"benchmark": bench, "sector_benchmark": None,
                      "sector_note": "sector benchmark mapping unavailable; not inferred"}
        try:
            bq = self.ctx.market_data.latest_quote(bench)
            bh = self._history(s, bench, today)
            bprev = bh.get("previous_close")
            bpx = bq.last
            mctx["benchmark_change_pct"] = round((bpx / bprev - 1) * 100, 3) if bpx and bprev else None
            mctx["benchmark_return_5d_pct"] = bh.get("return_5d_pct")
            if quote_dict.get("session_change_pct") is not None and mctx["benchmark_change_pct"] is not None:
                mctx["company_specific_move_pct"] = round(D(quote_dict["session_change_pct"]) - D(mctx["benchmark_change_pct"]), 3)
            mctx["causality_note"] = "relative move is descriptive only; causality not assumed"
        except Exception as exc:  # noqa: BLE001
            mctx["error"] = str(exc)[:200]
            missing.append("benchmark_context")
        if self.ctx.mode == "PAPER" and mstate == "OPEN":
            from anchorline.scheduler.calendar import session_on
            try:
                tape = self.ctx.market_data.session_tape(ev.ticker, session_on(s, today).open_utc, now)
                mctx.update(tape)
                if not tape:
                    missing.append("session_vwap")
            except Exception:
                missing.append("session_vwap")
        s_ = self.ctx.settings
        if self.ctx.mode == "PAPER":
            from .breakout import assess
            mctx["breakout_7"] = assess(hist.get("seven_sessions") or {}, mctx, now, mstate == "OPEN")
        adv = hist.get("avg_daily_volume_20d")
        spread = quote_dict.get("spread_bps")
        liq = {"avg_daily_volume_20d": adv, "spread_bps": spread, "min_adv": s_.MIN_AVG_DAILY_VOLUME,
               "max_spread_bps": s_.MAX_SPREAD_BPS, "tradable": tv.get("tradable", False), "market_state": mstate}
        liq["insufficient_data"] = adv is None or spread is None
        liq["adequate"] = bool(not liq["insufficient_data"] and adv >= s_.MIN_AVG_DAILY_VOLUME
                               and spread <= s_.MAX_SPREAD_BPS and liq["tradable"])
        if liq["insufficient_data"]:
            missing.append("liquidity_data")
        evidence = []
        for e, a, src in s.execute(select(EventEvidence, NewsArticle, NewsSource)
                                   .join(NewsArticle, NewsArticle.news_id == EventEvidence.news_id)
                                   .join(NewsSource, NewsSource.source_id == EventEvidence.source_id)
                                   .where(EventEvidence.event_id == ev.event_id, EventEvidence.valid.is_(True))).all():
            evidence.append({"evidence_id": e.evidence_id, "url": a.canonical_url, "publisher": src.publisher_name,
                             "source_id": src.source_id, "role": e.role, "category": src.source_category,
                             "published_at": ensure_utc(a.published_at).isoformat() if a.published_at else None,
                             "excerpt": a.extracted_content[:1500]})
        learning = self._learning_context(s, ev.event_type, now, [e["source_id"] for e in evidence])
        facts = [Fact(**f) for f in (ev.facts or {}).get("verified_facts", [])]
        body = dict(event_id=ev.event_id, event_type=ev.event_type, title=ev.title, verified_facts=facts,
                    evidence_ids=[e["evidence_id"] for e in evidence], evidence=evidence, ticker=ev.ticker,
                    ticker_validation=tv, market_snapshot_id=snap_row.snapshot_id if snap_row else None,
                    market_snapshot=quote_dict, historical_context=hist, fundamentals=fnd, market_context=mctx,
                    liquidity_context=liq, learning_context=learning, missing_data=sorted(set(missing)),
                    enrichment_timestamp=now,
                    data_quality_status="INSUFFICIENT" if failures else ("PARTIAL" if missing else "COMPLETE"))
        version = sha256_text(json.dumps(jsonable({k: v for k, v in body.items() if k != "verified_facts"}) | {
            "facts": [f.model_dump() for f in facts]}, sort_keys=True, default=str))[:32]
        snapshot = EnrichedFinancialEvent(snapshot_version=version, **body)
        opp.enriched_snapshot = jsonable(snapshot.model_dump())
        opp.snapshot_version = version
        opp.market_snapshot_id = snapshot.market_snapshot_id
        if failures:
            opp.rejection_codes = failures
            for ent, et, eid in ((ev, "EVENT", ev.event_id), (opp, "OPPORTUNITY", opp.opportunity_id)):
                transition(s, ent, attr="workflow_state", new_state="ENRICHMENT_FAILED", table=WORKFLOW_TRANSITIONS,
                           entity_type=et, entity_id=eid, component=self.component, correlation_id=ev.correlation_id,
                           reason=",".join(failures))
        else:
            for ent, et, eid in ((ev, "EVENT", ev.event_id), (opp, "OPPORTUNITY", opp.opportunity_id)):
                transition(s, ent, attr="workflow_state", new_state="DATA_ENRICHED", table=WORKFLOW_TRANSITIONS,
                           entity_type=et, entity_id=eid, component=self.component, correlation_id=ev.correlation_id)
            emit(s, event_type="OPPORTUNITY_ENRICHED", entity_id=opp.opportunity_id, producer=self.component,
                 correlation_id=opp.correlation_id, payload={"snapshot_version": version})
        audit(s, component=self.component, action="ENRICHMENT", entity_type="OPPORTUNITY", entity_id=opp.opportunity_id,
              correlation_id=opp.correlation_id, success=not failures, reason_code=failures[0] if failures else None,
              details={"missing": missing, "snapshot_version": version, "data_quality": snapshot.data_quality_status})
        s.flush()
        return opp

    def _learning_context(self, s: Session, event_type: str, now: datetime, source_ids: list[str]) -> dict:
        """Feedback loops 1-3 inputs. Only outcomes already known at ``now`` (no look-ahead)."""
        cases = s.execute(select(DecisionLearningCase).where(DecisionLearningCase.event_type == event_type,
                                                             DecisionLearningCase.available_from <= now)
                          .order_by(DecisionLearningCase.available_from.desc()).limit(5)).scalars().all()
        stat = s.get(EventPerformanceStatistic, event_type)
        srcs = s.execute(select(NewsSource).where(NewsSource.source_id.in_(source_ids))).scalars().all() if source_ids else []
        return {
            "similar_past_cases": [{"ticker": c.ticker, "hypothesis": c.directional_hypothesis,
                                    "outcome_return": str(c.outcome_return), "error_category": c.error_category,
                                    "shortcomings": c.shortcomings} for c in cases],
            "past_cases_note": "historical cases are context only, not proof of future outcomes",
            "event_type_stats": {"sample_count": stat.sample_count, "average_return": str(stat.average_return),
                                 "uncertainty": stat.uncertainty} if stat else {"sample_count": 0, "uncertainty": "NO_HISTORY"},
            "sources": [{"source_id": x.source_id, "publisher": x.publisher_name,
                         "factual_reliability": str(x.factual_reliability), "signal_usefulness": str(x.signal_usefulness),
                         "samples": str(x.signal_sample_count)} for x in srcs],
        }

    def run(self, s: Session) -> list[str]:
        ids = s.execute(select(FinancialEvent.event_id).where(FinancialEvent.workflow_state == "FINANCIAL_EVENT_CREATED",
                                                              FinancialEvent.verification_state == "VERIFIED")).scalars().all()
        out = []
        for eid in ids:
            opp = self.enrich_event(s, eid)
            if self.ctx.mode == "PAPER":
                research_checkpoint(s)
            if opp:
                out.append(opp.opportunity_id)
        now = self.ctx.now()
        if market_state(s, now) == "OPEN":
            from anchorline.scheduler.calendar import session_on
            opened = session_on(s, now.astimezone(NY).date()).open_utc
            pending = s.execute(select(Opportunity).join(FinancialEvent, FinancialEvent.event_id == Opportunity.event_id)
                .where(Opportunity.workflow_state.in_(["OPPORTUNITY_MONITORING", "ENRICHMENT_FAILED"]),
                       Opportunity.updated_at < opened, FinancialEvent.verification_state == "VERIFIED",
                       FinancialEvent.event_timestamp >= now - timedelta(hours=self.ctx.settings.NEWS_FRESHNESS_HOURS))
                .order_by(Opportunity.updated_at).limit(20)).scalars().all()
            if self.ctx.mode == "PAPER" and not pending:
                from anchorline.database.models import DecisionProposal, Position
                # Revisit a bounded number of watches with new prices, never override a skip.
                pending = s.scalars(select(Opportunity)
                    .join(DecisionProposal, DecisionProposal.decision_id == Opportunity.final_decision_id)
                    .join(FinancialEvent, FinancialEvent.event_id == Opportunity.event_id)
                    .where(DecisionProposal.proposed_action == "MONITOR",
                           Opportunity.workflow_state == "OPPORTUNITY_MONITORING",
                           Opportunity.updated_at <= now - timedelta(minutes=30),
                           Opportunity.ticker.not_in(select(Position.ticker).where(Position.status != "CLOSED")),
                           FinancialEvent.verification_state == "VERIFIED",
                           FinancialEvent.event_timestamp >= now - timedelta(hours=self.ctx.settings.NEWS_FRESHNESS_HOURS))
                    .order_by(Opportunity.updated_at).limit(2)).all()
            for old in pending:
                if old.workflow_state == "ENRICHMENT_FAILED" and not set(old.rejection_codes or []) <= {
                        "MARKET_DATA_INVALID", "MARKET_DATA_UNAVAILABLE"}:
                    continue
                refreshed = self.enrich_event(s, old.event_id, refresh=True)
                if refreshed:
                    out.append(refreshed.opportunity_id)
                if self.ctx.mode == "PAPER":
                    research_checkpoint(s)
        return out


__all__ = ["EnrichmentEngine", "validate_quote", "benchmark_ticker", "new_id", "Decimal"]
