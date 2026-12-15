"""Standalone daily reports and completed-trade learning. Never starts trading or inbox workers."""
import argparse
import time
from datetime import timedelta

from sqlalchemy import select

from anchorline.bootstrap import init_database
from anchorline.core.config import PERMANENT, get_settings
from anchorline.core.context import build_paper_context
from anchorline.core.util import NY
from anchorline.database.base import SessionLocal
from anchorline.database.models import EmailReport
from anchorline.engines.email.engine import EmailCommandEngine
from anchorline.engines.exits.exit_engine import ExitEngine
from anchorline.engines.learning.learning import LearningEngine
from anchorline.engines.reliability.ops import raise_incident
from anchorline.engines.reporting.report import ReportingEngine
from anchorline.scheduler.locks import held_lock


def check_report(s, ctx, sessions):
    now = ctx.now()
    day = now.astimezone(NY).date()
    if not ctx.settings.PILOT_START_DATE <= day <= ctx.settings.PILOT_END_DATE:
        return "CLOSED"
    session = next((v for v in sessions if v.day == day), None)
    if not session:
        return "CLOSED"
    due = session.open_utc - timedelta(minutes=30)
    if now < due:
        return "WAITING " + due.isoformat()
    key = f"daily:{ctx.mode}:{day}"
    rep = s.scalar(select(EmailReport).where(EmailReport.report_key == key).with_for_update())
    if rep and rep.delivery_status == "SENT":
        return "SENT"
    if now >= session.open_utc - timedelta(minutes=10):
        raise_incident(s, severity="HIGH", component="reports_only", dedupe_key=f"daily_report_late:{day}",
                       description="Pre-open delivery not confirmed")
        s.commit()
    if now >= session.close_utc:
        return "EXPIRED"
    if ctx.settings.DAILY_REPORT_RECIPIENT != PERMANENT.report_recipient:
        raise ValueError("Unexpected daily recipient")
    if rep:
        if rep.recipient != PERMANENT.report_recipient or rep.report_type != "DAILY":
            raise ValueError("Unexpected report")
        if rep.delivery_status in {"PENDING", "RETRY_PENDING", "AWAITING_CREDENTIALS"} and rep.send_attempts < 8:
            EmailCommandEngine(ctx).deliver(s, rep)
            s.commit()
    else:
        if ExitEngine(ctx).snapshot_portfolio(s) is None:
            return "WAITING_FOR_BROKER"
        rep = ReportingEngine(ctx).generate(s, report_date=day)
    return rep.delivery_status


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = get_settings()
    if settings.RUN_MODE != "PAPER" or settings.DAILY_REPORT_RECIPIENT != PERMANENT.report_recipient:
        raise ValueError("Expected approved paper reporting settings")
    init_database(settings, create_tables=False)
    ctx = build_paper_context(settings)
    refresh = learn = 0
    sessions = []
    previous = None
    while True:
        try:
            with held_lock("reports_only", ttl_seconds=600, wait_seconds=0), SessionLocal() as s:
                if time.monotonic() >= refresh:
                    day = ctx.now().astimezone(NY).date()
                    sessions = ctx.broker.calendar(day, day + timedelta(days=10))
                    refresh = time.monotonic() + 3600
                result = check_report(s, ctx, sessions)
                if time.monotonic() >= learn:
                    changes = LearningEngine(ctx).run(s)
                    print("Learning checks:", len(changes), flush=True)
                    learn = time.monotonic() + 900
                if result != previous:
                    print(result, flush=True)
                    previous = result
        except Exception as exc:
            print("Report check failed:", type(exc).__name__, flush=True)
            if args.once:
                raise SystemExit(1) from None
        if args.once:
            return
        time.sleep(120 if previous == "RETRY_PENDING" else 30)


if __name__ == "__main__":
    main()
