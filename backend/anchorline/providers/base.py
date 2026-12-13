"""Provider interfaces (spec section 5). Business logic depends only on these ABCs.

Every provider exposes availability, auth status, last success, error class, latency,
rate-limit info, usage and freshness through ``ProviderStatus`` + ``health_check()``.
"""
from __future__ import annotations

import abc
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Optional

import httpx

from anchorline.core.resilience import (
    AwaitingCredentials, CircuitBreaker, ErrorClass, ProviderError, classify_exception, classify_http_status,
)
from anchorline.core.util import utcnow
from anchorline.core.security import redact


@dataclass
class ProviderStatus:
    name: str
    kind: str
    mode: str  # GENUINE | SIMULATION
    status: str = "UNKNOWN"  # HEALTHY | DEGRADED | UNAVAILABLE | AWAITING_CREDENTIALS
    auth_status: str = "UNKNOWN"
    last_success_at: Optional[datetime] = None
    last_error_at: Optional[datetime] = None
    last_error_class: Optional[str] = None
    last_error_message: Optional[str] = None
    latency_ms: Optional[int] = None
    rate_limit_remaining: Optional[int] = None
    usage_count: int = 0
    data_freshness_at: Optional[datetime] = None
    connection_verified: bool = False
    missing_credentials: list[str] = field(default_factory=list)


class Provider(abc.ABC):
    kind: str = "generic"
    mode: str = "GENUINE"

    def __init__(self, name: str, required_credentials: dict[str, str] | None = None):
        self.name = name
        self._required = required_credentials or {}
        self.status = ProviderStatus(name=name, kind=self.kind, mode=self.mode)
        self.breaker = CircuitBreaker(name=name)
        missing = [k for k, v in self._required.items() if not v]
        if missing:
            self.status.status = "AWAITING_CREDENTIALS"
            self.status.auth_status = "MISSING"
            self.status.missing_credentials = missing

    @property
    def awaiting_credentials(self) -> bool:
        return bool(self.status.missing_credentials)

    def _require_credentials(self) -> None:
        if self.awaiting_credentials:
            raise AwaitingCredentials(self.name, self.status.missing_credentials)

    def _record_success(self, latency_ms: int, rate_limit_remaining: int | None = None) -> None:
        st = self.status
        st.status = "HEALTHY"
        st.auth_status = "OK"
        st.last_success_at = utcnow()
        st.latency_ms = latency_ms
        st.usage_count += 1
        if rate_limit_remaining is not None:
            st.rate_limit_remaining = rate_limit_remaining

    def _record_error(self, exc: Exception) -> None:
        st = self.status
        ec = classify_exception(exc)
        st.last_error_at = utcnow()
        st.last_error_class = ec.value
        st.last_error_message = redact(exc)[:300]
        if ec == ErrorClass.AUTHENTICATION_FAILURE:
            st.auth_status = "FAILED"
            st.status = "UNAVAILABLE"
        elif ec == ErrorClass.AWAITING_CREDENTIALS:
            st.status = "AWAITING_CREDENTIALS"
        elif ec != ErrorClass.INVALID_INPUT:
            st.status = "DEGRADED" if self.breaker.state == "CLOSED" else "UNAVAILABLE"

    def tracked(self, fn: Callable[[], Any]) -> Any:
        self._require_credentials()
        t0 = time.perf_counter()
        try:
            result = self.breaker.call(fn)
        except Exception as exc:
            self._record_error(exc)
            raise
        self._record_success(int((time.perf_counter() - t0) * 1000))
        return result

    @abc.abstractmethod
    def health_check(self) -> ProviderStatus: ...


class HttpProvider(Provider):
    timeout = httpx.Timeout(15.0, connect=5.0)

    def __init__(self, name: str, required_credentials: dict[str, str] | None = None,
                 client: httpx.Client | None = None):
        super().__init__(name, required_credentials)
        self._client = client or httpx.Client(timeout=self.timeout, follow_redirects=False)

    def _request(self, method: str, url: str, **kw) -> httpx.Response:
        def call() -> httpx.Response:
            try:
                r = self._client.request(method, url, **kw)
            except httpx.TimeoutException as exc:
                raise ProviderError(f"{self.name} timeout: {exc}", ErrorClass.NETWORK_TIMEOUT) from exc
            except httpx.TransportError as exc:
                raise ProviderError(f"{self.name} network error: {exc}", ErrorClass.NETWORK_TIMEOUT) from exc
            if r.status_code >= 400:
                raise ProviderError(f"{self.name} HTTP {r.status_code}: {r.text[:200]}",
                                    classify_http_status(r.status_code), r.status_code)
            return r

        r = self.tracked(call)
        rl = r.headers.get("x-ratelimit-remaining")
        if rl and rl.isdigit():
            self.status.rate_limit_remaining = int(rl)
        return r


# ----------------------------------------------------------------- interfaces
@dataclass
class NewsItem:
    provider: str
    provider_article_id: str | None
    url: str
    headline: str
    summary: str
    content: str
    author: str | None
    publisher_name: str
    publisher_domain: str
    published_at: datetime | None
    updated_at: datetime | None
    symbols: list[str]
    raw: dict = field(default_factory=dict)
    is_simulated: bool = False


class NewsProvider(Provider):
    kind = "news"

    @abc.abstractmethod
    def fetch_latest(self, since: datetime, symbols: list[str] | None = None, limit: int = 50) -> list[NewsItem]: ...


@dataclass
class ExtractedArticle:
    url: str
    final_url: str
    http_status: int
    title: str | None
    text: str
    author: str | None
    published_at: datetime | None
    publisher_domain: str
    status: str  # OK | PARTIAL | EMPTY | FAILED | ACCESS_DENIED
    quality: Decimal


class ArticleExtractionProvider(Provider):
    kind = "article_extraction"

    @abc.abstractmethod
    def extract(self, url: str, allowed_domains: list[str]) -> ExtractedArticle: ...


@dataclass
class Filing:
    cik: str
    ticker: str
    form: str
    accession: str
    filed_at: datetime
    url: str
    primary_document_text: str
    items: list[str]
    company_name: str


class RegulatoryFilingsProvider(Provider):
    kind = "regulatory_filings"

    @abc.abstractmethod
    def recent_filings(self, tickers: list[str], forms: tuple[str, ...], since: datetime) -> list[Filing]: ...

    @abc.abstractmethod
    def ticker_map(self) -> dict[str, dict]: ...


@dataclass
class Quote:
    ticker: str
    bid: Decimal | None
    ask: Decimal | None
    last: Decimal | None
    timestamp: datetime | None
    feed: str
    realtime: bool


@dataclass
class Bar:
    day: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int


@dataclass
class AssetInfo:
    ticker: str
    name: str
    exchange: str
    asset_class: str
    tradable: bool
    fractionable: bool
    status: str
    sector: str | None = None


class MarketDataProvider(Provider):
    kind = "market_data"

    @abc.abstractmethod
    def latest_quote(self, ticker: str) -> Quote: ...

    @abc.abstractmethod
    def daily_bars(self, ticker: str, start: date, end: date) -> list[Bar]: ...

    @abc.abstractmethod
    def intraday_bars(self, ticker: str, start: datetime, end: datetime) -> list[Bar]: ...


class FundamentalsProvider(Provider):
    kind = "fundamentals"

    @abc.abstractmethod
    def fundamentals(self, ticker: str) -> dict: ...


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    request_id: str | None = None


class LLMProvider(Provider):
    kind = "llm"
    model: str = ""

    @abc.abstractmethod
    def complete_json(self, system: str, user: str, *, max_tokens: int = 2000, task: str = "") -> LLMResult: ...


class EmbeddingProvider(Provider):
    kind = "embedding"

    @abc.abstractmethod
    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass
class BrokerAccount:
    account_id: str
    status: str
    cash: Decimal
    equity: Decimal
    buying_power: Decimal
    is_paper: bool
    trading_blocked: bool
    currency: str = "USD"


@dataclass
class BrokerPosition:
    ticker: str
    qty: Decimal
    avg_entry_price: Decimal
    market_value: Decimal
    current_price: Decimal | None


@dataclass
class BrokerOrderInfo:
    broker_order_id: str
    client_order_id: str
    ticker: str
    side: str
    qty: Decimal
    filled_qty: Decimal
    filled_avg_price: Decimal | None
    status: str  # raw broker status
    submitted_at: datetime | None
    raw: dict = field(default_factory=dict)


@dataclass
class BrokerFillInfo:
    fill_id: str
    broker_order_id: str
    ticker: str
    side: str
    qty: Decimal
    price: Decimal
    executed_at: datetime
    raw: dict = field(default_factory=dict)


@dataclass
class MarketClock:
    timestamp: datetime
    is_open: bool
    next_open: datetime
    next_close: datetime


@dataclass
class CalendarDay:
    day: date
    open_utc: datetime
    close_utc: datetime


class PaperBrokerProvider(Provider):
    kind = "paper_broker"

    @abc.abstractmethod
    def get_account(self) -> BrokerAccount: ...

    @abc.abstractmethod
    def list_positions(self) -> list[BrokerPosition]: ...

    @abc.abstractmethod
    def list_open_orders(self) -> list[BrokerOrderInfo]: ...

    @abc.abstractmethod
    def submit_order(self, *, client_order_id: str, ticker: str, side: str, qty: Decimal, order_type: str,
                     time_in_force: str, limit_price: Decimal | None = None) -> BrokerOrderInfo: ...

    @abc.abstractmethod
    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrderInfo | None: ...

    @abc.abstractmethod
    def cancel_order(self, broker_order_id: str) -> None: ...

    @abc.abstractmethod
    def fills_since(self, since: datetime) -> list[BrokerFillInfo]: ...

    @abc.abstractmethod
    def get_asset(self, ticker: str) -> AssetInfo | None: ...

    @abc.abstractmethod
    def clock(self) -> MarketClock: ...

    @abc.abstractmethod
    def calendar(self, start: date, end: date) -> list[CalendarDay]: ...


@dataclass
class InboundEmail:
    provider_message_id: str
    rfc_message_id: str | None
    thread_id: str | None
    sender_address: str
    sender_display: str
    recipient: str
    subject: str
    received_at: datetime
    body: str
    auth_results: dict
    is_simulated: bool = False


class EmailProvider(Provider):
    kind = "email"

    @abc.abstractmethod
    def fetch_new(self, cursor: str | None) -> tuple[list[InboundEmail], str | None]: ...

    @abc.abstractmethod
    def send(self, to: str, subject: str, body: str, *, idempotency_key: str,
             in_reply_to: str | None = None) -> str: ...


class MonitoringProvider(Provider):
    kind = "monitoring"

    @abc.abstractmethod
    def capture(self, message: str, level: str = "error", **context) -> None: ...
