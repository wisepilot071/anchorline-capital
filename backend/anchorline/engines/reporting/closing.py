"""Closing letters for the December paper assignment. No trading functions."""
from collections import defaultdict
from datetime import date, datetime, timedelta, time
from decimal import Decimal
from .paper_format import SIGN_OFF, greeting, report_zone, summary_text, usd, without_links
from sqlalchemy import select
from anchorline.core.config import PERMANENT
from anchorline.core.util import NY, ensure_utc
from anchorline.database.models import (BrokerFill, DecisionProposal, EmailReport,
                                       FinancialEvent, LotClosure, Opportunity, OrderIntent, Position)
from anchorline.engines.reliability.ops import get_meta
from anchorline.scheduler.calendar import session_on
from anchorline.scheduler.locks import held_lock

START = date(2026,12,15)
END = date(2026,12,20)
NAMES = dict(JPM="JPMorgan Chase", KD="Kyndryl", CRWD="CrowdStrike", VOD="Vodafone",
             TEVA="Teva Pharmaceutical", IOVA="Iovance Biotherapeutics")
EXITS = {"MANDATORY_HOLDING_DEADLINE":"scheduled exit before the bell",
         "STOP_LOSS_10_PERCENT":"10% stop triggered","TAKE_PROFIT_10_PERCENT":"10% profit target reached",
         "VERIFIED_THESIS_INVALIDATION":"new evidence invalidated the thesis",
         "SAFETY_REMEDIATION_EXPOSURE":"exposure limit", "PILOT_FINAL_CLOSE":"pilot close"}


def short(text):
    text = without_links(text)
    return text if len(text) <= 155 else text[:152].rsplit(" ",1)[0]+"…"


def evidence(s, pos, ticker, day):
    ev = s.get(FinancialEvent, pos.entry_event_id) if pos.entry_event_id else None
    # The original manual JPM order had no news link. Identify context separately.
    if not ev and ticker == "JPM" and day == START:
        ev = s.scalar(select(FinancialEvent).where(FinancialEvent.ticker=="JPM",
            FinancialEvent.title.contains("90.3 Million"), FinancialEvent.verification_state=="VERIFIED"))
    opp = s.get(Opportunity, pos.opportunity_id) if pos.opportunity_id else None
    snap = opp.enriched_snapshot if opp else {}
    name = (snap.get("ticker_validation") or {}).get("broker_name") or NAMES.get(ticker,ticker)
    dec = s.get(DecisionProposal,pos.opening_decision_id) if pos.opening_decision_id else None
    if dec:
        why = "AI entry. " + short(dec.payload.get("decision_rationale") or dec.payload.get("event_summary"))
    elif pos.entry_event_id:
        why = "Manual entry. " + short(ev.title if ev else "News record unavailable.")
    else:
        why = "Manual request. " + ("News context only: " + short(ev.title) if ev else "No news rationale was recorded.")
    return name, why


def compose(s, day, now, account, positions, pending, prefs, broker_ids=None):
    tz = report_zone(prefs)
    zone = "IST" if tz != NY else "ET"
    start = datetime.combine(day,time.min,NY)
    fills = s.scalars(select(BrokerFill).where(BrokerFill.executed_at>=start,
        BrokerFill.executed_at<start+timedelta(days=1)).order_by(BrokerFill.executed_at)).all()
    if broker_ids is not None and {f.fill_id for f in fills} != broker_ids:
        raise ValueError("Waiting for broker and ledger fills to match")
    groups = defaultdict(lambda: defaultdict(list))
    gains = losses = fees = Decimal(0)
    for fill in fills:
        groups[fill.ticker][fill.order_intent_id].append(fill)
    rows = []
    impact = {}
    for ticker, orders in groups.items():
        trades, reasons = [], []
        pnl = Decimal(0)
        for oid, parts in orders.items():
            order = s.get(OrderIntent,oid)
            pos = s.get(Position,order.position_id)
            name, reason = evidence(s,pos,ticker,day)
            if reason not in reasons:
                reasons.append(reason)
            qty = sum(p.qty for p in parts)
            price = sum(p.qty*p.price for p in parts)/qty
            fee = sum(p.fees for p in parts)
            fees += fee
            at = ensure_utc(parts[0].executed_at).astimezone(tz)
            verb = "Bought" if order.side.lower()=="buy" else "Sold"
            trades.append(f"{at:%H:%M} {verb} {qty:,.4f}".rstrip("0").rstrip(".")+f" at {usd(price)}")
            if verb=="Sold":
                matches = s.scalars(select(LotClosure).where(LotClosure.closing_fill_id.in_([p.fill_id for p in parts]))).all()
                if sum(m.quantity for m in matches)!=qty:
                    raise ValueError("Waiting for all sold shares to match opening lots")
                pnl += sum(m.realized_pnl for m in matches)
                gains += sum(max(m.realized_pnl,0) for m in matches)
                losses += sum(min(m.realized_pnl,0) for m in matches)
                trades[-1] += " ("+EXITS.get(order.exit_reason,(order.exit_reason or "exit").lower().replace("_"," "))+")"
        label = f"{name} ({ticker})" if name!=ticker else ticker
        impact[len(rows)] = abs(pnl)
        rows.append(f"{label} · {usd(pnl)} realized\n"+"  /  ".join(trades)+"\n"+" ".join(dict.fromkeys(reasons)))
    net = gains+losses-fees
    summary = summary_text(prefs, gains, losses, account.equity, account.cash, fees=fees, closing=True)
    status = "All positions closed. No orders are pending."
    if positions or pending:
        status = "Open positions: "+(", ".join(f"{p.ticker} ({p.qty:g})" for p in positions) or "none")+f". Pending orders: {pending}."
    if not rows:
        rows.append("There were no paper fills today.")
        if not positions and not pending:
            status = "No positions or orders are open."
    intro = greeting(now, prefs)
    header = f"{day:%A, %d %B %Y} · US session\nChecked {now.astimezone(tz):%d %b, %H:%M} {zone}. Trade times are {zone}."
    if prefs.get("rank") == "impact" and impact:
        rows = [rows[i] for i in sorted(impact, key=impact.get, reverse=True)]
    details = "\n\n".join(rows)
    overview = summary + "\n" + status
    sections = [header, details, overview] if prefs.get("order") == "trades" else [overview, header, details]
    sections.append(SIGN_OFF)
    return f"{day:%d %b} paper close | {usd(net)} realized", "\n\n".join([intro]+sections)


def check_close(s, ctx):
    from anchorline.engines.email.engine import EmailCommandEngine
    now = ctx.now()
    day = now.astimezone(NY).date()
    if ctx.mode!="PAPER" or not START<=day<=END:
        return "INACTIVE"
    session = session_on(s,day)
    if not session or now < session.close_utc + timedelta(minutes=5):
        return "NOT_DUE"
    key = f"closing:PAPER:{day}"
    recipient = PERMANENT.report_recipient
    if ctx.settings.DAILY_REPORT_RECIPIENT!=recipient:
        raise ValueError("Recipient mismatch")
    if s.scalar(select(EmailReport.delivery_status).where(EmailReport.report_key==key))=="SENT":
        return "SENT"
    with held_lock("closing_report",ttl_seconds=300,wait_seconds=0):
        rep = s.scalar(select(EmailReport).where(EmailReport.report_key==key).with_for_update())
        if rep and rep.delivery_status=="SENT":
            return "SENT"
        if rep and (rep.report_type!="CLOSING" or rep.recipient!=recipient or rep.send_attempts>=8):
            return "BLOCKED"
        if ctx.email._api("GET","/profile")["emailAddress"].lower()!=ctx.settings.EMAIL_ADDRESS.lower():
            raise ValueError("Gmail sender mismatch")
        if not rep:
            if ctx.broker.clock().is_open:
                return "MARKET_OPEN"
            account = ctx.broker.get_account()
            if not account.is_paper:
                raise ValueError("Paper accounts only")
            ids = set()
            params = dict(after=datetime.combine(day,time.min,NY).isoformat(),direction="asc",page_size=100)
            while True:
                chunk = ctx.broker._get("/v2/account/activities/FILL",**params)
                ids.update(row["id"] for row in chunk)
                if len(chunk)<100:
                    break
                if params.get("page_token")==chunk[-1]["id"]:
                    raise ValueError("Repeated broker page")
                params["page_token"]=chunk[-1]["id"]
            prefs = get_meta(s,"closing_preferences",{})
            subject, body = compose(s,day,now,account,ctx.broker.list_positions(),len(ctx.broker.list_open_orders()),prefs,ids)
            rep = EmailReport(report_key=key,report_date=day,report_type="CLOSING",recipient=recipient,
                              subject=subject,body=body,environment="PAPER",data={"fills":len(ids)})
            s.add(rep)
            s.flush()
        EmailCommandEngine(ctx).deliver(s,rep)
        s.commit()
        return rep.delivery_status
