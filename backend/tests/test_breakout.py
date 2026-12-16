from datetime import date, datetime, timedelta, timezone
from anchorline.engines.enrichment.breakout import assess, window
from anchorline.providers.base import Bar

DATES = [date(2026, 12, n) for n in (7, 8, 9, 10, 11, 14, 15)]
BARS = [Bar(day=d, open=90, high=100, low=89, close=99, volume=5000) for d in DATES]
NOW = datetime(2026, 12, 16, 15, 5, tzinfo=timezone.utc)
LEVELS = window(BARS, DATES, "sip")


def test_exact_exchange_days():
    assert LEVELS["change_pct"] == 10 and len(LEVELS["closes"]) == 7
    assert not window(BARS[1:], DATES, "sip")["available"]
    assert not window(BARS+BARS[:1], DATES, "sip")["available"]
    assert window(BARS+[Bar(day=NOW.date(), open=100, high=500, low=90, close=110, volume=20)], DATES, "sip") == LEVELS
    assert assess(LEVELS, {}, NOW, False)["status"] == "PRIOR_CLOSE"


def test_live_confirmation():
    bars = [dict(time=(NOW-timedelta(minutes=7-i)).isoformat(), close=101, volume=100 if i<5 else 150) for i in range(7)]
    def check():
        return assess(LEVELS, dict(recent_minutes=bars), NOW, True)["status"]
    assert check() == "CONFIRMED"
    bars[-1]["volume"] = 149
    assert check() == "ABOVE"
    bars[-1]["volume"] = 150
    bars[-2]["close"] = 100
    assert check() == "ABOVE"
    bars[-2]["close"] = 101
    bars[1]["time"] = bars[0]["time"]
    assert check() == "ABOVE"
    bars[-1]["close"] = 99
    assert check() == "NEAR"
    bars[-1]["close"] = 98
    assert check() == "BELOW"
    bars[-1]["time"] = NOW.isoformat()
    assert check() == "WAITING"
    bars[-1]["time"] = (NOW-timedelta(minutes=4)).isoformat()
    assert check() == "WAITING"


def test_batch_scan_matches_completed_minutes():
    from types import SimpleNamespace
    from anchorline.providers.broker.alpaca import AlpacaMarketData

    def fetch(*args, params, **kwargs):
        if params["timeframe"] == "1Day":
            assert params["end"] == "2026-12-15T16:00:00-05:00"
            daily = [dict(t=d.isoformat()+"T05:00:00Z", o=90, h=100, l=89, c=99, v=5000) for d in DATES]
            return SimpleNamespace(json=lambda: {"bars": {"TEST": daily}})
        data = [dict(t=(NOW-timedelta(minutes=7-i)).isoformat(), c=101 if i<7 else 1,
                     vw=100, v=100 if i<5 else 150) for i in range(8)]
        return SimpleNamespace(json=lambda: {"bars": {"TEST": data}})

    md = SimpleNamespace(base="", feed="iex", _auth=SimpleNamespace(headers={}), _request=fetch)
    result = AlpacaMarketData.scan_breakouts(md, ["TEST","MISSING"], DATES, NOW-timedelta(minutes=30),
                                             NOW+timedelta(hours=1), NOW)
    assert result[0]["status"] == "CONFIRMED" and result[0]["price"] == 101
    assert result[1]["status"] == "INCOMPLETE"
