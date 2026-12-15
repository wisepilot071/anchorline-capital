import pytest
from decimal import Decimal
from sqlalchemy import select
from anchorline.database.models import OrderIntent
from anchorline.domain.policy import get_active_policy
from anchorline.engines.exits.exit_engine import ExitEngine
from anchorline.engines.risk.engine import RiskEngine, RiskResult
from tests.conftest import open_position


def test_size_bounds(sim):
    engine = RiskEngine(sim.ctx)
    engine._opp_snapshot = {"liquidity_context": {"avg_daily_volume_20d": 10000000}}
    for equity, allowed in [(1000, False), (1000000, True)]:
        res = RiskResult(False)
        engine._size(sim.s, res, "SIMNV", dict(equity=equity, cash=equity, positions={}),
                     get_active_policy(sim.s), Decimal("55"))
        assert ("ENTRY_OUTSIDE_USD_RANGE" not in res.codes) == allowed
        if allowed:
            assert 9900 <= res.notional <= 10000


def test_loss_boundary_and_single_exit(sim):
    p = open_position(sim)
    engine = ExitEngine(sim.ctx)
    threshold = p.average_entry_price * Decimal("0.90")
    sim.ctx.broker.market.prices[p.ticker] = threshold + Decimal("0.01")
    assert not engine.mandatory_scan(sim.s)
    sim.ctx.broker.market.prices[p.ticker] = threshold
    engine.mandatory_scan(sim.s)
    engine.mandatory_scan(sim.s)
    order = sim.s.scalars(select(OrderIntent).where(OrderIntent.side == "sell")).one()
    assert order.exit_reason == "STOP_LOSS_10_PERCENT" and order.quantity == p.quantity_open
    sim.run("exits", "fills")
    assert not sim.ctx.broker.list_positions()


def test_paper_profit_target(sim, monkeypatch):
    from types import SimpleNamespace
    p = open_position(sim)
    engine = ExitEngine(sim.ctx)
    monkeypatch.setattr(engine, "ctx", SimpleNamespace(mode="PAPER", now=sim.ctx.now,
                        broker=sim.ctx.broker, settings=sim.ctx.settings))
    threshold = p.average_entry_price * Decimal("1.10")
    sim.ctx.broker.market.prices[p.ticker] = threshold - Decimal("0.01")
    assert not engine.mandatory_scan(sim.s)
    sim.ctx.broker.market.prices[p.ticker] = threshold
    engine.mandatory_scan(sim.s)
    engine.mandatory_scan(sim.s)
    order = sim.s.scalars(select(OrderIntent).where(OrderIntent.side == "sell")).one()
    assert order.exit_reason == "TAKE_PROFIT_10_PERCENT" and order.quantity == p.quantity_open
    sim.run("exits", "fills")
    assert not sim.ctx.broker.list_positions()


@pytest.mark.parametrize("factor", ["1.02", "0.98", "1.00"])
def test_same_day_exit_winner_and_loser(sim, factor):
    from anchorline.domain.policy import apply_policy_change
    a = open_position(sim)
    sim.ctx.broker.market.set_price(a.ticker, a.average_entry_price * Decimal(factor))
    apply_policy_change(sim.s, {"max_holding_sessions": 1})
    sim.s.commit()
    sim.at(2026, 12, 14, 20, 29)
    sim.run("exits")
    assert len(sim.ctx.broker.list_positions()) == 1
    sim.at(2026, 12, 14, 20, 30)
    sim.run("exits", "fills")
    assert not sim.ctx.broker.list_positions()
    assert a.exit_reason == "MANDATORY_HOLDING_DEADLINE"


def test_pending_entry_canceled_at_cutoff(sim):
    from anchorline.domain.policy import apply_policy_change
    sim.ctx.broker.auto_fill = False
    open_position(sim)
    assert sim.ctx.broker.list_open_orders()
    apply_policy_change(sim.s, {"max_holding_sessions": 1})
    sim.s.commit()
    sim.at(2026, 12, 14, 20, 30)
    sim.run("exits", "fills")
    assert not sim.ctx.broker.list_open_orders()
    assert not sim.ctx.broker.list_positions()
