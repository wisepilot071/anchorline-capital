from datetime import date, datetime, timezone
from types import SimpleNamespace

from anchorline.core.config import Settings
from anchorline.engines.exits.exit_engine import ExitEngine
from anchorline.engines.reliability.ops import safe_mode
from anchorline.providers.broker.alpaca import AlpacaMarketData
from anchorline.database.models import MarketCalendarDay
from tests.conftest import open_position


def test_recurring_is_opt_in_and_paper_only():
    cfg = Settings(_env_file=None, RUN_MODE="PAPER", RECURRING_PAPER_SESSIONS=False)
    assert cfg.trading_end == cfg.PILOT_END_DATE
    cfg.RECURRING_PAPER_SESSIONS = True
    assert cfg.trading_end > date(2027, 1, 1)
    cfg.RUN_MODE = "SIMULATION"
    assert cfg.trading_end == cfg.PILOT_END_DATE


def test_early_close_flat_check_and_recovery(sim):
    open_position(sim)
    day = sim.s.get(MarketCalendarDay, date(2026, 12, 14))
    day.close_utc = datetime(2026, 12, 14, 18, tzinfo=timezone.utc)
    sim.s.commit()
    engine = ExitEngine(sim.ctx)
    sim.at(2026, 12, 14, 17, 54)
    engine.check_flat(sim.s)
    assert not safe_mode(sim.s)["active"]
    sim.at(2026, 12, 14, 17, 55)
    engine.check_flat(sim.s)
    assert "intraday_close_unconfirmed" in safe_mode(sim.s)["reasons"]
    sim.ctx.broker.positions.clear()
    engine.check_flat(sim.s)
    assert "intraday_close_unconfirmed" not in safe_mode(sim.s)["reasons"]


def test_vwap_excludes_unfinished_bar():
    rows = [dict(t=f"2026-12-14T14:{i}:00Z", v=v, vw=p, c=p)
            for i,v,p in [(30,100,10),(31,300,12),(32,1000,30)]]
    feed = SimpleNamespace(base="", feed="iex", _auth=SimpleNamespace(headers={}),
                           _request=lambda *a, **k: SimpleNamespace(json=lambda: {"bars":rows}))
    now = datetime(2026,12,14,14,32,23,tzinfo=timezone.utc)
    tape = AlpacaMarketData.session_tape(feed,"TEST",now.replace(minute=30,second=0),now)
    assert tape["session_vwap"] == "11.5" and tape["session_volume"] == 400
    assert [b["close"] for b in tape["recent_minutes"]] == [10, 12]
