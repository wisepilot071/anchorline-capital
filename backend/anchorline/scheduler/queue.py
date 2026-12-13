"""Persistent, database-backed job queue (spec 5: equivalent of a broker-backed queue).

* Jobs survive restarts (rows in ``scheduled_jobs``).
* ``idempotency_key`` is unique: the same logical job is never enqueued twice.
* Claiming is a conditional UPDATE (compare-and-set on status/lease), so two workers can
  never run the same job; expired leases are recovered by the watchdog.
* Failures retry with exponential backoff up to ``max_attempts`` then move to DEAD with an incident.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anchorline.core.util import ensure_utc, utcnow
from anchorline.database.models import ScheduledJob
from anchorline.engines.reliability.ops import raise_incident
from anchorline.core.security import redact

LEASE_SECONDS = 300


def enqueue(s: Session, *, job_type: str, queue: str, priority: int, idempotency_key: str, payload: dict | None = None,
            run_after: datetime | None = None, max_attempts: int = 5, correlation_id: str | None = None) -> ScheduledJob | None:
    existing = s.execute(select(ScheduledJob).where(ScheduledJob.idempotency_key == idempotency_key)).scalar_one_or_none()
    if existing:
        return existing
    job = ScheduledJob(job_type=job_type, queue=queue, priority=priority, idempotency_key=idempotency_key,
                       payload=payload or {}, status="QUEUED", run_after=run_after or utcnow(), attempts=0,
                       max_attempts=max_attempts, correlation_id=correlation_id)
    try:
        with s.begin_nested():
            s.add(job)
    except IntegrityError:
        return s.execute(select(ScheduledJob).where(ScheduledJob.idempotency_key == idempotency_key)).scalar_one_or_none()
    s.flush()
    return job


def claim(s: Session, worker_id: str, queues: list[str] | None = None, now: datetime | None = None) -> ScheduledJob | None:
    now = now or utcnow()
    q = select(ScheduledJob.job_id).where(ScheduledJob.status == "QUEUED", ScheduledJob.run_after <= now)
    if queues:
        q = q.where(ScheduledJob.queue.in_(queues))
    for job_id in s.execute(q.order_by(ScheduledJob.priority, ScheduledJob.run_after).limit(10)).scalars().all():
        res = s.execute(update(ScheduledJob).where(ScheduledJob.job_id == job_id, ScheduledJob.status == "QUEUED")
                        .values(status="RUNNING", locked_by=worker_id, lease_expires_at=now + timedelta(seconds=LEASE_SECONDS),
                                attempts=ScheduledJob.attempts + 1, updated_at=now))
        s.commit()
        if res.rowcount == 1:
            return s.get(ScheduledJob, job_id)
    return None


def complete(s: Session, job: ScheduledJob, worker_id: str) -> bool:
    res = s.execute(update(ScheduledJob).where(ScheduledJob.job_id == job.job_id, ScheduledJob.locked_by == worker_id,
                                               ScheduledJob.status == "RUNNING")
                    .values(status="SUCCEEDED", finished_at=utcnow(), lease_expires_at=None, updated_at=utcnow()))
    s.commit()
    return res.rowcount == 1


def fail(s: Session, job: ScheduledJob, worker_id: str, error: str) -> str:
    s.refresh(job)
    if job.locked_by != worker_id:
        return job.status
    if job.attempts >= job.max_attempts:
        job.status, job.finished_at = "DEAD", utcnow()
        raise_incident(s, severity="HIGH", component="job_queue", dedupe_key=f"job_dead:{job.job_type}",
                       description=f"job {job.job_type} exhausted retries: {error[:200]}", affected=[job.job_id])
    else:
        job.status = "QUEUED"
        job.run_after = utcnow() + timedelta(seconds=min(600, 5 * 2 ** job.attempts))
    error = redact(error)
    job.last_error, job.locked_by, job.lease_expires_at, job.updated_at = error[:500], None, None, utcnow()
    s.commit()
    return job.status


def extend_lease(s: Session, job: ScheduledJob, worker_id: str) -> bool:
    res = s.execute(update(ScheduledJob).where(ScheduledJob.job_id == job.job_id, ScheduledJob.locked_by == worker_id)
                    .values(lease_expires_at=utcnow() + timedelta(seconds=LEASE_SECONDS)))
    s.commit()
    return res.rowcount == 1


def recover_expired(s: Session, now: datetime | None = None) -> int:
    """Watchdog: jobs whose worker died (lease expired) return to the queue."""
    now = now or utcnow()
    n = 0
    for job in s.execute(select(ScheduledJob).where(ScheduledJob.status == "RUNNING")).scalars().all():
        if job.lease_expires_at is not None and ensure_utc(job.lease_expires_at) < now:
            job.status, job.locked_by, job.lease_expires_at = "QUEUED", None, None
            job.last_error = "lease expired: worker presumed dead; re-queued"
            n += 1
    if n:
        raise_incident(s, severity="MEDIUM", component="watchdog", dedupe_key="jobs_recovered",
                       description=f"{n} job(s) recovered from expired leases")
    s.commit()
    return n
