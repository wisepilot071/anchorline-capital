"""Read-only dashboard API (spec 30-36).

* Access: no login page. Picking a view (`/api/auth/view`) returns an HMAC-signed, expiring, role-scoped
  bearer token. Set OPEN_DASHBOARD_ACCESS=false to turn this off; the password login endpoint remains for API clients.
* Authorization is enforced HERE, not in the frontend: every route declares its roles, and
  FAMILY_VIEWER users can only ever receive their own family's figures.
* There is deliberately no endpoint that places trades, edits policy or overrides the system
  (no manual intervention); policy changes arrive only through authenticated email.
* Secrets never appear in responses; errors are generic.
"""
from __future__ import annotations

import time
from collections import defaultdict, deque
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Iterable, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from anchorline.core.config import PERMANENT, get_settings
from anchorline.core.security import issue_token, verify_password, verify_token
from anchorline.core.util import NY, ensure_utc, utcnow
from anchorline.database.audit import verify_audit_chain
from anchorline.database.base import SessionLocal
from anchorline.database.models import (
    AgentAnalysis, ApiUsage, AuditEvent, BrokerFill, BrokerOrder, CapitalReservation, CompletedTrade, CriticReview,
    DecisionLearningCase, DecisionProposal, EmailCommand, EmailMessage, EmailReport, EventEvidence,
    EventPerformanceStatistic, ExecutionQualityStatistic, Family, FinancialEvent, LotClosure, NewsArticle, NewsSource,
    Opportunity, OpportunityScore, OrderIntent, PolicyChange, PolicyVersion, Position, PositionLot, ProviderHealth,
    RiskCheck, ScheduledJob, SourceLearningUpdate, SystemCost, SystemIncident, SystemMeta, TradeEvaluation, User,
    WorkerHeartbeat, WorkflowTransition,
)
from anchorline.domain.policy import get_active_policy
from anchorline.engines.reliability.ops import daily_cost, safe_mode
from anchorline.engines.reporting import metrics as M

ROLES = {"INVESTMENT_HEAD", "FAMILY_VIEWER", "EXECUTIVE_VIEWER"}
MAX_BODY_BYTES = 64 * 1024
STALE_SNAPSHOT_SECONDS = 15 * 60


# ------------------------------------------------------------------ serialisation
def ser(v):
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, datetime):
        return ensure_utc(v).isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: ser(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [ser(x) for x in v]
    return v


HIDDEN = {"password_hash", "body_raw"}


def row(o, exclude: Iterable[str] = ()) -> dict:
    ex = HIDDEN | set(exclude)
    return {c.key: ser(getattr(o, c.key)) for c in o.__table__.columns if c.key not in ex}


def rows(objs, exclude: Iterable[str] = ()) -> list[dict]:
    return [row(o, exclude) for o in objs]


# ------------------------------------------------------------------ rate limiting
class RateLimiter:
    def __init__(self):
        self.hits: dict[str, deque] = defaultdict(deque)

    def allow(self, key: str, limit: int, window: float = 60.0) -> bool:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


# ------------------------------------------------------------------ auth
class ViewBody(BaseModel):
    view: Literal["head", "executive", "family"]
    family_id: str | None = Field(default=None, max_length=64)


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


def get_db():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def current_user(request: Request) -> dict:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(401, "authentication required")
    claims = verify_token(get_settings().APP_SECRET_KEY, auth[7:].strip())
    if not claims or claims.get("role") not in ROLES:
        raise HTTPException(401, "invalid or expired token")
    return claims


def require(*roles: str):
    def dep(user: dict = Depends(current_user)) -> dict:
        if user["role"] not in roles:
            raise HTTPException(403, "not permitted for this role")
        return user
    return dep


HEAD = require("INVESTMENT_HEAD")
EXEC = require("INVESTMENT_HEAD", "EXECUTIVE_VIEWER")
ANY = require("INVESTMENT_HEAD", "EXECUTIVE_VIEWER", "FAMILY_VIEWER")


def environment_label(s: Session) -> str:
    m = s.get(SystemMeta, "environment")
    return m.value if m else get_settings().RUN_MODE


def reference_now(s: Session):
    """Real time in PAPER mode. In SIMULATION the API process does not share the simulated clock, so
    it anchors "now" to the latest simulated activity (audit log) — clearly labelled in responses."""
    if environment_label(s) != "SIMULATION":
        return utcnow()
    last = s.execute(select(func.max(AuditEvent.timestamp))).scalar()
    return ensure_utc(last) if last else utcnow()


def freshness(s: Session) -> dict:
    snap = M.latest_snapshot(s)
    now = reference_now(s)
    age = (now - ensure_utc(snap.taken_at)).total_seconds() if snap else None
    return {"server_time": utcnow().isoformat(), "reference_time": now.isoformat(),
            "reference_clock": "SIMULATED" if environment_label(s) == "SIMULATION" else "REAL", "snapshot_at": ser(snap.taken_at) if snap else None,
            "snapshot_age_seconds": int(age) if age is not None else None,
            "stale": age is None or age > STALE_SNAPSHOT_SECONDS,
            "latest_audit_id": s.execute(select(func.max(AuditEvent.audit_id))).scalar() or 0}


# ------------------------------------------------------------------ app
def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Anchorline Capital API", version="1.0.0", docs_url=None if settings.APP_ENV == "production" else "/api/docs",
                  redoc_url=None, openapi_url=None if settings.APP_ENV == "production" else "/api/openapi.json")
    limiter = RateLimiter()
    app.state.limiter = limiter
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()],
                       allow_credentials=False, allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])

    @app.middleware("http")
    async def guard(request: Request, call_next):
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_BODY_BYTES:
            return JSONResponse({"detail": "request too large"}, status_code=413)
        ip = request.client.host if request.client else "unknown"
        if not limiter.allow(f"all:{ip}", 600):
            return JSONResponse({"detail": "rate limit exceeded"}, status_code=429)
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(Exception)
    async def generic_error(request: Request, exc: Exception):  # never leak internals or secrets
        return JSONResponse({"detail": "internal error"}, status_code=500)

    # ---------------- health
    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/ready")
    def ready(s: Session = Depends(get_db)):
        try:
            env = environment_label(s)
            hb = [w for w in s.scalars(select(WorkerHeartbeat)) if w.status != "STOPPED"
                  and (utcnow() - ensure_utc(w.last_heartbeat)).total_seconds() < 120]
            return {"status": "ready", "environment": env, "workers": len(hb)}
        except Exception:  # noqa: BLE001
            return JSONResponse({"status": "not_ready"}, status_code=503)

    # ---------------- auth
    @app.post("/api/auth/login")
    def login(body: LoginBody, request: Request, s: Session = Depends(get_db)):
        ip = request.client.host if request.client else "unknown"
        if not limiter.allow(f"login:{ip}", 10) or not limiter.allow(f"login-user:{body.username.lower()}", 10):
            raise HTTPException(429, "too many attempts")
        u = s.execute(select(User).where(User.username == body.username.lower())).scalar_one_or_none()
        if u is None or u.role not in ROLES or not verify_password(body.password, u.password_hash):
            raise HTTPException(401, "invalid credentials")
        token = issue_token(get_settings().APP_SECRET_KEY, {"sub": u.username, "role": u.role, "family_id": u.family_id})
        return {"token": token, "role": u.role, "username": u.username, "family_id": u.family_id}

    # Password-free access: the dashboards have no login page. Picking a view returns a signed session
    # scoped to that role, so the backend still enforces read-only access and per-family data scoping.
    @app.get("/api/auth/views")
    def views(request: Request, s: Session = Depends(get_db)):
        if not get_settings().OPEN_DASHBOARD_ACCESS:
            raise HTTPException(404, "not available")
        fams = s.execute(select(Family).order_by(Family.code)).scalars().all()
        return {"families": [{"family_id": f.family_id, "name": f.display_name} for f in fams]}

    @app.post("/api/auth/view")
    def open_view(body: ViewBody, request: Request, s: Session = Depends(get_db)):
        if not get_settings().OPEN_DASHBOARD_ACCESS:
            raise HTTPException(404, "not available")
        ip = request.client.host if request.client else "unknown"
        if not limiter.allow(f"view:{ip}", 60):
            raise HTTPException(429, "too many requests")
        if body.view == "head":
            claims = {"sub": "Investment head", "role": "INVESTMENT_HEAD", "family_id": None}
        elif body.view == "executive":
            claims = {"sub": "Owner", "role": "EXECUTIVE_VIEWER", "family_id": None}
        else:
            fam = s.get(Family, body.family_id) if body.family_id else None
            if fam is None:
                raise HTTPException(404, "unknown family")
            claims = {"sub": fam.display_name, "role": "FAMILY_VIEWER", "family_id": fam.family_id}
        token = issue_token(get_settings().APP_SECRET_KEY, claims)
        return {"token": token, "role": claims["role"], "username": claims["sub"], "family_id": claims["family_id"]}

    @app.get("/api/auth/me")
    def me(user: dict = Depends(ANY), s: Session = Depends(get_db)):
        return {"username": user["sub"], "role": user["role"], "family_id": user.get("family_id"),
                "environment": environment_label(s)}

    @app.get("/api/sync")
    def sync(user: dict = Depends(ANY), s: Session = Depends(get_db)):
        return {**freshness(s), "environment": environment_label(s), "safe_mode": safe_mode(s).get("active", False)}

    # ---------------- executive (Mr Anand)
    @app.get("/api/executive/summary")
    def executive(user: dict = Depends(EXEC), s: Session = Depends(get_db)):
        summ = M.portfolio_summary(s)
        incidents = s.execute(select(func.count()).select_from(SystemIncident).where(SystemIncident.status == "OPEN",
                                                                                      SystemIncident.severity.in_(["HIGH", "CRITICAL"]))).scalar()
        reports = s.execute(select(EmailReport).where(EmailReport.report_type == "DAILY").order_by(EmailReport.generated_at.desc()).limit(5)).scalars().all()
        today = reference_now(s).astimezone(NY).date()
        return {"environment": environment_label(s), "freshness": freshness(s), "summary": summ,
                "equity_curve": M.equity_curve(s), "holdings": M.holdings(s),
                "recent_trades": rows(s.execute(select(CompletedTrade).order_by(CompletedTrade.exit_at.desc()).limit(10)).scalars()),
                "open_high_incidents": incidents, "safe_mode": safe_mode(s),
                "policy": row(get_active_policy(s)), "cost_today": ser(daily_cost(s, today)),
                "reports": [{"key": r.report_key, "date": ser(r.report_date), "status": r.delivery_status} for r in reports],
                "permanent_rules": {"paper_trading_only": True, "max_stock_exposure_pct": "10", "max_holding_sessions": 3,
                                    "initial_capital": str(PERMANENT.initial_portfolio_usd)}}

    # ---------------- family viewer (scoped in backend)
    def _family_view(s: Session, family_id: str) -> dict:
        fam = s.get(Family, family_id)
        if fam is None:
            raise HTTPException(404, "family not found")
        alloc = M.family_allocations(s)
        mine = next((f for f in alloc["families"] if f["family_id"] == family_id), None)
        return {"environment": environment_label(s), "freshness": freshness(s), "basis": alloc["basis"],
                "sum_validated": alloc["sum_validated"], "family": {"code": fam.code, "display_name": fam.display_name},
                "allocation": mine,
                "equity_curve_share": [{"t": p["t"], "value": str((Decimal(p["equity"]) / M.FAMILY_COUNT).quantize(Decimal("0.01")))}
                                       for p in M.equity_curve(s)],
                "recent_trades": [{"ticker": t.ticker, "exit_at": ser(t.exit_at), "return": str(t.realized_return),
                                   "pnl_share": str((t.realized_pnl / M.FAMILY_COUNT).quantize(Decimal("0.01"))),
                                   "exit_reason": t.exit_reason}
                                  for t in s.execute(select(CompletedTrade).order_by(CompletedTrade.exit_at.desc()).limit(20)).scalars()]}

    @app.get("/api/family/me")
    def family_me(user: dict = Depends(require("FAMILY_VIEWER")), s: Session = Depends(get_db)):
        if not user.get("family_id"):
            raise HTTPException(403, "no family assigned")
        return _family_view(s, user["family_id"])

    @app.get("/api/family/{family_id}")
    def family_any(family_id: str, user: dict = Depends(ANY), s: Session = Depends(get_db)):
        if user["role"] == "FAMILY_VIEWER" and user.get("family_id") != family_id:
            raise HTTPException(403, "family viewers may only see their own family")
        if user["role"] == "EXECUTIVE_VIEWER":
            raise HTTPException(403, "not permitted for this role")
        return _family_view(s, family_id)

    @app.get("/api/families")
    def families(user: dict = Depends(HEAD), s: Session = Depends(get_db)):
        return M.family_allocations(s)

    # ---------------- Karthik: overview
    @app.get("/api/head/overview")
    def overview(user: dict = Depends(HEAD), s: Session = Depends(get_db)):
        pv = get_active_policy(s)
        summ = M.portfolio_summary(s)
        eq = Decimal(summ["equity"]) if summ["equity"] else None
        counts = dict(s.execute(select(Opportunity.workflow_state, func.count()).group_by(Opportunity.workflow_state)).all())
        return {"environment": environment_label(s), "freshness": freshness(s), "summary": summ,
                "holdings": M.holdings(s), "exposure": M.exposure(s, eq), "policy": row(pv), "safe_mode": safe_mode(s),
                "pipeline_counts": counts,
                "incidents": rows(s.execute(select(SystemIncident).where(SystemIncident.status == "OPEN")
                                            .order_by(SystemIncident.detected_at.desc()).limit(20)).scalars()),
                "equity_curve": M.equity_curve(s), "drawdown": M.drawdown(s), "realized": M.trade_stats(s)["realized_series"]}

    @app.get("/api/head/intelligence")
    def intelligence(user: dict = Depends(HEAD), s: Session = Depends(get_db), limit: int = 100):
        limit = max(1, min(limit, 500))
        events = s.execute(select(FinancialEvent).order_by(FinancialEvent.created_at.desc()).limit(limit)).scalars().all()
        out = []
        for e in events:
            ev = s.execute(select(EventEvidence, NewsArticle, NewsSource).join(NewsArticle, NewsArticle.news_id == EventEvidence.news_id)
                           .join(NewsSource, NewsSource.source_id == NewsArticle.source_id).where(EventEvidence.event_id == e.event_id)).all()
            out.append({**row(e), "evidence": [{"role": x.role, "valid": x.valid, "url": a.canonical_url, "headline": a.headline,
                                                 "publisher": src.publisher_name, "published_at": ser(a.published_at)}
                                                for x, a, src in ev]})
        arts = s.execute(select(NewsArticle).order_by(NewsArticle.discovered_at.desc()).limit(limit)).scalars().all()
        return {"events": out, "articles": rows(arts, exclude=("extracted_content",))}

    @app.get("/api/head/pipeline")
    def pipeline(user: dict = Depends(HEAD), s: Session = Depends(get_db), limit: int = 200):
        opps = s.execute(select(Opportunity).order_by(Opportunity.updated_at.desc()).limit(max(1, min(limit, 500)))).scalars().all()
        ids = [o.final_decision_id for o in opps if o.final_decision_id]
        decisions = {d.decision_id: d for d in s.scalars(select(DecisionProposal).where(
            DecisionProposal.decision_id.in_(ids)))} if ids else {}
        result = rows(opps, exclude=("enriched_snapshot",))
        for item in result:
            decision = decisions.get(item.get("final_decision_id"))
            if decision:
                item.update(proposed_action=decision.proposed_action,
                            decision_rationale=(decision.payload or {}).get("decision_rationale"))
        from anchorline.scheduler.calendar import current_or_next_session
        now = reference_now(s)
        session = current_or_next_session(s, now)
        market = {"as_of": now.isoformat(), "score_threshold": settings.SCORE_ELIGIBLE_THRESHOLD, "review": [], "approved": [], "submitted": []}
        if session:
            from anchorline.scheduler.calendar import sessions
            market["previous_sessions"] = [ss.day.isoformat() for ss in sessions(
                s, session.day - timedelta(days=25), session.day - timedelta(days=1))][-7:]
            market.update(opens=session.open_utc.isoformat(), closes=session.close_utc.isoformat())
            if settings.RECURRING_PAPER_SESSIONS and settings.RUN_MODE == "PAPER":
                market["exit_at"] = (session.close_utc - timedelta(minutes=settings.EXIT_BUFFER_MINUTES)).isoformat()
            if settings.PILOT_START_DATE <= session.day <= settings.trading_end:
                cutoff = max(now, session.open_utc) - timedelta(hours=settings.NEWS_FRESHNESS_HOURS)
                pending = s.execute(select(Opportunity.ticker, Opportunity.opportunity_id,
                    Opportunity.workflow_state, Opportunity.rejection_codes)
                    .join(FinancialEvent, FinancialEvent.event_id == Opportunity.event_id)
                    .where(Opportunity.workflow_state.in_(["OPPORTUNITY_MONITORING", "ENRICHMENT_FAILED"]),
                           Opportunity.updated_at < session.open_utc, FinancialEvent.verification_state == "VERIFIED",
                           FinancialEvent.event_timestamp >= cutoff)
                    .order_by(Opportunity.updated_at).limit(20))
                for ticker, oid, state, codes in pending:
                    retry = state == "ENRICHMENT_FAILED"
                    if retry and not set(codes or []) <= {"MARKET_DATA_INVALID", "MARKET_DATA_UNAVAILABLE"}:
                        continue
                    market["review"].append({"symbol": ticker, "id": oid, "retry": retry})
        for ticker, state in s.execute(select(OrderIntent.ticker, OrderIntent.state).distinct().where(
                OrderIntent.side == "buy", OrderIntent.purpose == "ENTRY",
                OrderIntent.state.in_(["RISK_APPROVED", "SUBMITTED", "ACCEPTED", "PARTIALLY_FILLED"]))):
            market["approved" if state == "RISK_APPROVED" else "submitted"].append(ticker)
        return {"opportunities": result, "market": market}

    @app.get("/api/head/decision/{opportunity_id}")
    def decision(opportunity_id: str, user: dict = Depends(HEAD), s: Session = Depends(get_db)):
        opp = s.get(Opportunity, opportunity_id)
        if opp is None:
            raise HTTPException(404, "not found")
        ev = s.get(FinancialEvent, opp.event_id)
        evidence = s.execute(select(EventEvidence, NewsArticle).join(NewsArticle, NewsArticle.news_id == EventEvidence.news_id)
                             .where(EventEvidence.event_id == opp.event_id)).all()
        intents = s.execute(select(OrderIntent).where(OrderIntent.opportunity_id == opportunity_id)).scalars().all()
        ids = [i.order_intent_id for i in intents]
        bos = s.execute(select(BrokerOrder).where(BrokerOrder.order_intent_id.in_(ids))).scalars().all() if ids else []
        fills = s.execute(select(BrokerFill).where(BrokerFill.broker_order_id.in_([b.broker_order_id for b in bos]))).scalars().all() if bos else []
        positions = s.execute(select(Position).where(Position.opportunity_id == opportunity_id)).scalars().all()
        pids = [p.position_id for p in positions]
        trades = s.execute(select(CompletedTrade).where(CompletedTrade.position_id.in_(pids))).scalars().all() if pids else []
        entity_ids = [opportunity_id, opp.event_id] + ids + pids
        return {
            "score_threshold": settings.SCORE_ELIGIBLE_THRESHOLD,
            "breakout_7": (opp.enriched_snapshot or {}).get("market_context", {}).get("breakout_7"),
            "opportunity": row(opp), "event": row(ev) if ev else None,
            "evidence": [{**row(x), "url": a.canonical_url, "headline": a.headline, "publication_time": ser(a.published_at),
                          "excerpt": a.extracted_content[:600]} for x, a in evidence],
            "agent_analyses": rows(s.execute(select(AgentAnalysis).where(AgentAnalysis.opportunity_id == opportunity_id)
                                             .order_by(AgentAnalysis.created_at)).scalars()),
            "proposals": rows(s.execute(select(DecisionProposal).where(DecisionProposal.opportunity_id == opportunity_id)
                                        .order_by(DecisionProposal.revision)).scalars()),
            "critic_reviews": rows(s.execute(select(CriticReview).where(CriticReview.opportunity_id == opportunity_id)
                                             .order_by(CriticReview.cycle)).scalars()),
            "scores": rows(s.execute(select(OpportunityScore).where(OpportunityScore.opportunity_id == opportunity_id)).scalars()),
            "risk_checks": rows(s.execute(select(RiskCheck).where(RiskCheck.opportunity_id == opportunity_id)
                                          .order_by(RiskCheck.validation_timestamp)).scalars()),
            "order_intents": rows(intents), "broker_orders": rows(bos), "fills": rows(fills), "positions": rows(positions),
            "trades": rows(trades),
            "evaluations": rows(s.execute(select(TradeEvaluation).where(TradeEvaluation.trade_id.in_([t.trade_id for t in trades]))).scalars()) if trades else [],
            "transitions": rows(s.execute(select(WorkflowTransition).where(WorkflowTransition.entity_id.in_(entity_ids))
                                          .order_by(WorkflowTransition.transition_id)).scalars()),
            "audit": rows(s.execute(select(AuditEvent).where(AuditEvent.entity_id.in_(entity_ids))
                                    .order_by(AuditEvent.audit_id)).scalars()),
        }

    @app.get("/api/head/portfolio")
    def portfolio(user: dict = Depends(HEAD), s: Session = Depends(get_db)):
        return {"freshness": freshness(s), "summary": M.portfolio_summary(s), "holdings": M.holdings(s),
                "lots": rows(s.execute(select(PositionLot).order_by(PositionLot.opened_at.desc()).limit(300)).scalars()),
                "lot_closures": rows(s.execute(select(LotClosure).limit(500)).scalars()),
                "trades": rows(s.execute(select(CompletedTrade).order_by(CompletedTrade.exit_at.desc())).scalars()),
                "orders": rows(s.execute(select(OrderIntent).order_by(OrderIntent.created_at.desc()).limit(300)).scalars()),
                "equity_curve": M.equity_curve(s), "drawdown": M.drawdown(s), "trade_stats": M.trade_stats(s)}

    @app.get("/api/head/risk")
    def risk(user: dict = Depends(HEAD), s: Session = Depends(get_db)):
        summ = M.portfolio_summary(s)
        eq = Decimal(summ["equity"]) if summ["equity"] else None
        return {"policy": row(get_active_policy(s)), "permanent": {"paper_trading_only": True, "max_stock_exposure_pct": "10",
                                                                   "max_holding_sessions": 3, "cash_must_remain_positive": True,
                                                                   "verified_news_required": True},
                "exposure": M.exposure(s, eq), "summary": summ, "safe_mode": safe_mode(s),
                "risk_checks": rows(s.execute(select(RiskCheck).order_by(RiskCheck.validation_timestamp.desc()).limit(100)).scalars()),
                "reservations": rows(s.execute(select(CapitalReservation).order_by(CapitalReservation.created_at.desc()).limit(100)).scalars()),
                "policy_versions": rows(s.execute(select(PolicyVersion).order_by(PolicyVersion.version_number.desc())).scalars())}

    @app.get("/api/head/learning")
    def learning(user: dict = Depends(HEAD), s: Session = Depends(get_db)):
        return {"sources": rows(s.execute(select(NewsSource).order_by(NewsSource.publisher_name)).scalars()),
                "source_updates": rows(s.execute(select(SourceLearningUpdate).order_by(SourceLearningUpdate.effective_timestamp)).scalars()),
                "event_types": rows(s.execute(select(EventPerformanceStatistic)).scalars()),
                "cases": rows(s.execute(select(DecisionLearningCase).order_by(DecisionLearningCase.created_at.desc()).limit(100)).scalars()),
                "evaluations": rows(s.execute(select(TradeEvaluation).order_by(TradeEvaluation.created_at.desc()).limit(100)).scalars()),
                "execution_quality": rows(s.execute(select(ExecutionQualityStatistic).order_by(ExecutionQualityStatistic.created_at.desc()).limit(200)).scalars())}

    @app.get("/api/head/email")
    def email(user: dict = Depends(HEAD), s: Session = Depends(get_db)):
        return {"messages": rows(s.execute(select(EmailMessage).order_by(EmailMessage.received_at.desc()).limit(100)).scalars()),
                "commands": rows(s.execute(select(EmailCommand).order_by(EmailCommand.created_at.desc()).limit(200)).scalars()),
                "policy_changes": rows(s.execute(select(PolicyChange).order_by(PolicyChange.created_at.desc()).limit(100)).scalars()),
                "reports": rows(s.execute(select(EmailReport).order_by(EmailReport.generated_at.desc()).limit(60)).scalars(), exclude=("data",))}

    @app.get("/api/head/report/{report_id}")
    def report(report_id: str, user: dict = Depends(EXEC), s: Session = Depends(get_db)):
        r = s.get(EmailReport, report_id)
        if r is None:
            raise HTTPException(404, "not found")
        return row(r)

    @app.get("/api/head/costs")
    def costs(user: dict = Depends(HEAD), s: Session = Depends(get_db), days: int = 14):
        today = reference_now(s).astimezone(NY).date()
        series = [ser(daily_cost(s, today - timedelta(days=i))) for i in range(max(1, min(days, 60)))][::-1]
        return {"daily": series, "budget_usd": str(get_settings().DAILY_AI_BUDGET_USD),
                "usage": rows(s.execute(select(ApiUsage).order_by(ApiUsage.timestamp.desc()).limit(300)).scalars()),
                "infrastructure": rows(s.execute(select(SystemCost).order_by(SystemCost.cost_date.desc()).limit(100)).scalars()),
                "note": "Costs marked UNKNOWN are never displayed as zero; totals with unknown items are flagged incomplete."}

    @app.get("/api/head/system")
    def system(user: dict = Depends(HEAD), s: Session = Depends(get_db)):
        ok, broken_at = verify_audit_chain(s)
        jobs = dict(s.execute(select(ScheduledJob.status, func.count()).group_by(ScheduledJob.status)).all())
        return {"environment": environment_label(s), "freshness": freshness(s),
                "providers": rows(s.execute(select(ProviderHealth)).scalars()),
                "workers": rows(s.execute(select(WorkerHeartbeat)).scalars()), "jobs": jobs,
                "recent_jobs": rows(s.execute(select(ScheduledJob).order_by(ScheduledJob.updated_at.desc()).limit(50)).scalars()),
                "incidents": rows(s.execute(select(SystemIncident).order_by(SystemIncident.detected_at.desc()).limit(100)).scalars()),
                "safe_mode": safe_mode(s), "audit_chain": {"valid": ok, "broken_at": broken_at},
                "recent_audit": rows(s.execute(select(AuditEvent).order_by(AuditEvent.audit_id.desc()).limit(100)).scalars())}

    return app


app = None


def get_app() -> FastAPI:  # uvicorn factory: uvicorn anchorline.api.app:get_app --factory
    from anchorline.bootstrap import init_database, seed

    settings = get_settings()
    init_database(settings, create_tables=settings.RUN_MODE == "SIMULATION")
    s = SessionLocal()
    try:
        seed(s, settings)
    finally:
        s.close()
    return create_app()
