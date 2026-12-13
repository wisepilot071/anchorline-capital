"""Daily AI budget: once reached, every AI consumer fails safe and deterministic controls keep working."""
from decimal import Decimal

from sqlalchemy import select

from anchorline.database.models import EmailMessage, FinancialEvent, Opportunity, PolicyVersion, SystemIncident
from anchorline.engines.reporting.report import ReportingEngine
from anchorline.simulation.scenarios import positive_earnings
from tests.conftest import open_position

AUTH = "squad_1@pg27.mesaschool.co"


def test_budget_exhausted_pauses_analysis_without_rejecting_candidates(sim):
    sim.ctx.settings.DAILY_AI_BUDGET_USD = Decimal("0")  # simulated calls cost $0, so 0 >= 0 means exhausted
    positive_earnings(sim.world, "SIMNV")
    out = sim.run("calendar", "collect", "verify", "enrich", "analyze", "entries")
    assert out["verify"]["skipped"] == out["analyze"]["skipped"] == "AI_BUDGET_EXHAUSTED"
    assert sim.s.execute(select(FinancialEvent)).scalars().first() is None  # collected news waits; nothing rejected
    assert sim.s.execute(select(SystemIncident).where(SystemIncident.component == "cost")).scalars().first() is not None
    # budget restored -> the same catalyst proceeds normally
    sim.ctx.settings.DAILY_AI_BUDGET_USD = Decimal("15")
    sim.run("verify", "enrich", "analyze")
    opp = sim.s.execute(select(Opportunity).where(Opportunity.ticker == "SIMNV")).scalars().one()
    assert opp.final_decision_id is not None
    inc = sim.s.execute(select(SystemIncident).where(SystemIncident.component == "cost")).scalars().one()
    assert inc.status == "RESOLVED"


def test_budget_exhausted_email_uses_deterministic_parser_and_report_uses_template(sim):
    sim.run("calendar")
    sim.ctx.settings.DAILY_AI_BUDGET_USD = Decimal("0")
    sim.world.email.deliver(AUTH, "Risk", "Set maximum exposure per stock to 8%")
    sim.run("email")
    em = sim.s.execute(select(EmailMessage)).scalars().one()
    assert em.processing_state == "APPLIED"
    active = sim.s.execute(select(PolicyVersion).where(PolicyVersion.is_active.is_(True))).scalars().one()
    assert Decimal(active.values["max_stock_exposure_pct"]) == Decimal("8")
    rep = ReportingEngine(sim.ctx).generate(sim.s)
    assert rep.narrative_source == "TEMPLATE" and rep.delivery_status == "SENT"


def test_budget_exhausted_never_blocks_mandatory_exit(sim):
    pos = open_position(sim)
    assert pos is not None
    sim.ctx.settings.DAILY_AI_BUDGET_USD = Decimal("0")
    sim.at(2026, 12, 16, 20, 45)  # Wed 15:45 ET: past the 3rd-session exit buffer
    sim.run("calendar", "exits", "fills", "exits", "fills")
    sim.s.refresh(pos)
    assert pos.status == "CLOSED"
