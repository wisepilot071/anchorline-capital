import json
from datetime import timedelta
from sqlalchemy import select
from tests.conftest import open_position
from anchorline.core.util import ensure_utc
from anchorline.database.models import ScheduledJob, TradeEvaluation
from anchorline.engines.intelligence.llm_runner import outcome_feedback, run_llm_task
from anchorline.engines.pipeline import stage_daily_report
from anchorline.scheduler.master import tick


def test_report_window(sim):
    sim.at(2026, 12, 14, 13, 59)
    assert "daily_report" not in tick(sim.s, sim.ctx)["queued"]
    sim.at(2026, 12, 14, 14, 0)
    assert "daily_report" in tick(sim.s, sim.ctx)["queued"]
    tick(sim.s, sim.ctx)
    job = sim.s.scalars(select(ScheduledJob).where(ScheduledJob.job_type == "daily_report")).one()
    assert job.payload == {"report_date": "2026-12-14"}
    for _ in range(2):
        assert stage_daily_report(sim.ctx, sim.s, job.payload)["delivery"] == "SENT"
    assert len(sim.world.email.sent) == 1
    sim.at(2026, 12, 15, 14, 0)
    assert stage_daily_report(sim.ctx, sim.s, job.payload)["delivery"] == "OUTSIDE_SESSION_WINDOW"
    assert len(sim.world.email.sent) == 1


def test_restart_and_expired_retry(sim):
    assert "daily_report" in tick(sim.s, sim.ctx)["queued"]
    sim.world.email.fail_sends = 10
    assert stage_daily_report(sim.ctx, sim.s, {"report_date":"2026-12-14"})["delivery"] == "RETRY_PENDING"
    sim.world.email.fail_sends = 0
    sim.at(2026, 12, 14, 21, 1)
    sim.run("email")
    assert not sim.world.email.sent
    sim.at(2026, 12, 19, 15, 0)
    assert "daily_report" not in tick(sim.s, sim.ctx)["queued"]


def test_both_models_receive_only_applied_history(sim, monkeypatch):
    pos = open_position(sim)
    before = sim.ctx.now()
    sim.world.clock.set(ensure_utc(pos.exit_deadline_at) + timedelta(minutes=1))
    sim.run("calendar", "exits", "fills", "learning")
    assert not outcome_feedback(sim.s, before)
    history = outcome_feedback(sim.s, sim.ctx.now())
    assert history["sample_size"] == 1 and history["limited_sample"]
    calls = []
    def capture(system, user, **kwargs):
        calls.append(json.loads(user))
        raise ValueError("test outage")
    for model in [sim.ctx.llm_primary, sim.ctx.llm_secondary]:
        monkeypatch.setattr(model, "complete_json", capture)
    for task in ["decision", "critic", "email_intent", "report_narrative"]:
        run_llm_task(sim.s, sim.ctx, task=task, schema=None, payload={}, opportunity_id=None,
                     input_version="test", max_attempts=1)
    assert len(calls) == 8
    assert all(c["historical_review"] == history for c in calls[:4])
    assert all("historical_review" not in c for c in calls[4:])
    sim.s.scalar(select(TradeEvaluation)).learning_status = "PENDING"
    sim.s.flush()
    assert not outcome_feedback(sim.s, sim.ctx.now())


def test_reports_only_no_orders_or_duplicate_send(sim):
    from datetime import date
    from anchorline.scheduler.reports_only import check_report
    from anchorline.database.models import BrokerOrder
    sessions = sim.ctx.broker.calendar(date(2026, 12, 14), date(2026, 12, 18))
    sim.at(2026, 12, 14, 13, 59)
    assert check_report(sim.s, sim.ctx, sessions).startswith("WAITING")
    sim.at(2026, 12, 14, 14, 0)
    sim.world.email.fail_sends = 5
    assert check_report(sim.s, sim.ctx, sessions) == "RETRY_PENDING"
    sim.at(2026, 12, 14, 14, 2)
    sim.world.email.fail_sends = 0
    for _ in range(2):
        assert check_report(sim.s, sim.ctx, sessions) == "SENT"
    assert len(sim.world.email.sent) == 1
    assert sim.s.scalar(select(BrokerOrder)) is None
    sim.at(2026, 12, 15, 21, 1)
    assert check_report(sim.s, sim.ctx, sessions) == "EXPIRED"
    assert len(sim.world.email.sent) == 1


def test_recheck_bad_premarket_quote_once_at_open(sim, monkeypatch):
    from dataclasses import replace
    from anchorline.database.models import Opportunity
    from anchorline.simulation.scenarios import positive_earnings
    sim.at(2026, 12, 14, 14, 0)
    positive_earnings(sim.world, "SIMNV")
    quote = sim.ctx.market_data.latest_quote
    monkeypatch.setattr(sim.ctx.market_data, "latest_quote",
                        lambda symbol: replace(quote(symbol), bid=999, ask=1))
    sim.run("calendar", "collect", "verify", "enrich")
    opp = sim.s.scalar(select(Opportunity))
    assert opp.workflow_state == "ENRICHMENT_FAILED"
    monkeypatch.setattr(sim.ctx.market_data, "latest_quote", quote)
    sim.at(2026, 12, 14, 14, 31)
    sim.run("enrich")
    assert opp.workflow_state == "DATA_ENRICHED"
    assert sim.run("enrich")["enrich"] == []


def test_plain_language_paper_email(sim):
    from anchorline.engines.reporting.report import ReportingEngine
    engine = ReportingEngine(sim.ctx)
    sim.run("reconcile")
    data = engine.collect(sim.s, sim.ctx.now()-timedelta(days=1), sim.ctx.now())
    subject, body = engine.paper_message(data, sim.ctx.now().date())
    assert "No trades" in subject and "$100,000" in subject
    assert body.startswith(("Good morning,", "Good evening,")) and "no trades" in body and len(body.split()) < 100
    assert body.endswith("Thank you,\nAnchorline Capital")
    data["opened"] = [dict(ticker="SIM", quantity=2, avg_price="20", reason="Event https://sample.test/story",
                           evidence_links=[{"url":"https://sample.test/story"}])]
    sim.at(2026, 12, 15, 14, 0)
    _, body = engine.paper_message(data, sim.ctx.now().date(), dict(zone="ET", order="summary"))
    assert body.startswith("Good morning,") and "https" not in body
    assert body.index("available cash") < body.index("We bought")
