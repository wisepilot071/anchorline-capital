"""Daily and on-demand reports (spec 25).

Every figure is computed deterministically from stored records. The optional AI narrative may
only restate supplied figures: any number or ticker in it that is absent from the data causes
it to be discarded in favour of the template. Reports are idempotent per (environment, date).
Quiet days still produce a report that explains why no trade happened.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.core.util import NY, display_times, ensure_utc
from anchorline.database.audit import audit, jsonable
from anchorline.database.models import (
    CompletedTrade, DecisionProposal, EmailCommand, EmailMessage, EmailReport, EventEvidence, FinancialEvent,
    NewsArticle, NewsSource, Opportunity, OrderIntent, PolicyChange, Position, SourceLearningUpdate, SystemIncident,
    TradeEvaluation,
)
from anchorline.domain.policy import get_active_policy
from anchorline.engines.reliability.ops import daily_cost, get_meta, safe_mode, set_meta
from anchorline.engines.reporting import metrics as M

SECTIONS = [
    "1. Executive summary", "2. Portfolio value, cash and P&L", "3. Positions opened", "4. Positions closed",
    "5. Current holdings and mandatory exit deadlines", "6. News evidence and rationale", "7. Risk and exposure",
    "8. Opportunities rejected or monitored", "9. Email instructions processed", "10. Active policy",
    "11. Learning updates", "12. System health and incidents", "13. Costs", "14. Trade-count progress and upcoming",
]


def _num_tokens(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".").lstrip("0") or "0" for n in re.findall(r"\d[\d,]*\.?\d*", text)}


def narrative_is_grounded(narrative: str, data_text: str, tickers: set[str]) -> tuple[bool, list[str]]:
    problems = []
    allowed = _num_tokens(data_text)
    for n in _num_tokens(narrative):
        if n not in allowed and not any(a.startswith(n) or n.startswith(a) for a in allowed if len(a) > 2):
            problems.append(f"number {n} not in data")
    for t in set(re.findall(r"\b[A-Z]{2,5}\b", narrative)):
        if t.startswith("SIM") and t not in tickers:
            problems.append(f"ticker {t} not in data")
    if re.search(r"https?://", narrative):
        problems.append("narrative contains a URL")
    return not problems, problems


class ReportingEngine:
    component = "reporting_engine"

    def __init__(self, ctx):
        self.ctx = ctx

    # ------------------------------------------------------------ data
    def collect(self, s: Session, start: datetime, end: datetime) -> dict:
        env = self.ctx.mode
        pv = get_active_policy(s)
        summary = M.portfolio_summary(s, self.ctx)
        hold = M.holdings(s)
        eq = Decimal(summary["equity"]) if summary["equity"] else None

        def within(col):
            return (col >= start) & (col < end)

        opened = s.execute(select(Position).where(within(Position.entry_timestamp))).scalars().all()
        closed = s.execute(select(CompletedTrade).where(within(CompletedTrade.exit_at))).scalars().all()

        def rationale(decision_id, event_id):
            dec = s.get(DecisionProposal, decision_id) if decision_id else None
            fe = s.get(FinancialEvent, event_id) if event_id else None
            links = []
            if event_id:
                for ev, art in s.execute(select(EventEvidence, NewsArticle).join(NewsArticle, NewsArticle.news_id == EventEvidence.news_id)
                                         .where(EventEvidence.event_id == event_id)).all():
                    links.append({"url": art.canonical_url, "headline": art.headline[:200], "role": ev.role})
            return {"event": fe.title if fe else None, "event_type": fe.event_type if fe else None,
                    "reason": (dec.payload or {}).get("decision_rationale") or (dec.payload or {}).get("thesis") or (dec.payload or {}).get("rationale") if dec else None,
                    "evidence_links": links}

        opened_rows = [{"ticker": p.ticker, "quantity": str(p.quantity_opened_total), "avg_price": str(p.average_entry_price),
                        "entry": ensure_utc(p.entry_timestamp).isoformat() if p.entry_timestamp else None,
                        "exit_deadline": ensure_utc(p.exit_deadline_at).isoformat() if p.exit_deadline_at else None,
                        **rationale(p.opening_decision_id, p.entry_event_id)} for p in opened]
        closed_rows = [{"ticker": t.ticker, "quantity": str(t.quantity), "entry_price": str(t.avg_entry_price),
                        "exit_price": str(t.avg_exit_price), "pnl": str(t.realized_pnl), "return": str(t.realized_return),
                        "holding_sessions": t.holding_sessions, "exit_reason": t.exit_reason,
                        **rationale(t.opening_decision_id, t.entry_event_id)} for t in closed]
        rejected = s.execute(select(Opportunity).where(within(Opportunity.updated_at), Opportunity.workflow_state.in_(
            ["SCORE_REJECTED", "EVIDENCE_REJECTED", "RISK_REJECTED", "OPPORTUNITY_MONITORING", "ENRICHMENT_FAILED",
             "CRITIC_REJECTED", "AI_ANALYSIS_FAILED"]))).scalars().all()
        events = s.execute(select(FinancialEvent).where(within(FinancialEvent.created_at))).scalars().all()
        emails = s.execute(select(EmailMessage).where(within(EmailMessage.received_at))).scalars().all()
        email_rows = []
        for em in emails:
            cmds = s.execute(select(EmailCommand).where(EmailCommand.email_id == em.email_id)).scalars().all()
            email_rows.append({"received": display_times(em.received_at)["ist"], "authenticated": em.authenticated,
                               "intent": em.intent, "state": em.processing_state,
                               "commands": [{"type": c.command_type, "params": c.parameters, "status": c.validation_status,
                                             "errors": c.validation_errors} for c in cmds]})
        policy_changes = s.execute(select(PolicyChange).where(within(PolicyChange.created_at))).scalars().all()
        learning = s.execute(select(SourceLearningUpdate).where(within(SourceLearningUpdate.effective_timestamp))).scalars().all()
        evals = s.execute(select(TradeEvaluation).where(within(TradeEvaluation.created_at))).scalars().all()
        incidents = s.execute(select(SystemIncident).where((SystemIncident.status == "OPEN") | within(SystemIncident.detected_at))).scalars().all()
        cost = daily_cost(s, (end - timedelta(seconds=1)).astimezone(NY).date())
        pending_exits = s.execute(select(OrderIntent).where(OrderIntent.purpose.in_(["EXIT", "REMEDIATION"]),
                                                            OrderIntent.state.notin_(["FILLED", "CANCELED", "REJECTED", "EXPIRED"]))).scalars().all()
        data = {
            "environment": env, "period_start": start.isoformat(), "period_end": end.isoformat(),
            "summary": summary, "opened": opened_rows, "closed": closed_rows, "holdings": hold,
            "exposure": M.exposure(s, eq), "families": M.family_allocations(s)["sum_validated"],
            "events_detected": len(events),
            "events_verified": sum(1 for e in events if e.verification_state == "VERIFIED"),
            "rejected": [{"ticker": o.ticker, "state": o.workflow_state, "codes": (o.rejection_codes or [])[:6],
                          "score": str(o.score) if o.score is not None else None} for o in rejected[:40]],
            "emails": email_rows,
            "policy": {"version": pv.version_number, "values": pv.values},
            "policy_changes": [{"fields": c.changed_fields, "status": c.application_status, "new": c.new_values} for c in policy_changes],
            "learning": [{"source_id": u.source_id, "source": (s.get(NewsSource, u.source_id).publisher_name if s.get(NewsSource, u.source_id) else u.source_id), "dimension": u.dimension, "from": str(u.previous_weight),
                          "to": str(u.updated_weight)} for u in learning],
            "evaluations": [{"trade_id": e.trade_id, "error_category": e.error_category,
                             "directional_accuracy": e.directional_accuracy} for e in evals],
            "incidents": [{"severity": i.severity, "component": i.component, "status": i.status,
                           "description": i.description[:200]} for i in incidents],
            "safe_mode": safe_mode(s),
            "cost": jsonable(cost), "pending_exit_orders": len(pending_exits),
        }
        from anchorline.database.models import PortfolioSnapshot
        first = s.scalar(select(PortfolioSnapshot.taken_at).order_by(PortfolioSnapshot.taken_at).limit(1))
        data["first_snapshot"] = ensure_utc(first).isoformat() if first else None
        return data

    def quiet_day_reason(self, data: dict) -> str | None:
        if data["opened"] or data["closed"]:
            return None
        reasons = []
        if data["events_detected"] == 0:
            reasons.append("no new financial events were detected by the collection layer")
        elif data["events_verified"] == 0:
            reasons.append(f"{data['events_detected']} events were detected but none passed independent verification")
        if data["rejected"]:
            codes = sorted({c for r in data["rejected"] for c in r["codes"]})[:8]
            reasons.append(f"{len(data['rejected'])} opportunities were rejected or kept under monitoring ({', '.join(codes) or 'below threshold'})")
        if not data["policy"]["values"].get("new_positions_enabled", True):
            reasons.append("new positions are disabled by an authorized instruction")
        if data["safe_mode"].get("active"):
            reasons.append("the system was in safe mode: " + "; ".join(v.get("description", "") for v in data["safe_mode"].get("reasons", {}).values()))
        if not reasons:
            reasons.append("no opportunity met the evidence, scoring and risk requirements")
        return "No trade was opened or closed: " + "; ".join(reasons) + ". The system does not force trades."

    # ------------------------------------------------------------ render
    def render(self, data: dict, narrative: str | None) -> str:
        S = data["summary"]
        L = []
        env = data["environment"]
        L.append(f"ANCHORLINE CAPITAL — DAILY REPORT ({'ALPACA PAPER TRADING' if env == 'PAPER' else 'SIMULATION — NOT BROKER DATA'})")
        t = display_times(datetime.fromisoformat(data["period_end"]))
        L.append(f"Period ending {t['ist']} | {t['new_york']} | {t['utc']}")
        L.append("Paper trading only. No real money is at risk.\n")
        quiet = self.quiet_day_reason(data)
        L.append(SECTIONS[0])
        L.append(narrative or self._template_summary(data, quiet))
        L.append("")
        L.append(SECTIONS[1])
        L.append(f"Equity: {S['equity'] or 'unavailable'} USD | Cash: {S['cash'] or 'unavailable'} USD | "
                 f"Total P&L: {S['total_pnl'] or 'unavailable'} USD | Realized P&L: {S['realized_pnl']} USD | "
                 f"Max drawdown: {S['drawdown']} | Snapshot: {S['as_of'] or 'none'} ({S['source']}) | "
                 f"Reconciled: {'yes' if S['reconciled'] else 'NO'}")
        L.append("Family view: equal 1/14 simulation, sums validated: " + ("yes" if data["families"] else "NO"))
        L.append("")
        L.append(SECTIONS[2])
        for o in data["opened"] or []:
            L.append(f"- BUY {o['ticker']} qty {o['quantity']} @ {o['avg_price']} — {o['event']} ({o['event_type']}). Reason: {o['reason']}")
            for lk in o["evidence_links"]:
                L.append(f"    source [{lk['role']}]: {lk['url']}")
            L.append(f"    mandatory exit deadline: {o['exit_deadline']}")
        if not data["opened"]:
            L.append("- none")
        L.append("")
        L.append(SECTIONS[3])
        for c in data["closed"] or []:
            L.append(f"- SELL {c['ticker']} qty {c['quantity']}: {c['entry_price']} -> {c['exit_price']}, P&L {c['pnl']} USD "
                     f"({c['return']}), {c['holding_sessions']} session(s), exit reason {c['exit_reason']}")
            for lk in c["evidence_links"][:3]:
                L.append(f"    original evidence: {lk['url']}")
        if not data["closed"]:
            L.append("- none")
        L.append("")
        L.append(SECTIONS[4])
        for h in data["holdings"] or []:
            L.append(f"- {h['ticker']} qty {h['quantity']} avg {h['average_entry_price']} last {h['latest_price']} "
                     f"({h['latest_price_at']}) | exit session {h['mandatory_exit_session']} deadline {h['exit_deadline_at']} | {h['thesis_status']}")
        if not data["holdings"]:
            L.append("- no open positions")
        L.append("")
        L.append(SECTIONS[5])
        L.append(f"Events detected: {data['events_detected']}; verified: {data['events_verified']}. "
                 "Every position above cites its verified news sources.")
        L.append("")
        L.append(SECTIONS[6])
        for e in data["exposure"]:
            L.append(f"- {e['ticker']}: {e['exposure_pct']}% of equity (limit {e['limit_pct']}%){' BREACH — remediation queued' if e['breach'] else ''}")
        if not data["exposure"]:
            L.append("- no exposure")
        L.append(f"Pending exit orders: {data['pending_exit_orders']}")
        L.append("")
        L.append(SECTIONS[7])
        for r in data["rejected"][:15]:
            L.append(f"- {r['ticker']}: {r['state']} {', '.join(r['codes'])} score {r['score']}")
        if not data["rejected"]:
            L.append("- none")
        if quiet:
            L.append(quiet)
        L.append("")
        L.append(SECTIONS[8])
        for e in data["emails"]:
            L.append(f"- {e['received']}: authenticated={e['authenticated']} intent={e['intent']} state={e['state']}")
            for c in e["commands"]:
                L.append(f"    {c['type']} {c['params']} -> {c['status']} {c['errors'] or ''}")
        if not data["emails"]:
            L.append("- none received")
        L.append("")
        L.append(SECTIONS[9])
        pvals = data["policy"]["values"]
        L.append(f"Version {data['policy']['version']}: max exposure {pvals['max_stock_exposure_pct']}%, entry target "
                 f"{pvals['entry_target_exposure_pct']}%, min cash {pvals['min_cash_reserve_usd']} USD, max holding "
                 f"{pvals['max_holding_sessions']} sessions, new positions {'enabled' if pvals['new_positions_enabled'] else 'DISABLED'}, "
                 f"restricted tickers {pvals.get('restricted_tickers') or 'none'}, restricted sectors {pvals.get('restricted_sectors') or 'none'}")
        L.append("")
        L.append(SECTIONS[10])
        for u in data["learning"][:20]:
            L.append(f"- source {u['source']} {u['dimension']}: {u['from']} -> {u['to']}")
        for e in data["evaluations"]:
            L.append(f"- trade {e['trade_id']}: {e['error_category']} (direction correct: {e['directional_accuracy']})")
        if not data["learning"] and not data["evaluations"]:
            L.append("- no learning updates (learning only uses confirmed, completed trades)")
        L.append("")
        L.append(SECTIONS[11])
        L.append(f"Safe mode: {'ACTIVE — ' + '; '.join(v.get('description', '') for v in data['safe_mode'].get('reasons', {}).values()) if data['safe_mode'].get('active') else 'off'}")
        for i in data["incidents"][:15]:
            L.append(f"- [{i['severity']}] {i['component']} ({i['status']}): {i['description']}")
        if not data["incidents"]:
            L.append("- no incidents")
        L.append("")
        L.append(SECTIONS[12])
        c = data["cost"]
        L.append(f"Known cost: {c['known_cost_usd']} USD; items with unknown cost: {c['unknown_cost_items']} "
                 f"({'complete' if c['total_is_complete'] else 'INCOMPLETE — unknown costs are not shown as zero'})")
        L.append("")
        L.append(SECTIONS[13])
        ts = S["trade_stats"]
        L.append(f"Completed trades: {ts['completed_trades']} of target {ts['target']} (win rate {ts['win_rate']}). {ts['progress_note']}")
        return "\n".join(L)

    @staticmethod
    def _template_summary(data: dict, quiet: str | None) -> str:
        S = data["summary"]
        parts = [f"Portfolio equity {S['equity'] or 'unavailable'} USD with {S['open_positions']} open position(s)."]
        parts.append(f"{len(data['opened'])} position(s) opened and {len(data['closed'])} closed in the period.")
        if quiet:
            parts.append(quiet)
        return " ".join(parts)

    # ------------------------------------------------------------ generate + send
    def paper_message(self, data, day, prefs=None):
        prefs = prefs or {}
        def money(value):
            return f"${Decimal(value):,.2f}" if value is not None else "unavailable"

        summary = data["summary"]
        opened, closed = data["opened"], data["closed"]
        activity = f"{len(opened)} opened, {len(closed)} closed" if opened or closed else "No trades"
        subject = f"{day:%d %b} | {activity} | {money(summary['equity'])} paper portfolio"
        lines = ["Hi Karthik,", "",
                 f"The paper portfolio is worth {money(summary['equity'])}, including {money(summary['cash'])} in cash. "
                 f"Change since the start: {money(summary['total_pnl'])}."]
        if not opened and not closed:
            if data["safe_mode"].get("active"):
                reason = "New entries are paused while a safety check is unresolved."
            elif not data["policy"]["values"].get("new_positions_enabled", True):
                reason = "New entries are paused as requested."
            elif not data["events_detected"]:
                reason = "We found no new events to act on."
            elif not data["events_verified"]:
                reason = "We could not independently verify the news we reviewed."
            else:
                reason = "No opportunity cleared all our checks for evidence, timing and risk."
            if day == self.ctx.settings.PILOT_START_DATE + timedelta(days=1) and data["summary"]["trade_stats"]["completed_trades"] == 0 and self.ctx.settings.RUN_MODE == "PAPER" and data["summary"]["as_of"] and not data["holdings"]:
                first = data.get("first_snapshot")
                if first and datetime.fromisoformat(first).astimezone(NY).date() > self.ctx.settings.PILOT_START_DATE:
                    reason = "The workers started after the first session. We are reviewing news ahead of today's open."
            lines.extend(["", "We made no trades during this reporting period. " + reason])
        for row in opened + closed:
            if "avg_price" in row:
                text = f"We bought {row['quantity']} shares of {row['ticker']} at {money(row['avg_price'])}. " + str(row["reason"] or row["event"])
            else:
                text = (f"We sold {row['ticker']} at {money(row['exit_price'])} after {row['holding_sessions']} trading session(s). "
                        f"Result: {money(row['pnl'])}. Reason: {row['exit_reason'].replace('_', ' ').lower()}.")
            lines.extend(["", text])
            for link in row["evidence_links"][:2]:
                if link["url"].startswith("https://"):
                    lines.append(link["url"])
        if data["holdings"]:
            lines.extend(["", "Still open: " + ", ".join(h["ticker"] for h in data["holdings"]) + "."])
        if data["pending_exit_orders"]:
            lines.append(f"Exit orders awaiting confirmation: {data['pending_exit_orders']}.")
        stats = summary["trade_stats"]
        lines.extend(["", f"We have closed {stats['completed_trades']} of the {stats['target']} trades needed for the review.",
                      "", "Regards,", "Anchorline Capital"])
        if prefs.get("tone") == "brief":
            lines[2] = f"Paper value {money(summary['equity'])} · Cash {money(summary['cash'])} · Change {money(summary['total_pnl'])}"
        if prefs.get("order") == "trades" and (opened or closed):
            lines.insert(-5, lines.pop(2))
        return subject, "\n".join(lines)

    def generate(self, s: Session, *, report_type: str = "DAILY", report_date=None, related_email_id: str | None = None) -> EmailReport:
        now = self.ctx.now()
        env = self.ctx.mode
        report_date = report_date or now.astimezone(NY).date()
        key = (f"daily:{env}:{report_date.isoformat()}" if report_type == "DAILY"
               else f"ondemand:{env}:{related_email_id or now.isoformat()}")
        existing = s.execute(select(EmailReport).where(EmailReport.report_key == key)).scalar_one_or_none()
        if existing:
            return existing
        last_end = get_meta(s, "last_daily_report_end")
        start = datetime.fromisoformat(last_end) if (last_end and report_type == "DAILY") else now - timedelta(hours=24)
        data = self.collect(s, ensure_utc(start), now)
        narrative, source = None, "TEMPLATE"
        llm = self.ctx.llm_primary
        if env != "PAPER" and llm is not None and not llm.awaiting_credentials:
            from anchorline.engines.intelligence.llm_runner import run_llm_task
            det = self._template_summary(data, self.quiet_day_reason(data))
            run = run_llm_task(s, self.ctx, task="report_narrative", schema=None,
                               payload={"deterministic_summary": det, "figures": data["summary"]},
                               opportunity_id=None, input_version=key, agent="report_narrative", max_attempts=1)
            if run.output is not None:
                text = getattr(run.output, "narrative", "")
                tickers = {h["ticker"] for h in data["holdings"]} | {o["ticker"] for o in data["opened"]} | \
                          {c["ticker"] for c in data["closed"]} | {r["ticker"] for r in data["rejected"]}
                ok, problems = narrative_is_grounded(text, json.dumps(jsonable(data), default=str) + det, tickers)
                if ok and text.strip():
                    narrative, source = text.strip(), "AI_VALIDATED"
                else:
                    audit(s, component=self.component, action="NARRATIVE_REJECTED", entity_type="REPORT", entity_id=key,
                          success=False, reason_code="UNGROUNDED_NARRATIVE", details={"problems": problems[:10]})
        body = self.render(data, narrative)
        tag = "" if env == "PAPER" else " SIMULATION"
        subject = (f"[Anchorline{tag}] Daily report {report_date.isoformat()}" if report_type == "DAILY"
                   else f"[Anchorline{tag}] Portfolio report (requested)")
        if env == "PAPER":
            subject, body = self.paper_message(data, report_date, get_meta(s,"closing_preferences",{}))
            if report_type != "DAILY":
                subject = "Requested update | " + subject
        rep = EmailReport(report_key=key, report_type=report_type, report_date=report_date,
                          recipient=self.ctx.settings.DAILY_REPORT_RECIPIENT, subject=subject, body=body,
                          data=jsonable(data), narrative_source=source, environment=env, related_email_id=related_email_id)
        s.add(rep)
        if report_type == "DAILY":
            set_meta(s, "last_daily_report_end", now.isoformat())
        s.flush()
        audit(s, component=self.component, action="REPORT_GENERATED", entity_type="REPORT", entity_id=rep.report_id,
              details={"key": key, "narrative_source": source, "quiet_day": self.quiet_day_reason(data) is not None})
        from anchorline.engines.email.engine import EmailCommandEngine
        EmailCommandEngine(self.ctx).deliver(s, rep)
        s.commit()
        return rep

    def run_on_demand(self, s: Session) -> EmailReport | None:
        req = get_meta(s, "on_demand_report_requested")
        if not req:
            return None
        rep = self.generate(s, report_type="ON_DEMAND", related_email_id=req.get("email_id"))
        set_meta(s, "on_demand_report_requested", None)
        s.commit()
        return rep
