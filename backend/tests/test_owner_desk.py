from decimal import Decimal
from types import SimpleNamespace
import time
import pytest
from sqlalchemy import select
from anchorline.database.models import OrderIntent
from anchorline.domain.policy import get_active_policy
from anchorline.engines.reliability.ops import get_meta
from anchorline.engines.risk.allocation import set_allocation, allocations
from anchorline.engines.risk.engine import RiskEngine, RiskResult
from anchorline.scheduler.calendar import current_or_next_session
from anchorline.tools.desk import challenge, handle, sha


def paper(sim):
    sim.at(2026,12,14,16)
    sim.run("calendar")
    return SimpleNamespace(mode="PAPER", settings=sim.ctx.settings, now=sim.ctx.now,
        broker=SimpleNamespace(base="https://paper-api.alpaca.markets",
                     get_asset=lambda t:SimpleNamespace(status="active",tradable=True,asset_class="us_equity"),
                     get_account=lambda:SimpleNamespace(cash=Decimal("100000"),is_paper=True,trading_blocked=False)))


def test_sizing_without_orders(sim):
    ctx=paper(sim)
    req=dict(ticker="SIMNV",usd=3500,day="2026-12-14")
    set_allocation(sim.s,ctx,req)
    def size(ticker):
        risk=RiskEngine(ctx)
        risk._opp_snapshot={"liquidity_context":{"avg_daily_volume_20d":10000000}}
        r=RiskResult(False)
        risk._size(sim.s,r,ticker,dict(cash=100000,equity=100000,positions={}),get_active_policy(sim.s),Decimal("55"))
        return r
    assert 3400<size("SIMNV").notional<=3500 and size("SIMABC").notional>3500
    set_allocation(sim.s,ctx,{**req,"usd":1000})
    assert "ENTRY_OUTSIDE_USD_RANGE" in size("SIMNV").codes
    set_allocation(sim.s,ctx,{**req,"usd":0})
    assert size("SIMNV").notional>3500
    set_allocation(sim.s,ctx,req)
    sim.at(2026,12,15,16)
    assert allocations(sim.s,current_or_next_session(sim.s,ctx.now()))=={}
    assert not sim.s.scalar(select(OrderIntent))


def test_budget_rejects_invalid_requests(sim):
    ctx=paper(sim)
    req=dict(ticker="SIMNV",usd=3000,day="2026-12-14")
    for bad in [dict(ticker="../bad"),dict(usd=-1),dict(usd=True),dict(usd=10001),dict(usd=999),dict(day="2026-12-15")]:
        with pytest.raises(ValueError):
            set_allocation(sim.s,ctx,{**req,**bad})
    sim.at(2026,12,14,20,45)
    with pytest.raises(ValueError):
        set_allocation(sim.s,ctx,req)
    ctx.broker.base="https://api.alpaca.markets"
    with pytest.raises(ValueError):
        set_allocation(sim.s,ctx,req)


def test_owner_only_login_and_feedback(sim):
    ctx=paper(sim)
    ctx.settings=SimpleNamespace(EMAIL_ADDRESS="owner@example.invalid")
    out=[]
    ctx.email=SimpleNamespace(_api=lambda *a:{"emailAddress":ctx.settings.EMAIL_ADDRESS},
        send=lambda *a,**kw:out.append(a))
    request=dict(nonce="a"*64,time=int(time.time()),owner=sha("other@example.invalid"))
    assert not challenge(sim.s,ctx,request)
    request["owner"]=sha(ctx.settings.EMAIL_ADDRESS)
    proof=challenge(sim.s,ctx,request)
    assert proof and proof==challenge(sim.s,ctx,request)
    assert not challenge(sim.s,ctx,{**request,"nonce":"b"*64})
    assert len(out)==1 and out[0][0]==ctx.settings.EMAIL_ADDRESS
    prefs=dict(tone="brief",order="trades",rank="impact",zone="IST",note="Use IST")
    ack=handle(sim.s,ctx,dict(id="format-test",op="format",time=int(time.time()),prefs=prefs))
    assert ack["ok"] and get_meta(sim.s,"closing_preferences")==prefs
    assert not sim.s.scalar(select(OrderIntent))
