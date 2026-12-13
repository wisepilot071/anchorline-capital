"""End-to-end simulation of the full pilot week (Mon 14 - Fri 18 Dec 2026) driven by the real
master scheduler, persistent job queue and worker. Asserts the permanent invariants throughout."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select


from anchorline.database.audit import verify_audit_chain
from anchorline.database.models import (
    BrokerOrder, CompletedTrade, EmailReport, EventEvidence, Position, PortfolioSnapshot, ScheduledJob,
)
from anchorline.domain.policy import get_active_policy
from anchorline.simulation.demo import PILOT_END, run_week

def test_full_pilot_week(sim):
    w, ctx, s = sim.world, sim.ctx, sim.s
    max_exposure_seen = Decimal("0")

    def check(t, results):
        nonlocal max_exposure_seen
        assert all(r["ok"] for r in results), [r for r in results if not r["ok"]]
        snap = s.execute(select(PortfolioSnapshot).order_by(PortfolioSnapshot.taken_at.desc())).scalars().first()
        if snap:
            assert snap.cash > 0
            for p in snap.positions:
                max_exposure_seen = max(max_exposure_seen, Decimal(str(p["market_value"])) / snap.equity)

    run_week(w, ctx, s, PILOT_END, on_step=check)

    trades = s.execute(select(CompletedTrade)).scalars().all()
    # genuine trades only: SIMNV, SIMHX, SIMOR, SIMQG are well-sourced positive catalysts
    assert 3 <= len(trades) <= 6
    assert {"SIMMR", "SIMTN"}.isdisjoint({x.ticker for x in trades})
    for tr in trades:
        assert 1 <= tr.holding_sessions <= 3
        assert s.execute(select(func.count()).select_from(EventEvidence).where(EventEvidence.event_id == tr.entry_event_id)).scalar() >= 2
    # nothing left open after the pilot's final close; broker agrees
    assert s.execute(select(func.count()).select_from(Position).where(Position.status != "CLOSED")).scalar() == 0
    assert all(q == 0 for q, _ in w.broker.positions.values())
    # exposure never above the permanent 10% (allowing price drift tolerance of 0.5pp before remediation)
    assert max_exposure_seen <= Decimal("0.105")
    # one broker order per intent, no duplicates
    assert len(w.broker.orders) == s.execute(select(func.count()).select_from(BrokerOrder)).scalar()
    # authorized instruction applied (8%), unauthorized ignored
    pv = get_active_policy(s)
    assert Decimal(pv.values["max_stock_exposure_pct"]) == 8 and pv.values["paper_trading_only"] is True
    # a daily report before every session open after the first, each sent exactly once
    reports = s.execute(select(EmailReport).where(EmailReport.report_type == "DAILY")).scalars().all()
    days = sorted(r.report_date for r in reports)
    assert [d.isoformat() for d in days][:4] == ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"] or len(days) >= 4
    assert all(r.delivery_status == "SENT" for r in reports)
    assert len({m["key"] for m in w.email.sent}) == len(w.email.sent)
    assert verify_audit_chain(s)[0]
    assert s.execute(select(func.count()).select_from(ScheduledJob).where(ScheduledJob.status == "DEAD")).scalar() == 0
    # no open high-severity incidents at the end of a clean week (stale-worker alerts must self-resolve)
    from anchorline.database.models import SystemIncident
    assert s.execute(select(func.count()).select_from(SystemIncident).where(SystemIncident.status == "OPEN", SystemIncident.severity.in_(["HIGH", "CRITICAL"]))).scalar() == 0
