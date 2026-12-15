"""Stage handlers shared by the job queue, the worker and the simulation runner.

Each stage is independent and failure-isolated: an exception in one stage raises an incident
and never prevents mandatory exits, reconciliation or email processing from running.
Ordering inside one cycle follows the priority rules of spec 5: exits/reconciliation first,
then fills and instructions, then new research and entries, then reporting and learning.
"""
from __future__ import annotations

import traceback

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.database.models import Opportunity, OrderIntent
from anchorline.engines.reliability.ops import persist_provider_health, raise_incident, resolve_incident, safe_mode
from anchorline.scheduler.calendar import market_state, refresh_calendar
from anchorline.core.security import redact
from anchorline.core.util import NY


def stage_calendar(ctx, s: Session, payload: dict | None = None):
    return refresh_calendar(s, ctx)


def stage_health(ctx, s: Session, payload: dict | None = None):
    if ctx.mode == "PAPER" and not (payload or {}).get("run_checks"):
        from anchorline.database.models import ProviderHealth
        return {r.provider: r.status for r in s.scalars(select(ProviderHealth))}
    rows = persist_provider_health(s, ctx, run_checks=bool((payload or {}).get("run_checks")))
    s.commit()
    return {r.provider: r.status for r in rows}


def stage_reconcile(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.execution.executor import ExecutionEngine
    from anchorline.engines.exits.exit_engine import ExitEngine
    out = ExecutionEngine(ctx).reconcile(s)
    snap = ExitEngine(ctx).snapshot_portfolio(s)
    out["snapshot"] = snap.snapshot_id if snap else None
    return out


def stage_fills(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.execution.executor import ExecutionEngine
    exe = ExecutionEngine(ctx)
    exe.sync_orders(s)
    return exe.sync_fills(s)


def market_data_probe(ctx, s: Session) -> bool:
    """Spec 38: market-data provider failure -> safe mode (no new entries) until a fresh quote returns.
    Mandatory exits keep running (market orders do not depend on our quote feed)."""
    from anchorline.engines.enrichment.enricher import benchmark_ticker
    from anchorline.engines.reliability.ops import clear_safe_mode_reason, enter_safe_mode
    if ctx.market_data is None or ctx.market_data.awaiting_credentials:
        return False
    try:
        ctx.market_data.latest_quote(benchmark_ticker(ctx.mode))
    except Exception as exc:  # noqa: BLE001
        enter_safe_mode(s, "market_data_unavailable", f"market-data provider failed: {str(exc)[:160]}")
        s.commit()
        return False
    clear_safe_mode_reason(s, "market_data_unavailable")
    s.commit()
    return True


def stage_exits(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.exits.exit_engine import ExitEngine
    probe = market_data_probe(ctx, s)
    engine = ExitEngine(ctx)
    out = engine.run(s)
    # Keep account totals current while positions are marked and after the last exit.
    if ctx.mode == "PAPER":
        from anchorline.engines.reporting.metrics import latest_snapshot
        previous = latest_snapshot(s)
        if out["monitor"]["positions"] or (previous and previous.positions):
            engine.snapshot_portfolio(s)
    if isinstance(out, dict):
        out["market_data_ok"] = probe
    return out


def stage_email(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.email.engine import EmailCommandEngine
    if ctx.mode == "PAPER":
        from anchorline.engines.reporting.closing import check_close
        try:
            check_close(s, ctx)
        except Exception:
            s.rollback()
            EmailCommandEngine(ctx).run(s)
            raise
    return EmailCommandEngine(ctx).run(s)


def stage_collect(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.collection.collector import CollectionEngine
    return CollectionEngine(ctx).run(s)


def stage_verify(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.verification.verifier import VerificationEngine
    paused = _ai_budget_pause(ctx, s, "verify")
    if paused:
        return paused
    return VerificationEngine(ctx).run(s)


def stage_enrich(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.enrichment.enricher import EnrichmentEngine
    return EnrichmentEngine(ctx).run(s)


def _ai_budget_pause(ctx, s: Session, stage: str) -> dict | None:
    """Daily AI budget reached: AI-dependent stages pause (work waits, nothing is rejected); exits, risk,
    reconciliation and reporting are deterministic and continue."""
    from anchorline.engines.reliability.ops import ai_budget_exhausted
    if not ai_budget_exhausted(s, ctx):
        from anchorline.database.models import SystemIncident
        for inc in s.execute(select(SystemIncident).where(SystemIncident.status == "OPEN",
                                                          SystemIncident.dedupe_key.like("ai_budget_exhausted:%"))).scalars():
            resolve_incident(s, inc.dedupe_key, "AI budget available again")
        return None
    day = ctx.now().astimezone(NY).date().isoformat()
    raise_incident(s, severity="MEDIUM", component="cost", dedupe_key=f"ai_budget_exhausted:{day}",
                   description=f"daily AI budget of ${ctx.settings.DAILY_AI_BUDGET_USD} reached; verification and analysis paused")
    return {"skipped": "AI_BUDGET_EXHAUSTED", "stage": stage}


def stage_analyze(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.intelligence.orchestrator import IntelligenceEngine
    paused = _ai_budget_pause(ctx, s, "analyze")
    if paused:
        return paused
    return IntelligenceEngine(ctx).run(s)


def stage_entries(ctx, s: Session, payload: dict | None = None):
    """Eligible opportunities -> atomic risk approval -> submission. Highest score first."""
    from anchorline.engines.execution.executor import ExecutionEngine
    exe = ExecutionEngine(ctx)
    out = {"created": [], "submitted": {}}
    if market_state(s, ctx.now()) != "OPEN":
        return {"skipped": "market not open"}
    market_data_probe(ctx, s)
    if safe_mode(s).get("active"):
        return {"skipped": "safe mode active; no new entries"}
    opps = s.execute(select(Opportunity).where(Opportunity.workflow_state == "OPPORTUNITY_SCORED")
                     .order_by(Opportunity.score.desc())).scalars().all()
    for opp in opps:
        it = exe.approve_and_create_entry(s, opp)
        if it is not None:
            out["created"].append(it.order_intent_id)
    for it in s.execute(select(OrderIntent).where(OrderIntent.purpose == "ENTRY", OrderIntent.state == "RISK_APPROVED")).scalars().all():
        out["submitted"][it.order_intent_id] = exe.submit(s, it)
    return out


def stage_learning(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.learning.learning import LearningEngine
    return LearningEngine(ctx).run(s)


def stage_thesis_review(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.exits.exit_engine import ExitEngine
    from anchorline.engines.reliability.ops import get_meta, set_meta
    out = ExitEngine(ctx).thesis_review(s)
    if get_meta(s, "position_review_requested"):
        set_meta(s, "position_review_requested", None)
        s.commit()
    return out


def stage_daily_report(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.reporting.report import ReportingEngine
    from datetime import date, timedelta
    from anchorline.core.util import NY
    from anchorline.scheduler.calendar import session_on
    now = ctx.now()
    day = now.astimezone(NY).date()
    scheduled = (payload or {}).get("report_date")
    if scheduled:
        session = session_on(s, day)
        if (date.fromisoformat(scheduled) != day or not session or now >= session.close_utc
                or now < session.open_utc - timedelta(minutes=ctx.settings.REPORT_MINUTES_BEFORE_OPEN)):
            return {"delivery": "OUTSIDE_SESSION_WINDOW"}
    rep = ReportingEngine(ctx).generate(s, report_type="DAILY", report_date=day)
    return {"report_key": rep.report_key, "delivery": rep.delivery_status}


def stage_on_demand_report(ctx, s: Session, payload: dict | None = None):
    from anchorline.engines.reporting.report import ReportingEngine
    rep = ReportingEngine(ctx).run_on_demand(s)
    return {"report_key": rep.report_key, "delivery": rep.delivery_status} if rep else None


STAGES = {
    "calendar": stage_calendar, "health": stage_health, "reconcile": stage_reconcile, "fills": stage_fills,
    "exits": stage_exits, "email": stage_email, "collect": stage_collect, "verify": stage_verify,
    "enrich": stage_enrich, "analyze": stage_analyze, "entries": stage_entries, "learning": stage_learning,
    "thesis_review": stage_thesis_review, "daily_report": stage_daily_report, "on_demand_report": stage_on_demand_report,
}

# priority: lower number runs first (spec 5: protective work before new research)
STAGE_PRIORITY = {
    "exits": 10, "reconcile": 15, "fills": 20, "email": 25, "calendar": 30, "health": 35, "entries": 40,
    "analyze": 65, "enrich": 60, "verify": 55, "collect": 50, "on_demand_report": 70, "daily_report": 70,
    "thesis_review": 75, "learning": 80,
}
STAGE_QUEUE = {
    "exits": "critical", "reconcile": "critical", "fills": "critical", "entries": "execution", "email": "email",
    "calendar": "system", "health": "system", "collect": "research", "verify": "research", "enrich": "research",
    "analyze": "research", "daily_report": "reporting", "on_demand_report": "reporting", "thesis_review": "research",
    "learning": "learning",
}

CYCLE_ORDER = ["calendar", "health", "fills", "exits", "reconcile", "email", "collect", "verify", "enrich", "analyze",
               "entries", "fills", "exits", "learning", "on_demand_report", "thesis_review"]


def run_stage(ctx, s: Session, name: str, payload: dict | None = None):
    try:
        result = STAGES[name](ctx, s, payload)
        resolve_incident(s, f"stage_failed:{name}", "stage succeeded")
        s.commit()
        return {"ok": True, "result": result}
    except Exception as exc:  # noqa: BLE001 - isolate failures; incident + continue
        s.rollback()
        raise_incident(s, severity="HIGH" if STAGE_QUEUE.get(name) == "critical" else "MEDIUM", component=f"stage:{name}",
                       dedupe_key=f"stage_failed:{name}", description=f"{type(exc).__name__}: {redact(exc)[:300]}",
                       recovery=["stage will be retried on next cycle"])
        s.commit()
        return {"ok": False, "error": f"{type(exc).__name__}: {redact(exc)}", "trace": redact(traceback.format_exc()[-2000:])}


def run_cycle(ctx, s: Session, stages: list[str] | None = None) -> dict:
    out = {}
    for i, name in enumerate(stages or CYCLE_ORDER):
        out[f"{i:02d}:{name}"] = run_stage(ctx, s, name)
    return out
