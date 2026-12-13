"""AI evaluation: schema validity, fallback, grounding and fail-closed behaviour under injected faults."""
from __future__ import annotations

from sqlalchemy import select

from anchorline.database.models import AgentAnalysis, CriticReview, Opportunity, OrderIntent
from anchorline.simulation.scenarios import positive_earnings

RESEARCH = ("calendar", "collect", "verify", "enrich", "analyze", "entries", "fills")


def test_invalid_json_from_primary_falls_back_to_secondary(sim):
    sim.world.llm_primary.faults["research"] = "invalid_json"
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    rows = sim.s.execute(select(AgentAnalysis).where(AgentAnalysis.agent.like("RESEARCH%"))).scalars().all()
    assert any(not r.valid for r in rows) and any(r.valid for r in rows)
    assert any(r.valid and r.provider == "simulated_llm_secondary" for r in rows)
    opp = sim.s.execute(select(Opportunity)).scalars().first()
    assert opp.workflow_state in ("POSITION_MONITORING", "POSITION_OPEN", "ORDER_SUBMITTED")


def test_both_providers_invalid_fails_closed(sim):
    for llm in (sim.world.llm_primary, sim.world.llm_secondary):
        llm.faults["market"] = "invalid_json"
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    assert sim.s.execute(select(OrderIntent)).first() is None
    assert sim.s.execute(select(Opportunity)).scalars().first().workflow_state == "ANALYSIS_INCOMPLETE"


def test_critic_is_independent_provider_when_available(sim):
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    reviews = sim.s.execute(select(CriticReview)).scalars().all()
    assert reviews and all(r.independent_provider and r.provider == "simulated_llm_secondary" for r in reviews)


def test_every_analysis_cites_only_known_evidence(sim):
    positive_earnings(sim.world, "SIMNV")
    sim.run(*RESEARCH)
    from anchorline.database.models import EventEvidence
    known = {e.evidence_id for e in sim.s.execute(select(EventEvidence)).scalars()}
    for a in sim.s.execute(select(AgentAnalysis).where(AgentAnalysis.valid.is_(True))).scalars():
        for key in ("evidence_ids", "supporting_evidence_ids", "supporting_evidence"):
            for ev in (a.output or {}).get(key, []) or []:
                assert ev in known, (a.agent, ev)


def test_single_unverified_blog_source_never_trades(sim):
    positive_earnings(sim.world, "SIMNV", domains=["sim-blog.example"])
    sim.run(*RESEARCH)
    assert sim.s.execute(select(OrderIntent)).first() is None


def test_negative_catalyst_does_not_open_long(sim):
    from anchorline.simulation.scenarios import publish_story
    publish_story(sim.world, "SIMMR", "SIMMR cuts guidance after quarterly revenue miss and announces recall",
                  "SIMMR lowered its full-year revenue guidance to $4.1 billion after a quarterly miss and a product recall.",
                  domains=["sim-wire.example", "sim-financial-daily.example", "sim-markets-journal.example"])
    sim.run(*RESEARCH)
    assert sim.s.execute(select(OrderIntent)).first() is None


def test_thin_liquidity_stock_not_traded(sim):
    positive_earnings(sim.world, "SIMTN")
    sim.run(*RESEARCH)
    assert sim.s.execute(select(OrderIntent).where(OrderIntent.ticker == "SIMTN")).first() is None
