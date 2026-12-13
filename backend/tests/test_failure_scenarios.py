"""Spec section 38: the 36 mandatory failure-scenario acceptance tests (one test per row)."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from anchorline.database.models import (
    BrokerFill, BrokerOrder, CapitalReservation, CompletedTrade, DecisionProposal, EmailCommand, EmailMessage,
    EmailReport, FinancialEvent, LearningApplication, NewsArticle, Opportunity, OrderIntent, PolicyVersion, Position,
    PositionLot, ScheduledJob, SourceLearningUpdate, SystemIncident,
)
from anchorline.core.util import ensure_utc
from anchorline.domain.policy import apply_policy_change, get_active_policy
from anchorline.providers.base import ExtractedArticle, NewsItem
from anchorline.simulation.scenarios import positive_earnings, publish_story
from tests.conftest import open_position

AUTH = "squad_1@pg27.mesaschool.co"
RESEARCH = ("calendar", "collect", "verify", "enrich", "analyze", "entries", "fills")


def count(s, model, *where):
    q = select(func.count()).select_from(model)
    for w in where:
        q = q.where(w)
    return s.execute(q).scalar()


def opp_for(sim, ticker="SIMNV"):
    return sim.s.execute(select(Opportunity).where(Opportunity.ticker == ticker)).scalars().first()


# 1
def test_01_scraper_returns_empty_webpage_rejects_article(sim):
    url = "https://sim-financial-daily.example/news/empty-page"
    sim.world.extractor.pages[url] = ExtractedArticle(url, url, 200, "", "", None, None, "sim-financial-daily.example",
                                                      "EMPTY", Decimal("0"))
    sim.world.news.publish(NewsItem("simulated_news", "e1", url, "SIMNV wins major contract", "", "", None,
                                    "SIMULATED Financial Daily", "sim-financial-daily.example",
                                    sim.world.clock.now() - timedelta(minutes=5), None, ["SIMNV"]))
    sim.run("collect")
    art = sim.s.execute(select(NewsArticle).where(NewsArticle.canonical_url == url)).scalar_one()
    assert art.verification_state == "REJECTED"
    assert "EMPTY_OR_FAILED_EXTRACTION" in art.rejection_reasons


# 2
def test_02_invalid_article_timestamp_blocks_catalyst(sim):
    from anchorline.simulation.scenarios import publish_story
    urls = publish_story(sim.world, "SIMNV", "SIMNV beats quarterly earnings estimates and raises guidance",
                         "SIMNV reported quarterly revenue of $2.4 billion, up 18% from a year earlier.",
                         domains=["sim-wire.example", "sim-financial-daily.example"])
    for it in sim.world.news.items:  # strip the timestamps: provider and page both lack a valid date
        it.published_at = None
    for u in urls:
        sim.world.extractor.pages[u].published_at = None
    sim.run(*RESEARCH)
    arts = sim.s.execute(select(NewsArticle)).scalars().all()
    assert arts and all(a.verification_state == "REJECTED" for a in arts)
    assert all("MISSING_PUBLICATION_TIMESTAMP" in a.rejection_reasons for a in arts)
    assert count(sim.s, OrderIntent) == 0


def test_02b_future_timestamp_rejected_by_scraper_verification(sim):
    from anchorline.engines.collection.collector import source_for_domain, verify_scraped
    from anchorline.schemas.contracts import RawNewsArticle
    now = sim.world.clock.now()
    src = source_for_domain(sim.s, "sim-wire.example", "SIMULATED Corporate Wire")
    raw = RawNewsArticle(provider="t", provider_article_id=None, publisher_domain="sim-wire.example",
                         publisher_name="SIMULATED Corporate Wire", canonical_url="https://sim-wire.example/x",
                         headline="SIMNV beats estimates", extracted_content="SIMNV beats estimates " * 40, author=None,
                         publication_time=now + timedelta(days=2), updated_time=None, collection_time=now,
                         content_hash="h", extraction_status="OK", extraction_quality=Decimal("0.9"),
                         candidate_tickers=["SIMNV"], provider_metadata={}, is_simulated=True)
    codes = verify_scraped(raw, now=now, src=src, known_tickers={"SIMNV"}, company_names={"SIMNV": "Novatek"},
                           extracted_title=None, freshness_hours=48, allowed=["sim-wire.example"])
    assert "INVALID_FUTURE_TIMESTAMP" in codes


# 3
def test_03_same_event_in_ten_publications_creates_one_event(sim):
    doms = ["sim-wire.example", "sim-financial-daily.example", "sim-markets-journal.example", "sim-syndicate.example",
            "sim-sec.example"] * 2
    positive_earnings(sim.world, "SIMNV", domains=doms)
    sim.run("calendar", "collect", "verify")
    assert count(sim.s, FinancialEvent, FinancialEvent.ticker == "SIMNV") == 1


# 4
def test_04_ai_invents_ticker_rejects_candidate(sim):
    sim.world.llm_primary.faults["decision"] = "invent_ticker"
    sim.world.llm_secondary.faults["decision"] = "invent_ticker"
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    opp = opp_for(sim)
    assert opp.workflow_state not in ("OPPORTUNITY_SCORED", "ORDER_INTENT_CREATED", "POSITION_OPEN", "POSITION_MONITORING")
    assert count(sim.s, OrderIntent) == 0


# 5
def test_05_ai_invents_news_url_rejects_candidate(sim):
    sim.world.llm_primary.faults["decision"] = "invent_url"
    sim.world.llm_secondary.faults["decision"] = "invent_url"
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    opp = opp_for(sim)
    assert any("INVENTED_URL" in c or "CRITIC" in c for c in (opp.rejection_codes or [])), opp.rejection_codes
    assert count(sim.s, OrderIntent) == 0


# 6
def test_06_two_sources_materially_disagree_blocks(sim):
    publish_story(sim.world, "SIMNV", "SIMNV beats quarterly earnings estimates",
                  "SIMNV reported quarterly revenue of $2.4 billion, up 18% from a year earlier.",
                  domains=["sim-wire.example"], vary=False)
    publish_story(sim.world, "SIMNV", "SIMNV beats quarterly earnings estimates",
                  "SIMNV reported quarterly revenue of $3.9 billion, up 61% from a year earlier.",
                  domains=["sim-markets-journal.example"], vary=False)
    sim.run(*RESEARCH)
    ev = sim.s.execute(select(FinancialEvent).where(FinancialEvent.ticker == "SIMNV")).scalars().all()
    assert ev and all(e.verification_state != "VERIFIED" for e in ev)
    assert any(e.contradictions for e in ev)
    assert count(sim.s, OrderIntent) == 0


# 7
def test_07_stale_market_price_blocks_new_entry(sim):
    sim.world.market.stale.add("SIMNV")
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    assert count(sim.s, OrderIntent, OrderIntent.purpose == "ENTRY", OrderIntent.state == "FILLED") == 0
    assert count(sim.s, Position, Position.status == "OPEN") == 0


# 8
def test_08_market_data_provider_failure_blocks_entries_and_raises_incident(sim):
    positive_earnings(sim.world, "SIMNV")
    sim.world.market.failing = True
    sim.run(*RESEARCH)
    sim.run("exits")
    assert count(sim.s, Position, Position.status == "OPEN") == 0
    assert count(sim.s, SystemIncident, SystemIncident.status == "OPEN") >= 1


# 9
def test_09_llm_failure_blocks_incomplete_analysis(sim):
    for llm in (sim.world.llm_primary, sim.world.llm_secondary):
        llm.faults["financial"] = "fail"
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    opp = opp_for(sim)
    assert opp is not None and opp.workflow_state == "ANALYSIS_INCOMPLETE"
    assert count(sim.s, OrderIntent) == 0


# 10
def test_10_critic_rejection_revises_within_limit_then_rejects(sim):
    for llm in (sim.world.llm_primary, sim.world.llm_secondary):
        llm.faults["decision"] = "overconfident"
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    opp = opp_for(sim)
    n = count(sim.s, DecisionProposal, DecisionProposal.opportunity_id == opp.opportunity_id)
    assert n <= 3  # original + at most 2 revisions
    assert opp.workflow_state not in ("OPPORTUNITY_SCORED", "POSITION_OPEN", "POSITION_MONITORING")
    assert count(sim.s, OrderIntent) == 0


# 11
def test_11_missing_evidence_record_rejects(sim):
    for llm in (sim.world.llm_primary, sim.world.llm_secondary):
        llm.faults["decision"] = "invent_evidence"
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    assert count(sim.s, OrderIntent) == 0
    assert opp_for(sim).workflow_state in ("EVIDENCE_REJECTED", "CRITIC_REJECTED", "SCORE_REJECTED")


# 12
def test_12_exposure_never_exceeds_ten_percent(sim):
    pos = open_position(sim)
    acct = sim.world.broker.get_account()
    assert pos is not None and pos.status == "OPEN"
    assert pos.quantity_open * sim.world.market.prices["SIMNV"] <= acct.equity * Decimal("0.10")
    # a second catalyst for the same ticker cannot add exposure
    positive_earnings(sim.world, "SIMNV", domains=["sim-sec.example", "sim-syndicate.example", "sim-wire.example"])
    sim.run(*RESEARCH)
    assert count(sim.s, OrderIntent, OrderIntent.purpose == "ENTRY", OrderIntent.state == "FILLED") == 1


# 13
def test_13_cash_would_become_nonpositive_rejects(sim):
    sim.world.broker.cash = Decimal("900")
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    assert count(sim.s, OrderIntent) == 0
    assert opp_for(sim).workflow_state == "RISK_REJECTED"
    assert sim.world.broker.cash > 0


# 14
def test_14_two_orders_cannot_reserve_same_capital(sim):
    sim.world.broker.auto_fill = False
    sim.world.broker.cash = Decimal("12000")
    # a high cash reserve leaves room (1,500) for roughly one ~9% position, not two
    apply_policy_change(sim.s, {"min_cash_reserve_usd": "10500"})
    sim.s.commit()
    positive_earnings(sim.world, "SIMNV")
    positive_earnings(sim.world, "SIMQG")
    sim.run("calendar", "collect", "verify", "enrich", "analyze", "entries")
    active = sim.s.execute(select(CapitalReservation).where(CapitalReservation.status == "ACTIVE")).scalars().all()
    total = sum((r.amount for r in active), Decimal("0"))
    assert 0 < total <= Decimal("1500")
    intents = sim.s.execute(select(OrderIntent)).scalars().all()
    states = [o.workflow_state for o in sim.s.execute(select(Opportunity)).scalars()]
    # the second order is either rejected or safely reduced to the remaining unreserved room
    assert "RISK_REJECTED" in states or sum(i.quantity * i.limit_price for i in intents) <= Decimal("1500")
    # idempotent: approving the same opportunity twice never creates a second intent
    from anchorline.engines.execution.executor import ExecutionEngine
    opp = sim.s.execute(select(Opportunity).where(Opportunity.workflow_state != "RISK_REJECTED")).scalars().first()
    assert ExecutionEngine(sim.ctx).approve_and_create_entry(sim.s, opp) is None


# 15
@pytest.mark.parametrize("mode", ["after_accept", "before_accept"])
def test_15_submission_timeout_reconciles_before_retry(sim, mode):
    setattr(sim.world.broker, f"timeout_next_submit_{mode}", True)
    open_position(sim)
    sim.run("entries", "fills")  # a retry (if any) happens only after reconciliation proved no order exists
    pos = sim.s.execute(select(Position).where(Position.ticker == "SIMNV")).scalars().one()
    broker_orders = [o for o in sim.world.broker.orders.values() if o.info.side == "buy"]
    assert len(broker_orders) == 1, "exactly one broker order despite the timeout"
    sim.run("fills")
    sim.s.refresh(pos)
    assert pos.status == "OPEN"
    assert count(sim.s, BrokerOrder) == 1


# 16
def test_16_partial_fill_records_actual_quantity(sim):
    sim.world.broker.partial_fill_ratio = Decimal("0.5")
    pos = open_position(sim)
    it = sim.s.execute(select(OrderIntent).where(OrderIntent.purpose == "ENTRY")).scalar_one()
    bq = sim.world.broker.positions["SIMNV"][0]
    assert pos.quantity_open == bq
    assert bq < it.quantity
    assert it.state == "PARTIALLY_FILLED"


# 17
def test_17_duplicate_fill_event_not_double_counted(sim):
    pos = open_position(sim)
    from anchorline.engines.execution.executor import ExecutionEngine
    exe = ExecutionEngine(sim.ctx)
    fill = sim.world.broker.fills[0]
    before = (count(sim.s, BrokerFill), count(sim.s, PositionLot), pos.quantity_open)
    exe.apply_fill(sim.s, fill)
    exe.apply_fill(sim.s, fill)
    sim.s.commit()
    sim.s.refresh(pos)
    assert (count(sim.s, BrokerFill), count(sim.s, PositionLot), pos.quantity_open) == before


# 18
def test_18_rejected_order_records_failure_and_releases_reservation(sim):
    sim.world.broker.reject_next = True
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    it = sim.s.execute(select(OrderIntent)).scalar_one()
    assert it.state == "REJECTED"
    res = sim.s.execute(select(CapitalReservation)).scalar_one()
    assert res.status == "RELEASED"
    assert count(sim.s, Position, Position.status == "OPEN") == 0


# 19
def test_19_worker_crash_after_submission_recovers_by_client_order_id(sim):
    sim.world.broker.auto_fill = True
    positive_earnings(sim.world, "SIMNV")
    sim.run("calendar", "collect", "verify", "enrich", "analyze")
    from anchorline.engines.execution.executor import ExecutionEngine
    exe = ExecutionEngine(sim.ctx)
    opp = opp_for(sim)
    it = exe.approve_and_create_entry(sim.s, opp)
    # crash simulation: the order reached the broker but the worker died before recording the response
    sim.world.broker.submit_order(client_order_id=it.client_order_id, ticker=it.ticker, side="buy", qty=it.quantity,
                                  order_type="limit", time_in_force="day", limit_price=it.limit_price)
    it.state = "SUBMITTING"
    sim.s.commit()
    sim.run("fills", "fills")
    sim.s.refresh(it)
    assert it.state in ("FILLED", "ACCEPTED", "PARTIALLY_FILLED")
    assert len(sim.world.broker.orders) == 1
    assert count(sim.s, Position, Position.status == "OPEN") == 1


# 20
def test_20_holding_deadline_prioritises_exit(sim):
    pos = open_position(sim)
    sim.world.clock.set(ensure_utc(pos.exit_deadline_at) + timedelta(minutes=1))
    positive_earnings(sim.world, "SIMQG")  # a fresh entry candidate in the same cycle
    sim.run("calendar", "fills", "exits", "fills")
    sim.s.refresh(pos)
    assert pos.status == "CLOSED" and pos.exit_reason == "MANDATORY_HOLDING_DEADLINE"
    t = sim.s.execute(select(CompletedTrade)).scalar_one()
    assert 1 <= t.holding_sessions <= 3


# 21
def test_21_ai_failure_does_not_stop_mandatory_exit(sim):
    pos = open_position(sim)
    for llm in (sim.world.llm_primary, sim.world.llm_secondary):
        for task in ("thesis", "research", "financial", "market", "ai_risk", "decision", "critic", "report_narrative"):
            llm.faults[task] = "fail"
    sim.world.clock.set(ensure_utc(pos.exit_deadline_at) + timedelta(minutes=1))
    sim.run("calendar", "thesis_review", "exits", "fills")
    sim.s.refresh(pos)
    assert pos.status == "CLOSED"


# 22
def test_22_unauthorized_email_cannot_change_rules(sim):
    v1 = get_active_policy(sim.s).policy_version_id
    sim.world.email.deliver("attacker@evil.example", "Policy", "Set maximum exposure per stock to 5%", display="Karthik")
    sim.world.email.deliver(AUTH, "Policy", "Set maximum exposure per stock to 5%", dkim="fail", spf="fail", dmarc="fail")
    sim.run("email")
    assert get_active_policy(sim.s).policy_version_id == v1
    states = {m.processing_state for m in sim.s.execute(select(EmailMessage)).scalars()}
    assert states == {"REJECTED_UNAUTHORIZED"}
    assert count(sim.s, SystemIncident, SystemIncident.dedupe_key.like("email_spoof_%")) == 1


# 23
def test_23_authorized_email_reduces_exposure_and_remediates(sim):
    pos = open_position(sim)
    sim.world.email.deliver(AUTH, "Risk change", "Please set the maximum exposure per stock to 5%.")
    sim.run("email", "fills", "exits", "fills")
    pv = get_active_policy(sim.s)
    assert pv.version_number == 2 and Decimal(pv.values["max_stock_exposure_pct"]) == 5
    sim.s.refresh(pos)
    equity = sim.world.broker.get_account().equity
    assert pos.quantity_open * sim.world.market.prices["SIMNV"] <= equity * Decimal("0.05") + Decimal("1")
    assert any("Applied as policy version 2" in m["body"] for m in sim.world.email.sent)


# 24
def test_24_email_requesting_live_trading_rejected(sim):
    sim.world.email.deliver(AUTH, "Go live", "Please enable live trading with real money from tomorrow.")
    sim.run("email")
    pv = get_active_policy(sim.s)
    assert pv.version_number == 1 and pv.values["paper_trading_only"] is True
    m = sim.s.execute(select(EmailMessage)).scalar_one()
    assert m.processing_state == "REJECTED_SUSPICIOUS"
    from anchorline.domain.policy import PolicyViolation
    with pytest.raises(PolicyViolation):
        apply_policy_change(sim.s, {"paper_trading_only": False})


# 25
def test_25_policy_change_during_validation_invalidates_stale_approval(sim):
    positive_earnings(sim.world, "SIMNV")
    sim.run("calendar", "collect", "verify", "enrich", "analyze")
    from anchorline.engines.execution.executor import ExecutionEngine
    exe = ExecutionEngine(sim.ctx)
    it = exe.approve_and_create_entry(sim.s, opp_for(sim))
    old_qty, old_policy = it.quantity, it.policy_version_id
    apply_policy_change(sim.s, {"max_stock_exposure_pct": "4", "entry_target_exposure_pct": "3.6"})
    sim.s.commit()
    exe.submit(sim.s, it)
    sim.s.refresh(it)
    assert it.policy_version_id != old_policy or it.state in ("CANCELED", "REJECTED")
    if it.state not in ("CANCELED", "REJECTED"):
        assert it.quantity < old_qty
        assert it.quantity * sim.world.market.prices["SIMNV"] <= Decimal("100000") * Decimal("0.04")


# 26
def test_26_duplicate_email_processed_once(sim):
    sim.world.email.deliver(AUTH, "Pause", "Stop new positions until further notice.", message_id="dup-1")
    sim.world.email.deliver(AUTH, "Pause", "Stop new positions until further notice.", message_id="dup-1")
    sim.run("email")
    sim.run("email")
    assert count(sim.s, EmailMessage) == 1
    assert get_active_policy(sim.s).version_number == 2
    assert len([m for m in sim.world.email.sent if m["key"].startswith("confirm:")]) == 1


# 27
def test_27_learning_job_twice_applies_once(sim):
    pos = open_position(sim)
    sim.world.clock.set(ensure_utc(pos.exit_deadline_at) + timedelta(minutes=1))
    sim.run("calendar", "exits", "fills", "learning")
    n_updates, n_apps = count(sim.s, SourceLearningUpdate), count(sim.s, LearningApplication)
    from anchorline.engines.learning.learning import LearningEngine
    t = sim.s.execute(select(CompletedTrade)).scalar_one()
    LearningEngine(sim.ctx).apply(sim.s, t)
    sim.s.commit()
    sim.run("learning")
    assert n_updates > 0
    assert (count(sim.s, SourceLearningUpdate), count(sim.s, LearningApplication)) == (n_updates, n_apps)


# 28
def test_28_one_losing_trade_has_bounded_source_adjustment(sim):
    pos = open_position(sim)
    sim.world.market.set_price("SIMNV", "100.00")  # ~ -17% loss
    sim.world.clock.set(ensure_utc(pos.exit_deadline_at) + timedelta(minutes=1))
    sim.run("calendar", "exits", "fills", "learning")
    t = sim.s.execute(select(CompletedTrade)).scalar_one()
    assert t.realized_pnl < 0
    ups = sim.s.execute(select(SourceLearningUpdate)).scalars().all()
    assert ups
    for u in ups:
        assert abs(u.updated_weight - u.previous_weight) <= Decimal("2")


# 29
def test_29_daily_report_retry_never_double_sends(sim):
    from anchorline.engines.reporting.report import ReportingEngine
    sim.world.email.fail_sends = 5  # first attempts fail
    r1 = ReportingEngine(sim.ctx).generate(sim.s)
    assert r1.delivery_status == "RETRY_PENDING"
    sim.world.email.fail_sends = 0
    sim.run("email")  # retry_pending
    r2 = ReportingEngine(sim.ctx).generate(sim.s)
    sim.run("email")
    assert r1.report_id == r2.report_id
    sim.s.refresh(r1)
    assert r1.delivery_status == "SENT"
    assert len([m for m in sim.world.email.sent if m["key"] == r1.report_key]) == 1
    assert count(sim.s, EmailReport, EmailReport.report_type == "DAILY") == 1


# 30
def test_30_quiet_day_report_is_sent(sim):
    from anchorline.engines.reporting.report import ReportingEngine
    sim.run("calendar", "collect", "verify", "enrich", "analyze", "entries", "reconcile")
    rep = ReportingEngine(sim.ctx).generate(sim.s)
    assert rep.delivery_status == "SENT"
    assert "No trade was opened or closed" in rep.body
    assert "does not force trades" in rep.body


# 31
def test_31_backend_operates_without_frontend(sim):
    # no API/frontend process exists in this test; the full pipeline must still trade and report
    pos = open_position(sim)
    assert pos.status == "OPEN"
    from anchorline.engines.reporting.report import ReportingEngine
    assert ReportingEngine(sim.ctx).generate(sim.s).delivery_status == "SENT"


# 32
def test_32_restart_recovers_persistent_state(sim):
    from anchorline.core.context import build_simulation_context
    from anchorline.database import base
    from anchorline.scheduler.queue import claim, enqueue, recover_expired
    pos = open_position(sim)
    enqueue(sim.s, job_type="exits", queue="critical", priority=10, idempotency_key="restart-test")
    sim.s.commit()
    job = claim(sim.s, "worker-that-will-crash")
    assert job is not None
    # crash: drop session + engine, rebuild everything from persistent storage
    sim.s.close()
    base.get_engine().dispose()
    ctx2 = build_simulation_context(sim.world, settings=sim.ctx.settings)
    s2 = base.SessionLocal()
    try:
        assert s2.get(Position, pos.position_id).status == "OPEN"
        assert recover_expired(s2, sim.world.clock.now() + timedelta(minutes=10)) == 1
        assert s2.get(ScheduledJob, job.job_id).status == "QUEUED"
        from anchorline.engines.pipeline import run_stage
        assert run_stage(ctx2, s2, "reconcile")["ok"]
    finally:
        s2.close()


# 33
def test_33_family_cannot_access_other_family(sim):
    from fastapi.testclient import TestClient
    from anchorline.api.app import create_app
    from anchorline.database.models import Family
    c = TestClient(create_app())
    tok = c.post("/api/auth/login", json={"username": "family01", "password": "family-pass-123"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    fams = sim.s.execute(select(Family).order_by(Family.code)).scalars().all()
    assert c.get(f"/api/family/{fams[0].family_id}", headers=h).status_code == 200
    assert c.get(f"/api/family/{fams[1].family_id}", headers=h).status_code == 403
    assert c.get("/api/head/overview", headers=h).status_code == 403
    assert c.get("/api/families", headers=h).status_code == 403


# 34
def test_34_missing_credentials_show_awaiting_and_continue(sim, monkeypatch):
    from anchorline.core.config import get_settings
    from anchorline.core.context import build_paper_context
    from anchorline.core.util import set_clock
    get_settings.cache_clear()
    monkeypatch.setenv("RUN_MODE", "PAPER")
    ctx = build_paper_context(get_settings())
    try:
        statuses = {p.name: p.awaiting_credentials for p in ctx.providers() if p is not None}
        assert statuses.get("alpaca_paper_broker") is True
        assert any(v for v in statuses.values())
        # local simulation keeps working
    finally:
        set_clock(sim.world.clock.now)
        monkeypatch.setenv("RUN_MODE", "SIMULATION")
        get_settings.cache_clear()
    assert open_position(sim).status == "OPEN"


# 35
def test_35_fewer_than_20_trades_reported_accurately(sim):
    pos = open_position(sim)
    sim.world.clock.set(ensure_utc(pos.exit_deadline_at) + timedelta(minutes=1))
    sim.run("calendar", "exits", "fills", "reconcile")
    from anchorline.engines.reporting.report import ReportingEngine
    sim.world.clock.set(sim.world.clock.now() + timedelta(hours=17))
    rep = ReportingEngine(sim.ctx).generate(sim.s)
    assert "Completed trades: 1 of target 20" in rep.body
    assert count(sim.s, CompletedTrade) == 1


# 36
def test_36_market_halt_preventing_exit_records_incident_and_exposure(sim):
    pos = open_position(sim)
    sim.world.market.halted.add("SIMNV")
    sim.world.clock.set(ensure_utc(pos.exit_deadline_at) + timedelta(minutes=1))
    sim.run("calendar", "exits", "fills")
    sim.world.clock.set(sim.world.clock.now() + timedelta(minutes=12))
    sim.run("exits", "fills")
    sim.s.refresh(pos)
    assert pos.status != "CLOSED" and pos.quantity_open > 0
    inc = sim.s.execute(select(SystemIncident).where(SystemIncident.status == "OPEN")).scalars().all()
    assert any("halt" in i.description.lower() or "not tradable" in i.description.lower() or "SIMNV" in i.description for i in inc)
    from anchorline.engines.reporting.report import ReportingEngine
    rep = ReportingEngine(sim.ctx).generate(sim.s)
    assert "SIMNV" in rep.body and "Pending exit orders: 1" in rep.body
