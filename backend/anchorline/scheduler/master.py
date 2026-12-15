"""Master scheduler + watchdog (spec 5). One leader at a time (distributed lock).

Enqueues time-bucketed jobs whose idempotency keys make duplicate scheduling harmless,
recovers jobs from dead workers, flags stale heartbeats and makes sure the daily report
is produced 30 minutes before every US market open, including quiet days.
"""
from __future__ import annotations

import argparse
import time
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.core.util import NY, ensure_utc
from anchorline.database.base import SessionLocal
from anchorline.database.models import EmailReport, WorkerHeartbeat
from anchorline.engines.pipeline import STAGE_PRIORITY, STAGE_QUEUE
from anchorline.engines.reliability.ops import get_meta, raise_incident, resolve_incident
from anchorline.scheduler import locks
from anchorline.scheduler.calendar import market_state, session_on
from anchorline.scheduler.queue import enqueue, recover_expired
from anchorline.core.security import redact

LEADER_LOCK = "scheduler_leader"
HEARTBEAT_STALE_SECONDS = 120

# stage -> (interval minutes when market OPEN, interval otherwise or None = skip)
CADENCE = {
    "exits": (1, 15), "fills": (1, 15), "reconcile": (5, 10), "email": (2, 2), "entries": (1, None),
    "collect": (5, 15), "verify": (5, 15), "enrich": (5, 30), "analyze": (5, 30), "health": (5, 10),
    "calendar": (720, 720), "learning": (15, 60), "thesis_review": (30, None), "on_demand_report": (2, 2),
}


def _bucket(now: datetime, minutes: int) -> str:
    epoch_min = int(now.timestamp() // 60)
    return str(epoch_min - epoch_min % minutes)


def tick(s: Session, ctx) -> dict:
    now = ctx.now()
    state = market_state(s, now)
    queued = []
    for stage, (open_iv, closed_iv) in CADENCE.items():
        iv = open_iv if state == "OPEN" else closed_iv
        if iv is None:
            continue
        if stage == "on_demand_report" and not get_meta(s, "on_demand_report_requested"):
            continue
        if stage == "thesis_review" and get_meta(s, "position_review_requested"):
            iv = 1
        key = f"{ctx.mode}:{stage}:{_bucket(now, iv)}"
        probe = stage == "health" and now.minute < iv and ctx.mode == "PAPER"
        j = enqueue(s, job_type=stage, queue=STAGE_QUEUE[stage], priority=STAGE_PRIORITY[stage],
                    idempotency_key=key, payload={"run_checks": True} if probe else None)
        if j is not None and j.status == "QUEUED":
            queued.append(stage)
    # Catch up after downtime only while today's exchange session is still relevant.
    day = now.astimezone(NY).date()
    session = session_on(s, day)
    if ctx.mode == "PAPER" and not ctx.settings.PILOT_START_DATE <= day <= ctx.settings.PILOT_END_DATE:
        session = None
    if session and now >= session.open_utc - timedelta(minutes=ctx.settings.REPORT_MINUTES_BEFORE_OPEN):
        key = f"daily:{ctx.mode}:{day.isoformat()}"
        rep = s.scalar(select(EmailReport).where(EmailReport.report_key == key))
        incident = f"daily_report_late:{day}"
        if rep is None and now < session.close_utc:
            job = enqueue(s, job_type="daily_report", queue="reporting", priority=STAGE_PRIORITY["daily_report"],
                          idempotency_key=f"{ctx.mode}:daily_report:{day}", payload={"report_date": day.isoformat()})
            if job and job.status == "QUEUED":
                queued.append("daily_report")
        if rep and rep.delivery_status == "SENT":
            resolve_incident(s, incident, "Daily report delivered")
        elif now >= session.open_utc - timedelta(minutes=10):
            raise_incident(s, severity="HIGH", component="scheduler", dedupe_key=incident,
                           description="Daily report missed its pre-open delivery window")
    s.commit()
    return {"market_state": state, "queued": queued}


def watchdog(s: Session, now: datetime) -> dict:
    recovered = recover_expired(s, now)
    stale = []
    for hb in s.execute(select(WorkerHeartbeat)).scalars().all():
        age = (now - ensure_utc(hb.last_heartbeat)).total_seconds()
        if hb.status != "STOPPED" and age > HEARTBEAT_STALE_SECONDS:
            replacement = any(other.worker_id != hb.worker_id and other.queues == hb.queues
                              and other.status != "STOPPED"
                              and (now - ensure_utc(other.last_heartbeat)).total_seconds() < HEARTBEAT_STALE_SECONDS
                              for other in s.scalars(select(WorkerHeartbeat)))
            if replacement:
                hb.status = "STOPPED"
                resolve_incident(s, f"worker_stale:{hb.worker_id}", "Replacement worker is active")
                continue
            stale.append(hb.worker_id)
            raise_incident(s, severity="HIGH", component="watchdog", dedupe_key=f"worker_stale:{hb.worker_id}",
                           description=f"worker {hb.worker_id} heartbeat {int(age)}s old")
        else:
            resolve_incident(s, f"worker_stale:{hb.worker_id}", "heartbeat fresh")
    s.commit()
    return {"recovered_jobs": recovered, "stale_workers": stale}


def main(argv=None):  # pragma: no cover - process entrypoint
    from anchorline.bootstrap import startup
    from anchorline.core.config import get_settings
    from anchorline.core.context import build_context

    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=float, default=20.0)
    args = ap.parse_args(argv)
    settings = get_settings()
    ctx = build_context(settings)
    if settings.RUN_MODE == "PAPER":
        from anchorline.bootstrap import init_database
        init_database(settings, create_tables=False)
        from anchorline.core.context import assert_environment
        with SessionLocal() as check:
            assert_environment(check, settings.RUN_MODE)
    else:
        startup(settings, ctx)
    owner = locks.make_owner("scheduler")
    while True:
        token = locks.try_acquire(LEADER_LOCK, owner, ttl_seconds=int(args.interval * 3))
        if token is not None:
            s = SessionLocal()
            try:
                tick(s, ctx)
                watchdog(s, ctx.now())
            except Exception as exc:  # noqa: BLE001
                s.rollback()
                print(f"scheduler tick failed: {type(exc).__name__}: {redact(exc)}", flush=True)
            finally:
                s.close()
        time.sleep(args.interval)


if __name__ == "__main__":  # pragma: no cover
    main()
