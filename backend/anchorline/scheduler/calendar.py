"""Exchange calendar (scheduler layer 1) and trading-session holding-period arithmetic (spec 20 L5).

Counting convention (documented in RUNBOOK.md): the entry trading session is day 1 and the
position must be fully closed by the end of session N (N = active max_holding_sessions <= 3),
with exit preparation starting EXIT_BUFFER_MINUTES before that session's close. The deadline is
derived from the actual first opening fill, never from calendar days.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.core.util import NY, ensure_utc
from anchorline.database.models import MarketCalendarDay


@dataclass
class Session_:
    day: date
    open_utc: datetime
    close_utc: datetime


def refresh_calendar(s: Session, ctx, around: date | None = None) -> str:
    around = around or ctx.now().astimezone(NY).date()
    start, end = around - timedelta(days=14), around + timedelta(days=30)
    source = "BROKER_CALENDAR" if ctx.mode == "PAPER" else "SIMULATED_BROKER_CALENDAR"
    try:
        days = ctx.broker.calendar(start, end)
    except Exception:  # noqa: BLE001 - fallback, recorded via source label
        from anchorline.providers.simulation import nyse_sessions

        days, source = nyse_sessions(start, end), "FALLBACK_STATIC_NYSE_2026"
    existing = {d.session_date: d for d in s.execute(
        select(MarketCalendarDay).where(MarketCalendarDay.session_date.between(start, end))).scalars()}
    for d in days:
        row = existing.get(d.day)
        early = d.close_utc.astimezone(NY).hour < 16
        if row is None:
            s.add(MarketCalendarDay(session_date=d.day, open_utc=d.open_utc, close_utc=d.close_utc,
                                    early_close=early, source=source))
        elif row.source.startswith("FALLBACK") or source == "BROKER_CALENDAR":
            row.open_utc, row.close_utc, row.early_close, row.source = d.open_utc, d.close_utc, early, source
    s.flush()
    return source


def sessions(s: Session, start: date, end: date) -> list[Session_]:
    rows = s.execute(select(MarketCalendarDay).where(MarketCalendarDay.session_date.between(start, end))
                     .order_by(MarketCalendarDay.session_date)).scalars()
    return [Session_(r.session_date, ensure_utc(r.open_utc), ensure_utc(r.close_utc)) for r in rows]


def session_on(s: Session, d: date) -> Session_ | None:
    r = s.get(MarketCalendarDay, d)
    return Session_(r.session_date, ensure_utc(r.open_utc), ensure_utc(r.close_utc)) if r else None


def current_or_next_session(s: Session, now: datetime) -> Session_ | None:
    for ss in sessions(s, now.astimezone(NY).date(), now.astimezone(NY).date() + timedelta(days=10)):
        if ss.close_utc > now:
            return ss
    return None


def market_state(s: Session, now: datetime) -> str:
    today = session_on(s, now.astimezone(NY).date())
    if today is None:
        return "CLOSED_NON_TRADING_DAY"
    if now < today.open_utc:
        return "PRE_MARKET"
    if now < today.close_utc:
        return "OPEN"
    return "CLOSED_AFTER_SESSION"


def session_index_of(s: Session, ts: datetime) -> Session_ | None:
    """Trading session to which a fill at ``ts`` belongs (fills outside hours roll to the next session)."""
    return current_or_next_session(s, ts)


def nth_session(s: Session, entry: date, n: int) -> Session_ | None:
    ss = sessions(s, entry, entry + timedelta(days=n * 4 + 10))
    return ss[n - 1] if len(ss) >= n else None


def holding_deadline(s: Session, first_fill_at: datetime, max_sessions: int, buffer_minutes: int) -> tuple[date, datetime, datetime] | None:
    """Return (mandatory_exit_session, exit_preparation_at, hard_close_utc)."""
    entry = session_index_of(s, first_fill_at)
    if entry is None:
        return None
    last = nth_session(s, entry.day, max_sessions)
    if last is None:
        return None
    return last.day, last.close_utc - timedelta(minutes=buffer_minutes), last.close_utc


def sessions_held(s: Session, entry_day: date, now: datetime) -> int:
    return len([x for x in sessions(s, entry_day, now.astimezone(NY).date()) if x.open_utc <= now])


def next_open(s: Session, now: datetime) -> datetime | None:
    for ss in sessions(s, now.astimezone(NY).date(), now.astimezone(NY).date() + timedelta(days=10)):
        if ss.open_utc > now:
            return ss.open_utc
    return None
