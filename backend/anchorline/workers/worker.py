"""Worker process: claims jobs from the persistent queue, runs the stage, heartbeats (spec 5)."""
from __future__ import annotations

import argparse
import socket
import time

from sqlalchemy.orm import Session

from anchorline.core.util import new_id, utcnow
from anchorline.database.base import SessionLocal
from anchorline.database.models import WorkerHeartbeat
from anchorline.engines.pipeline import run_stage
from anchorline.scheduler.queue import claim, complete, fail
from anchorline.core.security import redact


def heartbeat(s: Session, worker_id: str, queues: list[str], status: str = "IDLE", current_job: str | None = None):
    hb = s.get(WorkerHeartbeat, worker_id)
    if hb is None:
        hb = WorkerHeartbeat(worker_id=worker_id, worker_type="worker", queues=queues, hostname=socket.gethostname()[:120],
                             status=status)
        s.add(hb)
    hb.status, hb.current_job, hb.last_heartbeat = status, current_job, utcnow()
    s.commit()


def work_once(s: Session, ctx, worker_id: str, queues: list[str] | None = None) -> dict | None:
    job = claim(s, worker_id, queues, now=ctx.now() if ctx.mode == "SIMULATION" else None)
    if job is None:
        return None
    heartbeat(s, worker_id, queues or [], "BUSY", job.job_id)
    import threading
    from anchorline.scheduler.queue import extend_lease
    done = threading.Event()
    job_id = job.job_id
    def renew():
        from anchorline.database.models import ScheduledJob
        while not done.wait(45):
            with SessionLocal() as session:
                current = session.get(ScheduledJob, job_id)
                if not current or current.status != "RUNNING" or not extend_lease(session, current, worker_id):
                    return
                heartbeat(session, worker_id, queues or [], "BUSY", job_id)
    if ctx.mode == "PAPER":
        threading.Thread(target=renew, daemon=True).start()
    try:
        res = run_stage(ctx, s, job.job_type, job.payload)
    finally:
        done.set()
    if res["ok"]:
        complete(s, job, worker_id)
    else:
        fail(s, job, worker_id, res["error"])
    heartbeat(s, worker_id, queues or [], "IDLE")
    return {"job": job.job_type, **{k: v for k, v in res.items() if k != "trace"}}


def drain(s: Session, ctx, worker_id: str = "sim-worker", queues: list[str] | None = None, max_jobs: int = 200) -> list[dict]:
    out = []
    for _ in range(max_jobs):
        r = work_once(s, ctx, worker_id, queues)
        if r is None:
            break
        out.append(r)
    heartbeat(s, worker_id, queues or [], "IDLE")  # an idle poll is still proof of life
    return out


def main(argv=None):  # pragma: no cover - process entrypoint
    from anchorline.bootstrap import startup
    from anchorline.core.config import get_settings
    from anchorline.core.context import build_context

    ap = argparse.ArgumentParser()
    ap.add_argument("--queues", default="critical,execution,email,system,research,reporting,learning")
    ap.add_argument("--poll", type=float, default=2.0)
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
    worker_id = f"worker-{socket.gethostname()[:40]}-{new_id('w')[-8:]}"
    queues = [q.strip() for q in args.queues.split(",") if q.strip()]
    s = SessionLocal()
    heartbeat(s, worker_id, queues)
    try:
        while True:
            try:
                s.expire_all()
                if work_once(s, ctx, worker_id, queues) is None:
                    heartbeat(s, worker_id, queues)
                    time.sleep(args.poll)
            except Exception as exc:  # noqa: BLE001
                s.rollback()
                print(f"worker loop error: {type(exc).__name__}: {redact(exc)}", flush=True)
                time.sleep(args.poll)
    finally:
        heartbeat(s, worker_id, queues, "STOPPED")
        s.close()


if __name__ == "__main__":  # pragma: no cover
    main()
