"""Test harness: every test gets an isolated SQLite database, a fresh simulated world and
simulated clock (Mon 14 Dec 2026 10:00 ET). No network access, no real credentials."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TEST_ENV = {
    "RUN_MODE": "SIMULATION", "APP_ENV": "test", "APP_SECRET_KEY": "test-secret-key-not-for-production",
    "INVESTMENT_HEAD_PASSWORD": "head-pass-123", "EXECUTIVE_PASSWORD": "exec-pass-123",
    "FAMILY_VIEWER_PASSWORD": "family-pass-123", "ALPACA_PAPER_API_KEY": "", "ALPACA_PAPER_API_SECRET": "",
    "PRIMARY_LLM_API_KEY": "", "SECONDARY_LLM_API_KEY": "", "FIRECRAWL_API_KEY": "", "EMAIL_CLIENT_ID": "",
}


@dataclass
class Sim:
    world: object
    ctx: object
    s: object

    def run(self, *stages):
        from anchorline.engines.pipeline import run_cycle
        out = run_cycle(self.ctx, self.s, list(stages) if stages else None)
        failures = {k: v["error"] for k, v in out.items() if not v["ok"]}
        assert not failures, failures
        return {k.split(":", 1)[1]: v["result"] for k, v in out.items()}

    def at(self, *dt):
        self.world.clock.set(datetime(*dt, tzinfo=timezone.utc))


@pytest.fixture()
def sim(tmp_path, monkeypatch):
    for k, v in TEST_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    from anchorline.core.config import get_settings
    get_settings.cache_clear()
    from anchorline.bootstrap import startup
    from anchorline.core.context import build_simulation_context
    from anchorline.core.util import set_clock
    from anchorline.database import base
    from anchorline.providers.simulation import build_world

    world = build_world()
    ctx = build_simulation_context(world, settings=get_settings())
    startup(get_settings(), ctx)
    s = base.SessionLocal()
    yield Sim(world, ctx, s)
    s.close()
    base.get_engine().dispose()
    set_clock(None)
    get_settings.cache_clear()


def open_position(sim: Sim, ticker: str = "SIMNV", **kw):
    """Publish a well-sourced positive catalyst and run the pipeline until a position is open."""
    from sqlalchemy import select
    from anchorline.database.models import Position
    from anchorline.simulation.scenarios import positive_earnings
    positive_earnings(sim.world, ticker, **kw)
    sim.run("calendar", "collect", "verify", "enrich", "analyze", "entries", "fills")
    return sim.s.execute(select(Position).where(Position.ticker == ticker)).scalars().first()
