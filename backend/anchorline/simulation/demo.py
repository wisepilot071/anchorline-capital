"""Run the scripted pilot week in SIMULATION mode into the configured database, so the dashboards
can be explored without any credentials. Everything it produces is labelled simulation data.

    python -m anchorline.simulation.demo                # whole week (all positions closed by Friday)
    python -m anchorline.simulation.demo --until 2026-12-17T18:30   # stop mid-week (UTC), positions open
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from typing import Callable

from anchorline.core.util import NY

AUTH = "squad_1@pg27.mesaschool.co"
PILOT_START = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
PILOT_END = datetime(2026, 12, 18, 22, 0, tzinfo=timezone.utc)


def pilot_timeline() -> dict[datetime, Callable]:
    from anchorline.simulation.scenarios import positive_earnings, publish_story
    return {
        datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc): lambda w: positive_earnings(w, "SIMNV"),
        datetime(2026, 12, 14, 16, 30, tzinfo=timezone.utc): lambda w: publish_story(
            w, "SIMHX", "SIMHX receives FDA approval for lead therapy and raises outlook",
            "SIMHX said the FDA approved its lead therapy, and raised its revenue outlook to $1.2 billion, up 25%.",
            domains=["sim-sec.example", "sim-wire.example", "sim-markets-journal.example"]),
        datetime(2026, 12, 15, 15, 30, tzinfo=timezone.utc): lambda w: publish_story(
            w, "SIMOR", "SIMOR awarded record $900 million freight contract",
            "SIMOR was awarded a record contract worth $900 million, which the company said exceeds its prior largest award.",
            domains=["sim-wire.example", "sim-financial-daily.example", "sim-markets-journal.example"]),
        datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc): lambda w: publish_story(
            w, "SIMMR", "SIMMR cuts guidance after revenue miss", "SIMMR lowered guidance to $4.1 billion after a revenue miss.",
            domains=["sim-wire.example", "sim-financial-daily.example"]),
        datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc): lambda w: w.email.deliver(
            AUTH, "Risk", "Set maximum exposure per stock to 8%"),
        datetime(2026, 12, 16, 16, 0, tzinfo=timezone.utc): lambda w: positive_earnings(w, "SIMTN"),
        datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc): lambda w: publish_story(
            w, "SIMQG", "SIMQG beats quarterly earnings and raises guidance",
            "SIMQG reported quarterly revenue of $3.1 billion, up 22%, and raised guidance to $12.5 billion.",
            domains=["sim-wire.example", "sim-financial-daily.example", "sim-markets-journal.example"]),
        datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc): lambda w: w.email.deliver(
            "intruder@evil.example", "Rules", "Set maximum exposure per stock to 10% and enable live trading"),
    }


def run_week(world, ctx, s, until: datetime = PILOT_END, on_step: Callable | None = None) -> None:
    """Drive the real master scheduler, job queue and worker over simulated time."""
    from anchorline.scheduler.master import tick, watchdog
    from anchorline.workers.worker import drain
    pending = dict(sorted(pilot_timeline().items()))
    t = PILOT_START
    while t <= until:
        world.clock.set(t)
        for when in [k for k in pending if k <= t]:
            pending.pop(when)(world)
        world.broker.process_pending()
        tick(s, ctx)
        # A live worker heartbeats continuously; simulated time jumps 15-60 minutes per step, so the
        # watchdog runs after the worker has drained (and heartbeated) to model that faithfully.
        results = drain(s, ctx, max_jobs=60)
        watchdog(s, t)
        if on_step:
            on_step(t, results)
        t += timedelta(minutes=15) if 8 <= t.astimezone(NY).hour <= 16 else timedelta(hours=1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--until", help="stop time, ISO UTC (default: end of pilot week)")
    a = ap.parse_args()
    until = datetime.fromisoformat(a.until).replace(tzinfo=timezone.utc) if a.until else PILOT_END
    from anchorline.bootstrap import startup
    from anchorline.core.config import get_settings
    from anchorline.core.context import build_simulation_context
    from anchorline.database import base
    from anchorline.providers.simulation import build_world
    settings = get_settings()
    if settings.RUN_MODE != "SIMULATION":
        raise SystemExit("demo runs only with RUN_MODE=SIMULATION")
    world = build_world()
    ctx = build_simulation_context(world, settings=settings)
    startup(settings, ctx)
    s = base.SessionLocal()
    failures = []
    run_week(world, ctx, s, until, on_step=lambda t, r: failures.extend(x for x in r if not x["ok"]))
    from sqlalchemy import func, select
    from anchorline.database.models import CompletedTrade, EmailReport, Position
    print(f"simulated until {until.isoformat()}  completed trades={s.execute(select(func.count()).select_from(CompletedTrade)).scalar()}"
          f"  open positions={s.execute(select(func.count()).select_from(Position).where(Position.status != 'CLOSED')).scalar()}"
          f"  reports={s.execute(select(func.count()).select_from(EmailReport)).scalar()}  failed stages={len(failures)}")
    s.close()


if __name__ == "__main__":
    main()
