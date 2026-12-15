from types import SimpleNamespace
from datetime import date
from decimal import Decimal
from anchorline.engines.reporting.closing import check_close, compose
from tests.conftest import open_position


def test_window_and_delivery(sim):
    sim.at(2026,12,15,21,4)
    sim.run("calendar")
    sent=[]
    address=sim.ctx.settings.EMAIL_ADDRESS
    email=SimpleNamespace(_api=lambda *a:dict(emailAddress=address),awaiting_credentials=False,
        send=lambda *a,**kw:sent.append(a) or "test")
    broker=SimpleNamespace(clock=lambda:SimpleNamespace(is_open=False),_get=lambda *a,**kw:[],
        get_account=lambda:SimpleNamespace(is_paper=True,cash=Decimal(100),equity=Decimal(100)),
        list_positions=lambda:[],list_open_orders=lambda:[])
    ctx=SimpleNamespace(mode="PAPER",now=sim.ctx.now,settings=sim.ctx.settings,email=email,broker=broker)
    assert check_close(sim.s,ctx)=="NOT_DUE"
    sim.at(2026,12,15,21,5)
    assert check_close(sim.s,ctx)==check_close(sim.s,ctx)=="SENT"
    assert len(sent)==1 and "no paper fills" in sent[0][2]
    from anchorline.tools.publish_dashboard import report_card
    card=report_card(dict(body=sent[0][2],delivery_status="SENT",report_type="CLOSING"),[])
    assert card["sealed"] and "#review=" not in str(card)
    sim.at(2026,12,20,22)
    assert check_close(sim.s,ctx)=="NOT_DUE"
    sim.at(2026,12,21,22)
    assert check_close(sim.s,ctx)=="INACTIVE"


def test_trades(sim):
    open_position(sim)
    now=sim.ctx.now()
    _,body=compose(sim.s,now.date(),now,sim.ctx.broker.get_account(),sim.ctx.broker.list_positions(),0,
        dict(zone="IST",order="trades",tone="brief"))
    assert body.index("Bought")<body.index("Available cash") and "IST" in body
