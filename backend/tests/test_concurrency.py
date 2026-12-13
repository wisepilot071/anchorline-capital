"""Concurrency tests: locks, queue claims and reservations under parallel workers."""
from __future__ import annotations

import threading
from decimal import Decimal

from sqlalchemy import func, select

from anchorline.database.base import SessionLocal
from anchorline.database.models import CapitalReservation, OrderIntent, ScheduledJob
from anchorline.scheduler import locks
from anchorline.scheduler.queue import claim, enqueue
from anchorline.simulation.scenarios import positive_earnings


def test_distributed_lock_mutual_exclusion(sim):
    held, overlaps, lock = [], [], threading.Lock()

    def worker(i):
        with locks.held_lock("unit-test-lock", owner=f"w{i}", ttl_seconds=30, wait_seconds=20):
            with lock:
                held.append(i)
                if len(held) > 1:
                    overlaps.append(tuple(held))
            threading.Event().wait(0.02)
            with lock:
                held.remove(i)
    ts = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert overlaps == []


def test_lock_fencing_token_detects_loss(sim):
    tok = locks.try_acquire("fence", "a", ttl_seconds=30)
    assert tok is not None and locks.verify("fence", "a", tok)
    assert locks.try_acquire("fence", "b", ttl_seconds=30) is None
    locks.release("fence", "a")
    tok_b = locks.try_acquire("fence", "b", ttl_seconds=30)
    assert tok_b is not None and tok_b > tok
    assert not locks.verify("fence", "a", tok)


def test_each_job_claimed_by_exactly_one_worker(sim):
    for i in range(20):
        enqueue(sim.s, job_type="health", queue="system", priority=5, idempotency_key=f"j{i}")
    enqueue(sim.s, job_type="health", queue="system", priority=5, idempotency_key="j0")  # duplicate key ignored
    sim.s.commit()
    assert sim.s.execute(select(func.count()).select_from(ScheduledJob)).scalar() == 20
    claimed, lock = [], threading.Lock()

    def worker(i):
        s = SessionLocal()
        try:
            while True:
                j = claim(s, f"w{i}", now=sim.world.clock.now())
                if j is None:
                    return
                with lock:
                    claimed.append(j.job_id)
        finally:
            s.close()
    ts = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(claimed) == 20 and len(set(claimed)) == 20


def test_parallel_entry_approvals_never_overcommit_capital(sim):
    from anchorline.domain.policy import apply_policy_change
    from anchorline.engines.execution.executor import ExecutionEngine
    from anchorline.database.models import Opportunity
    sim.world.broker.auto_fill = False
    sim.world.broker.cash = Decimal("12000")
    apply_policy_change(sim.s, {"min_cash_reserve_usd": "10500"})
    sim.s.commit()
    for t in ("SIMNV", "SIMQG", "SIMMR", "SIMOR"):
        positive_earnings(sim.world, t)
    sim.run("calendar", "collect", "verify", "enrich", "analyze")
    ids = [o.opportunity_id for o in sim.s.execute(select(Opportunity).where(Opportunity.workflow_state == "OPPORTUNITY_SCORED")).scalars()]
    assert len(ids) >= 2

    def worker(oid):
        s = SessionLocal()
        try:
            ExecutionEngine(sim.ctx).approve_and_create_entry(s, s.get(Opportunity, oid))
        finally:
            s.close()
    ts = [threading.Thread(target=worker, args=(o,)) for o in ids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    sim.s.expire_all()
    total = sum((r.amount for r in sim.s.execute(select(CapitalReservation).where(CapitalReservation.status == "ACTIVE")).scalars()), Decimal("0"))
    assert total <= Decimal("1500")
    assert sim.s.execute(select(func.count()).select_from(OrderIntent)).scalar() >= 1
