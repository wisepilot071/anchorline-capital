"""Dependency container wiring provider implementations to the engines.

PAPER mode: only genuine adapters. Missing credentials leave the adapter in
AWAITING_CREDENTIALS state — the pipeline then blocks the dependent stages; it never
silently substitutes simulation data.
SIMULATION mode: only the isolated simulation adapters, against a separate database.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.core.config import Settings, get_settings
from anchorline.core.util import utcnow
from anchorline.providers.base import (
    ArticleExtractionProvider, EmailProvider, FundamentalsProvider, LLMProvider, MarketDataProvider, NewsProvider,
    PaperBrokerProvider, Provider, RegulatoryFilingsProvider,
)


class EnvironmentMismatch(RuntimeError):
    pass


@dataclass
class Ctx:
    settings: Settings
    mode: str  # SIMULATION | PAPER
    now: Callable[[], datetime]
    broker: PaperBrokerProvider
    market_data: MarketDataProvider
    news: list[NewsProvider]
    extractors: list[ArticleExtractionProvider]
    filings: RegulatoryFilingsProvider
    fundamentals: FundamentalsProvider
    llm_primary: LLMProvider
    llm_secondary: LLMProvider | None
    email: EmailProvider
    world: object | None = None  # SimulationWorld in SIMULATION mode
    extra: dict = field(default_factory=dict)

    def providers(self) -> list[Provider]:
        ps: list[Provider] = [self.broker, self.market_data, *self.news, *self.extractors, self.filings,
                              self.fundamentals, self.llm_primary, self.email]
        if self.llm_secondary is not None:
            ps.append(self.llm_secondary)
        return ps

    @property
    def environment(self) -> str:
        return self.mode


def build_paper_context(settings: Settings | None = None) -> Ctx:
    from anchorline.core.util import set_clock

    set_clock(None)  # paper mode always uses the real clock
    from anchorline.providers.broker.alpaca import AlpacaMarketData, AlpacaNews, AlpacaPaperBroker
    from anchorline.providers.email.gmail import GmailProvider
    from anchorline.providers.filings.sec_edgar import SecCompanyFacts, SecEdgarFilings
    from anchorline.providers.llm.providers import AnthropicLLM, OpenAICompatibleLLM
    from anchorline.providers.scraping.extractors import FirecrawlExtractor, ScrapingBeeExtractor, TrafilaturaExtractor

    s = settings or get_settings()
    assert s.RUN_MODE == "PAPER"

    def llm(kind: str, key: str, model: str, base: str, name: str) -> LLMProvider | None:
        if kind == "anthropic":
            return AnthropicLLM(key, model, name=name)
        if kind == "openai_compatible":
            return OpenAICompatibleLLM(key, model, base or "https://api.openai.com/v1", name=name)
        return None

    filings = SecEdgarFilings(s.SEC_USER_AGENT)
    primary = llm(s.PRIMARY_LLM_PROVIDER, s.PRIMARY_LLM_API_KEY, s.PRIMARY_LLM_MODEL, s.PRIMARY_LLM_BASE_URL, "primary_llm")
    if primary is None:
        primary = AnthropicLLM("", s.PRIMARY_LLM_MODEL, name="primary_llm")  # awaiting credentials
    extractors: list[ArticleExtractionProvider] = [TrafilaturaExtractor()]
    if s.FIRECRAWL_API_KEY:
        extractors.append(FirecrawlExtractor(s.FIRECRAWL_API_KEY))
    if s.SCRAPINGBEE_API_KEY:
        extractors.append(ScrapingBeeExtractor(s.SCRAPINGBEE_API_KEY))
    return Ctx(
        settings=s, mode="PAPER", now=utcnow,
        broker=AlpacaPaperBroker(s.ALPACA_PAPER_API_KEY, s.ALPACA_PAPER_API_SECRET, s.ALPACA_PAPER_BASE_URL),
        market_data=AlpacaMarketData(s.ALPACA_PAPER_API_KEY, s.ALPACA_PAPER_API_SECRET, s.ALPACA_DATA_BASE_URL,
                                     s.ALPACA_MARKET_DATA_FEED),
        news=[AlpacaNews(s.ALPACA_PAPER_API_KEY, s.ALPACA_PAPER_API_SECRET, s.ALPACA_DATA_BASE_URL)],
        extractors=extractors, filings=filings, fundamentals=SecCompanyFacts(s.SEC_USER_AGENT, filings),
        llm_primary=primary,
        llm_secondary=llm(s.SECONDARY_LLM_PROVIDER, s.SECONDARY_LLM_API_KEY, s.SECONDARY_LLM_MODEL,
                          s.SECONDARY_LLM_BASE_URL, "secondary_llm"),
        email=GmailProvider(s.EMAIL_ADDRESS, s.EMAIL_CLIENT_ID, s.EMAIL_CLIENT_SECRET, s.EMAIL_REFRESH_TOKEN),
    )


def build_simulation_context(world=None, settings: Settings | None = None) -> Ctx:
    from anchorline.providers.simulation import build_world

    s = settings or get_settings()
    w = world or build_world()
    from anchorline.core.util import set_clock

    set_clock(w.clock.now)
    return Ctx(settings=s, mode="SIMULATION", now=w.clock.now, broker=w.broker, market_data=w.market_data,
               news=[w.news], extractors=[w.extractor], filings=w.filings, fundamentals=w.fundamentals,
               llm_primary=w.llm_primary, llm_secondary=w.llm_secondary, email=w.email, world=w)


def build_context(settings: Settings | None = None) -> Ctx:
    s = settings or get_settings()
    return build_simulation_context(settings=s) if s.RUN_MODE == "SIMULATION" else build_paper_context(s)


def assert_environment(s: Session, mode: str) -> None:
    """Simulation and paper records must never share a database."""
    from anchorline.database.models import SystemMeta

    row = s.execute(select(SystemMeta).where(SystemMeta.key == "environment")).scalar_one_or_none()
    if row is None:
        s.add(SystemMeta(key="environment", value=mode))
        s.flush()
        return
    if row.value != mode:
        raise EnvironmentMismatch(f"database is marked {row.value}; refusing to run in {mode} mode")
