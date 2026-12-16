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
    assert sent[0][2].endswith("Thank you,\nAnchorline Capital") and "/head/email" not in sent[0][2]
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


def test_saved_summary_first_and_no_footer(sim):
    from anchorline.engines.reporting.paper_format import summary_text, without_links
    from datetime import datetime, timezone
    prefs = dict(order="summary", zone="ET", tone="warm", rank="time", note="private user comment")
    open_position(sim)
    now = datetime(2026, 12, 14, 21, 5, tzinfo=timezone.utc)
    _, body = compose(sim.s, now.date(), now, sim.ctx.broker.get_account(),
                      sim.ctx.broker.list_positions(), 0, prefs)
    assert body.startswith("Good evening,\n\nToday")
    assert body.index("available cash") < body.index("Monday") < body.index("Bought")
    assert body.endswith("Thank you,\nAnchorline Capital")
    assert all(x not in body for x in ("private user comment", "News sources", "http", "[1]"))
    assert without_links("Reason https://example.org/news") == "Reason"
    msg = summary_text(prefs, Decimal(50), Decimal(-65), Decimal(100), Decimal(80), fees=Decimal(1))
    assert "net loss of $16.00" in msg and "$50.00 in gains" in msg and "$65.00 in losses" in msg
