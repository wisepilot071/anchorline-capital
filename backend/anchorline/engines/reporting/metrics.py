"""Deterministic portfolio metrics shared by reports and dashboards (spec 25, 31-33).

All numbers come from the database (broker-reconciled snapshots, fills, completed trades);
nothing is produced by an AI model. Family figures are an equal 1/14 allocation simulation.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from anchorline.core.config import PERMANENT
from anchorline.core.util import NY, ensure_utc, money
from anchorline.database.models import (
    CompletedTrade, Family, FamilyAllocation, PortfolioSnapshot, Position,
)

LIVE = ("OPEN", "PARTIALLY_CLOSED", "EXIT_REQUIRED", "EXIT_PENDING")
FAMILY_COUNT = 14


def latest_snapshot(s: Session) -> PortfolioSnapshot | None:
    return s.execute(select(PortfolioSnapshot).order_by(PortfolioSnapshot.taken_at.desc()).limit(1)).scalar_one_or_none()


def equity_curve(s: Session, limit: int = 2000) -> list[dict]:
    rows = s.execute(select(PortfolioSnapshot).order_by(PortfolioSnapshot.taken_at.desc()).limit(limit)).scalars().all()[::-1]
    return [{"t": ensure_utc(r.taken_at).isoformat(), "equity": str(r.equity), "cash": str(r.cash)} for r in rows]


def drawdown(s: Session) -> dict:
    peak = PERMANENT.initial_portfolio_usd
    max_dd = Decimal("0")
    series = []
    for r in s.execute(select(PortfolioSnapshot).order_by(PortfolioSnapshot.taken_at.asc())).scalars():
        peak = max(peak, r.equity)
        dd = (r.equity / peak - 1) if peak else Decimal("0")
        max_dd = min(max_dd, dd)
        series.append({"t": ensure_utc(r.taken_at).isoformat(), "drawdown": str(dd.quantize(Decimal("0.000001")))})
    return {"max_drawdown": str(max_dd.quantize(Decimal("0.000001"))), "series": series}


def trade_stats(s: Session) -> dict:
    trades = s.execute(select(CompletedTrade).order_by(CompletedTrade.exit_at)).scalars().all()
    wins = [t for t in trades if t.realized_pnl > 0]
    losses = [t for t in trades if t.realized_pnl < 0]
    realized = sum((t.realized_pnl for t in trades), Decimal("0"))
    cum, series = Decimal("0"), []
    for t in trades:
        cum += t.realized_pnl
        series.append({"t": ensure_utc(t.exit_at).isoformat(), "ticker": t.ticker, "pnl": str(t.realized_pnl),
                       "cumulative": str(cum)})
    return {
        "completed_trades": len(trades),
        "target": PERMANENT.completed_trade_target,
        "progress_note": "Trades are never manufactured to reach the target; the count reflects genuine news-driven trades only.",
        "wins": len(wins), "losses": len(losses),
        "win_rate": str((Decimal(len(wins)) / len(trades)).quantize(Decimal("0.0001"))) if trades else None,
        "realized_pnl": str(money(realized)),
        "average_return": str((sum((t.realized_return for t in trades), Decimal("0")) / len(trades)).quantize(Decimal("0.000001"))) if trades else None,
        "realized_series": series,
    }


def holdings(s: Session) -> list[dict]:
    out = []
    for p in s.execute(select(Position).where(Position.status.in_(LIVE)).order_by(Position.entry_timestamp)).scalars():
        out.append({
            "position_id": p.position_id, "ticker": p.ticker, "status": p.status, "quantity": str(p.quantity_open),
            "average_entry_price": str(p.average_entry_price) if p.average_entry_price is not None else None,
            "latest_price": str(p.latest_price) if p.latest_price is not None else None,
            "latest_price_at": ensure_utc(p.latest_price_at).isoformat() if p.latest_price_at else None,
            "market_value": str(p.latest_market_value) if p.latest_market_value is not None else None,
            "unrealized_pnl": str(p.unrealized_pnl) if p.unrealized_pnl is not None else None,
            "entry_session": p.entry_session.isoformat() if p.entry_session else None,
            "mandatory_exit_session": p.mandatory_exit_session.isoformat() if p.mandatory_exit_session else None,
            "exit_deadline_at": ensure_utc(p.exit_deadline_at).isoformat() if p.exit_deadline_at else None,
            "thesis_status": p.thesis_status, "reconciliation_status": p.reconciliation_status,
            "opportunity_id": p.opportunity_id, "entry_event_id": p.entry_event_id,
        })
    return out


def exposure(s: Session, equity: Decimal | None) -> list[dict]:
    out = []
    for h in holdings(s):
        mv = Decimal(h["market_value"]) if h["market_value"] else None
        frac = (mv / equity) if (mv is not None and equity) else None
        out.append({"ticker": h["ticker"], "market_value": h["market_value"],
                     "exposure_pct": str((frac * 100).quantize(Decimal("0.01"))) if frac is not None else None,
                     "limit_pct": str(PERMANENT.max_stock_exposure_fraction * 100),
                     "breach": bool(frac is not None and frac > PERMANENT.max_stock_exposure_fraction)})
    return out


def portfolio_summary(s: Session, ctx=None) -> dict:
    snap = latest_snapshot(s)
    stats = trade_stats(s)
    equity = snap.equity if snap else None
    cash = snap.cash if snap else None
    initial = PERMANENT.initial_portfolio_usd
    return {
        "as_of": ensure_utc(snap.taken_at).isoformat() if snap else None,
        "source": snap.source if snap else "NO_SNAPSHOT_YET",
        "environment": snap.environment if snap else (ctx.mode if ctx else None),
        "initial_capital": str(initial),
        "equity": str(equity) if equity is not None else None,
        "cash": str(cash) if cash is not None else None,
        "positions_value": str(snap.positions_value) if snap else None,
        "total_return": str(((equity / initial) - 1).quantize(Decimal("0.000001"))) if equity is not None else None,
        "total_pnl": str(money(equity - initial)) if equity is not None else None,
        "realized_pnl": stats["realized_pnl"],
        "reconciled": snap.reconciled if snap else False,
        "open_positions": len(holdings(s)),
        "trade_stats": {k: v for k, v in stats.items() if k != "realized_series"},
        "drawdown": drawdown(s)["max_drawdown"],
    }


# ------------------------------------------------------------------ families
def ensure_families(s: Session) -> list[Family]:
    fams = s.execute(select(Family).order_by(Family.code)).scalars().all()
    if len(fams) >= FAMILY_COUNT:
        return fams
    existing = {f.code for f in fams}
    for i in range(1, FAMILY_COUNT + 1):
        code = f"F{i:02d}"
        if code not in existing:
            s.add(Family(code=code, display_name=f"Family {i:02d}"))
    s.flush()
    fams = s.execute(select(Family).order_by(Family.code)).scalars().all()
    if not s.execute(select(func.count()).select_from(FamilyAllocation)).scalar():
        frac = (Decimal(1) / FAMILY_COUNT).quantize(Decimal("0.000001"))
        for f in fams:
            s.add(FamilyAllocation(family_id=f.family_id, fraction=frac, version=1,
                                   basis="EQUAL_ALLOCATION_SIMULATION_1_OF_14"))
    s.flush()
    return fams


def family_allocations(s: Session) -> dict:
    """Equal 1/14 simulation. The last family absorbs rounding so the parts sum exactly to the total."""
    fams = ensure_families(s)
    snap = latest_snapshot(s)
    total_equity = snap.equity if snap else PERMANENT.initial_portfolio_usd
    initial = PERMANENT.initial_portfolio_usd
    realized = Decimal(trade_stats(s)["realized_pnl"])
    hold = holdings(s)
    rows = []
    eq_acc = ini_acc = rp_acc = Decimal("0")
    for i, f in enumerate(fams[:FAMILY_COUNT]):
        last = i == FAMILY_COUNT - 1
        eq = (total_equity - eq_acc) if last else money(total_equity / FAMILY_COUNT)
        ini = (initial - ini_acc) if last else money(initial / FAMILY_COUNT)
        rp = (realized - rp_acc) if last else money(realized / FAMILY_COUNT)
        eq_acc += eq
        ini_acc += ini
        rp_acc += rp
        rows.append({"family_id": f.family_id, "code": f.code, "display_name": f.display_name,
                     "allocation_fraction": "1/14", "initial_allocation": str(ini), "current_value": str(eq),
                     "pnl": str(money(eq - ini)), "realized_pnl_share": str(rp),
                     "return": str(((eq / ini) - 1).quantize(Decimal("0.000001"))) if ini else None,
                     "holdings_share": [{"ticker": h["ticker"],
                                         "market_value_share": str(money(Decimal(h["market_value"]) / FAMILY_COUNT)) if h["market_value"] else None}
                                        for h in hold]})
    valid = (sum((Decimal(r["current_value"]) for r in rows), Decimal("0")) == total_equity
             and sum((Decimal(r["initial_allocation"]) for r in rows), Decimal("0")) == initial)
    return {"basis": "Equal 1/14 allocation simulation of one shared paper portfolio; not individual accounts.",
            "total_equity": str(total_equity), "sum_validated": valid, "families": rows}


def session_window(day: date) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=NY)
    return start, start + timedelta(days=1)
