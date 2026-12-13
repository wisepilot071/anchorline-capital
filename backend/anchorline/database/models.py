"""All persistent entities (spec section 26). Monetary values use NUMERIC, never float."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import (
    JSON, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from anchorline.core.util import new_id, utcnow
from anchorline.database.base import MONEY, QTY, Base


def _id(prefix: str):
    return mapped_column(String(64), primary_key=True, default=lambda: new_id(prefix))


def _ts():
    return mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


# ---------------------------------------------------------------- identity & access
class Role(Base):
    __tablename__ = "roles"
    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    description: Mapped[str] = mapped_column(String(200), default="")


class Family(Base):
    __tablename__ = "families"
    family_id: Mapped[str] = _id("fam")
    code: Mapped[str] = mapped_column(String(32), unique=True)
    display_name: Mapped[str] = mapped_column(String(120))


class FamilyAllocation(Base):
    __tablename__ = "family_allocations"
    __table_args__ = (UniqueConstraint("family_id", "version"),)
    allocation_id: Mapped[str] = _id("alloc")
    family_id: Mapped[str] = mapped_column(ForeignKey("families.family_id"))
    fraction: Mapped[Decimal] = mapped_column(QTY)
    version: Mapped[int] = mapped_column(Integer, default=1)
    effective_from: Mapped[datetime] = _ts()
    basis: Mapped[str] = mapped_column(String(200), default="EQUAL_ALLOCATION_SIMULATION (1/14); not actual ownership records")


class User(Base):
    __tablename__ = "users"
    user_id: Mapped[str] = _id("usr")
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(ForeignKey("roles.name"))
    family_id: Mapped[Optional[str]] = mapped_column(ForeignKey("families.family_id"), nullable=True)
    created_at: Mapped[datetime] = _ts()


# ---------------------------------------------------------------- platform meta
class SystemMeta(Base):
    __tablename__ = "system_meta"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = _ts()


class ProviderHealth(Base):
    __tablename__ = "provider_health"
    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(16))  # GENUINE | SIMULATION
    status: Mapped[str] = mapped_column(String(32))  # HEALTHY | DEGRADED | UNAVAILABLE | AWAITING_CREDENTIALS
    auth_status: Mapped[str] = mapped_column(String(32), default="UNKNOWN")
    last_success_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_class: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    latency_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rate_limit_remaining: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    usage_count: Mapped[int] = mapped_column(Integer, default=0)
    data_freshness_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    circuit_state: Mapped[str] = mapped_column(String(16), default="CLOSED")
    connection_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = _ts()


class MarketCalendarDay(Base):
    __tablename__ = "market_calendar"
    session_date: Mapped[date] = mapped_column(Date, primary_key=True)
    open_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    close_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    early_close: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(64))


# ---------------------------------------------------------------- news & events
class NewsSource(Base):
    __tablename__ = "news_sources"
    source_id: Mapped[str] = _id("src")
    publisher_name: Mapped[str] = mapped_column(String(200))
    canonical_domain: Mapped[str] = mapped_column(String(200), unique=True)
    source_category: Mapped[str] = mapped_column(String(48))
    ownership_group: Mapped[str] = mapped_column(String(120))
    initial_reliability: Mapped[Decimal] = mapped_column(QTY)
    factual_reliability: Mapped[Decimal] = mapped_column(QTY)
    signal_usefulness: Mapped[Decimal] = mapped_column(QTY)
    factual_sample_count: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    signal_sample_count: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    allowlisted: Mapped[bool] = mapped_column(Boolean, default=False)
    verification_history: Mapped[list] = mapped_column(JSON, default=list)
    last_successful_collection: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    source_status: Mapped[str] = mapped_column(String(24), default="ACTIVE")
    version: Mapped[int] = mapped_column(Integer, default=1)


class NewsArticle(Base):
    __tablename__ = "news_articles"
    news_id: Mapped[str] = _id("news")
    source_id: Mapped[str] = mapped_column(ForeignKey("news_sources.source_id"))
    provider: Mapped[str] = mapped_column(String(64))
    provider_article_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    canonical_url: Mapped[str] = mapped_column(String(1000), unique=True)
    headline: Mapped[str] = mapped_column(String(1000))
    normalized_headline: Mapped[str] = mapped_column(String(1000), index=True)
    extracted_content: Mapped[str] = mapped_column(Text, default="")
    author: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    source_updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    discovered_at: Mapped[datetime] = _ts()
    retrieved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    extraction_status: Mapped[str] = mapped_column(String(32))
    extraction_quality: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    candidate_tickers: Mapped[list] = mapped_column(JSON, default=list)
    provider_metadata: Mapped[dict] = mapped_column(JSON, default=dict)
    verification_state: Mapped[str] = mapped_column(String(32), default="COLLECTED", index=True)
    rejection_reasons: Mapped[list] = mapped_column(JSON, default=list)
    duplicate_of: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    event_id: Mapped[Optional[str]] = mapped_column(ForeignKey("financial_events.event_id"), nullable=True)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False)


class FinancialEvent(Base):
    __tablename__ = "financial_events"
    event_id: Mapped[str] = _id("evt")
    fingerprint: Mapped[str] = mapped_column(String(128), unique=True)
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    event_type: Mapped[str] = mapped_column(String(48))
    title: Mapped[str] = mapped_column(String(1000))
    event_timestamp: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    first_seen_at: Mapped[datetime] = _ts()
    verification_state: Mapped[str] = mapped_column(String(32), default="VALIDATING")
    workflow_state: Mapped[str] = mapped_column(String(48), default="RAW_NEWS_COLLECTED")
    independent_source_count: Mapped[int] = mapped_column(Integer, default=0)
    ownership_groups: Mapped[list] = mapped_column(JSON, default=list)
    has_primary_evidence: Mapped[bool] = mapped_column(Boolean, default=False)
    facts: Mapped[dict] = mapped_column(JSON, default=dict)
    contradictions: Mapped[list] = mapped_column(JSON, default=list)
    rejection_reasons: Mapped[list] = mapped_column(JSON, default=list)
    correlation_id: Mapped[str] = mapped_column(String(64), default=lambda: new_id("cor"))
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts()


class ArticleClaim(Base):
    __tablename__ = "article_claims"
    claim_id: Mapped[str] = _id("clm")
    news_id: Mapped[str] = mapped_column(ForeignKey("news_articles.news_id"))
    event_id: Mapped[Optional[str]] = mapped_column(ForeignKey("financial_events.event_id"), nullable=True)
    claim_type: Mapped[str] = mapped_column(String(24))  # VERIFIED_FACT | NUMERICAL | UNVERIFIED
    claim_text: Mapped[str] = mapped_column(Text)
    evidence_quote: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    numeric_value: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    quote_matches_source: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _ts()


class EventEvidence(Base):
    __tablename__ = "event_evidence"
    __table_args__ = (UniqueConstraint("event_id", "news_id"),)
    evidence_id: Mapped[str] = _id("ev")
    event_id: Mapped[str] = mapped_column(ForeignKey("financial_events.event_id"), index=True)
    news_id: Mapped[str] = mapped_column(ForeignKey("news_articles.news_id"))
    source_id: Mapped[str] = mapped_column(ForeignKey("news_sources.source_id"))
    url: Mapped[str] = mapped_column(String(1000))
    role: Mapped[str] = mapped_column(String(24))  # PRIMARY | INDEPENDENT | SYNDICATED | CONTRADICTING
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    valid: Mapped[bool] = mapped_column(Boolean, default=True)
    invalidated_reason: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = _ts()


# ---------------------------------------------------------------- market data
class MarketSnapshot(Base):
    __tablename__ = "market_snapshots"
    snapshot_id: Mapped[str] = _id("mkt")
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    feed: Mapped[str] = mapped_column(String(32))
    feed_is_realtime: Mapped[bool] = mapped_column(Boolean, default=False)
    bid: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    ask: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    last_price: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    quote_timestamp: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    prev_close: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    day_volume: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    avg_daily_volume: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tradable: Mapped[bool] = mapped_column(Boolean, default=False)
    fractionable: Mapped[bool] = mapped_column(Boolean, default=False)
    validation: Mapped[dict] = mapped_column(JSON, default=dict)
    valid: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _ts()


class HistoricalBar(Base):
    __tablename__ = "historical_market_data"
    __table_args__ = (UniqueConstraint("ticker", "bar_date", "feed"),)
    bar_id: Mapped[str] = _id("bar")
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    bar_date: Mapped[date] = mapped_column(Date)
    open: Mapped[Decimal] = mapped_column(MONEY)
    high: Mapped[Decimal] = mapped_column(MONEY)
    low: Mapped[Decimal] = mapped_column(MONEY)
    close: Mapped[Decimal] = mapped_column(MONEY)
    volume: Mapped[int] = mapped_column(Integer)
    feed: Mapped[str] = mapped_column(String(32))


class FundamentalSnapshot(Base):
    __tablename__ = "fundamental_snapshots"
    fundamental_id: Mapped[str] = _id("fnd")
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    cik: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    missing: Mapped[list] = mapped_column(JSON, default=list)
    source: Mapped[str] = mapped_column(String(64))
    retrieved_at: Mapped[datetime] = _ts()


# ---------------------------------------------------------------- intelligence
class Opportunity(Base):
    __tablename__ = "opportunities"
    __table_args__ = (UniqueConstraint("event_id", "ticker"),)
    opportunity_id: Mapped[str] = _id("opp")
    event_id: Mapped[str] = mapped_column(ForeignKey("financial_events.event_id"))
    ticker: Mapped[str] = mapped_column(String(16))
    workflow_state: Mapped[str] = mapped_column(String(48), index=True)
    snapshot_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    enriched_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    market_snapshot_id: Mapped[Optional[str]] = mapped_column(ForeignKey("market_snapshots.snapshot_id"), nullable=True)
    final_decision_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    score: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    rejection_codes: Mapped[list] = mapped_column(JSON, default=list)
    correlation_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts()


class AgentAnalysis(Base):
    __tablename__ = "agent_analyses"
    analysis_id: Mapped[str] = _id("ana")
    opportunity_id: Mapped[str] = mapped_column(ForeignKey("opportunities.opportunity_id"), index=True)
    agent: Mapped[str] = mapped_column(String(32))
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(128))
    prompt_version: Mapped[str] = mapped_column(String(32))
    input_version: Mapped[str] = mapped_column(String(64))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    output: Mapped[dict] = mapped_column(JSON, default=dict)
    valid: Mapped[bool] = mapped_column(Boolean, default=False)
    validation_errors: Mapped[list] = mapped_column(JSON, default=list)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = _ts()


class DecisionProposal(Base):
    """Append-only. A revision is a new row pointing to revision_of."""
    __tablename__ = "decision_proposals"
    decision_id: Mapped[str] = _id("dec")
    opportunity_id: Mapped[str] = mapped_column(ForeignKey("opportunities.opportunity_id"), index=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("financial_events.event_id"))
    ticker: Mapped[str] = mapped_column(String(16))
    proposed_action: Mapped[str] = mapped_column(String(32))
    revision: Mapped[int] = mapped_column(Integer, default=0)
    revision_of: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON)
    model_version: Mapped[str] = mapped_column(String(128))
    policy_version_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _ts()


class CriticReview(Base):
    __tablename__ = "critic_reviews"
    review_id: Mapped[str] = _id("crt")
    decision_id: Mapped[str] = mapped_column(ForeignKey("decision_proposals.decision_id"), index=True)
    opportunity_id: Mapped[str] = mapped_column(ForeignKey("opportunities.opportunity_id"))
    cycle: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(128))
    independent_provider: Mapped[bool] = mapped_column(Boolean, default=False)
    verdict: Mapped[str] = mapped_column(String(32))
    output: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = _ts()


class OpportunityScore(Base):
    __tablename__ = "opportunity_scores"
    score_id: Mapped[str] = _id("scr")
    opportunity_id: Mapped[str] = mapped_column(ForeignKey("opportunities.opportunity_id"), index=True)
    decision_id: Mapped[str] = mapped_column(String(64))
    criteria: Mapped[dict] = mapped_column(JSON)
    weighted_score: Mapped[Decimal] = mapped_column(QTY)
    band: Mapped[str] = mapped_column(String(32))
    missing: Mapped[list] = mapped_column(JSON, default=list)
    rubric_version: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = _ts()


# ---------------------------------------------------------------- policy
class PolicyVersion(Base):
    __tablename__ = "policy_versions"
    policy_version_id: Mapped[str] = _id("pol")
    version_number: Mapped[int] = mapped_column(Integer, unique=True)
    previous_version_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    values: Mapped[dict] = mapped_column(JSON)
    # True for exactly one row, NULL otherwise -> UNIQUE enforces a single active version.
    is_active: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, unique=True)
    effective_at: Mapped[datetime] = _ts()
    originating_email_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = _ts()


class PolicyChange(Base):
    __tablename__ = "policy_changes"
    change_id: Mapped[str] = _id("pch")
    policy_version_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    previous_version_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    originating_email_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    command_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    changed_fields: Mapped[list] = mapped_column(JSON, default=list)
    previous_values: Mapped[dict] = mapped_column(JSON, default=dict)
    new_values: Mapped[dict] = mapped_column(JSON, default=dict)
    validation_results: Mapped[dict] = mapped_column(JSON, default=dict)
    application_status: Mapped[str] = mapped_column(String(32))
    remediation: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = _ts()


# ---------------------------------------------------------------- risk & execution
class RiskCheck(Base):
    __tablename__ = "risk_checks"
    risk_check_id: Mapped[str] = _id("rsk")
    opportunity_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    decision_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    ticker: Mapped[str] = mapped_column(String(16))
    stage: Mapped[str] = mapped_column(String(32))  # PRE_TRADE | PRE_SUBMISSION
    approved: Mapped[bool] = mapped_column(Boolean)
    approved_quantity: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    approved_notional: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    policy_version_id: Mapped[str] = mapped_column(String(64))
    account_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    exposure_before: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    exposure_after: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    cash_before: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    projected_cash_after: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    check_results: Mapped[list] = mapped_column(JSON, default=list)
    rejection_codes: Mapped[list] = mapped_column(JSON, default=list)
    validation_timestamp: Mapped[datetime] = _ts()
    approval_expiry: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    invalidated: Mapped[bool] = mapped_column(Boolean, default=False)


class OrderIntent(Base):
    __tablename__ = "order_intents"
    order_intent_id: Mapped[str] = _id("oi")
    client_order_id: Mapped[str] = mapped_column(String(64), unique=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    opportunity_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    decision_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    position_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    risk_check_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    side: Mapped[str] = mapped_column(String(8))
    quantity: Mapped[Decimal] = mapped_column(QTY)
    order_type: Mapped[str] = mapped_column(String(16))
    limit_price: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    time_in_force: Mapped[str] = mapped_column(String(8), default="day")
    purpose: Mapped[str] = mapped_column(String(16))  # ENTRY | EXIT | REMEDIATION
    exit_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    exit_priority: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    state: Mapped[str] = mapped_column(String(32), index=True)
    policy_version_id: Mapped[str] = mapped_column(String(64))
    decision_price: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    submission_quote: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    submit_attempts: Mapped[int] = mapped_column(Integer, default=0)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts()


class CapitalReservation(Base):
    __tablename__ = "capital_reservations"
    reservation_id: Mapped[str] = _id("res")
    order_intent_id: Mapped[str] = mapped_column(ForeignKey("order_intents.order_intent_id"), unique=True)
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE", index=True)
    created_at: Mapped[datetime] = _ts()
    released_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    release_reason: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)


class BrokerOrder(Base):
    __tablename__ = "broker_orders"
    broker_order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    order_intent_id: Mapped[str] = mapped_column(ForeignKey("order_intents.order_intent_id"), index=True)
    client_order_id: Mapped[str] = mapped_column(String(64), unique=True)
    ticker: Mapped[str] = mapped_column(String(16))
    side: Mapped[str] = mapped_column(String(8))
    qty: Mapped[Decimal] = mapped_column(QTY)
    filled_qty: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    filled_avg_price: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    status: Mapped[str] = mapped_column(String(32))
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = _ts()


class BrokerFill(Base):
    __tablename__ = "broker_fills"
    fill_id: Mapped[str] = mapped_column(String(128), primary_key=True)  # broker activity id -> dedupe
    broker_order_id: Mapped[str] = mapped_column(ForeignKey("broker_orders.broker_order_id"), index=True)
    order_intent_id: Mapped[str] = mapped_column(ForeignKey("order_intents.order_intent_id"))
    ticker: Mapped[str] = mapped_column(String(16))
    side: Mapped[str] = mapped_column(String(8))
    qty: Mapped[Decimal] = mapped_column(QTY)
    price: Mapped[Decimal] = mapped_column(MONEY)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fees: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    recorded_at: Mapped[datetime] = _ts()


class Position(Base):
    __tablename__ = "positions"
    position_id: Mapped[str] = _id("pos")
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    entry_event_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    opening_decision_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    opportunity_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    quantity_open: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    quantity_opened_total: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    entry_timestamp: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    entry_session: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    average_entry_price: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    latest_price: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    latest_price_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    latest_market_value: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    mandatory_exit_session: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    exit_deadline_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    current_policy_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    thesis_status: Mapped[str] = mapped_column(String(32), default="THESIS_VALID")
    status: Mapped[str] = mapped_column(String(32), default="PENDING_ENTRY", index=True)
    realized_pnl: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    unrealized_pnl: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    exit_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    reconciliation_status: Mapped[str] = mapped_column(String(32), default="UNRECONCILED")
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts()


class PositionLot(Base):
    __tablename__ = "position_lots"
    lot_id: Mapped[str] = _id("lot")
    position_id: Mapped[str] = mapped_column(ForeignKey("positions.position_id"), index=True)
    fill_id: Mapped[str] = mapped_column(ForeignKey("broker_fills.fill_id"), unique=True)
    quantity_original: Mapped[Decimal] = mapped_column(QTY)
    quantity_remaining: Mapped[Decimal] = mapped_column(QTY)
    price: Mapped[Decimal] = mapped_column(MONEY)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LotClosure(Base):
    """FIFO matching of a closing fill against opening lots (realised P&L attribution)."""
    __tablename__ = "lot_closures"
    __table_args__ = (UniqueConstraint("lot_id", "closing_fill_id"),)
    closure_id: Mapped[str] = _id("lcl")
    lot_id: Mapped[str] = mapped_column(ForeignKey("position_lots.lot_id"))
    closing_fill_id: Mapped[str] = mapped_column(ForeignKey("broker_fills.fill_id"))
    quantity: Mapped[Decimal] = mapped_column(QTY)
    open_price: Mapped[Decimal] = mapped_column(MONEY)
    close_price: Mapped[Decimal] = mapped_column(MONEY)
    realized_pnl: Mapped[Decimal] = mapped_column(MONEY)


class CompletedTrade(Base):
    __tablename__ = "completed_trades"
    trade_id: Mapped[str] = _id("trd")
    position_id: Mapped[str] = mapped_column(ForeignKey("positions.position_id"), unique=True)
    ticker: Mapped[str] = mapped_column(String(16))
    entry_event_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    opening_decision_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(QTY)
    avg_entry_price: Mapped[Decimal] = mapped_column(MONEY)
    avg_exit_price: Mapped[Decimal] = mapped_column(MONEY)
    realized_pnl: Mapped[Decimal] = mapped_column(MONEY)
    realized_return: Mapped[Decimal] = mapped_column(QTY)
    entry_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    exit_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    holding_sessions: Mapped[int] = mapped_column(Integer)
    exit_reason: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _ts()


# ---------------------------------------------------------------- learning
class TradeEvaluation(Base):
    __tablename__ = "trade_evaluations"
    evaluation_id: Mapped[str] = _id("evl")
    trade_id: Mapped[str] = mapped_column(ForeignKey("completed_trades.trade_id"), unique=True)
    metrics: Mapped[dict] = mapped_column(JSON)
    unavailable_metrics: Mapped[list] = mapped_column(JSON, default=list)
    directional_accuracy: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    error_category: Mapped[str] = mapped_column(String(48))
    notes: Mapped[str] = mapped_column(Text, default="")
    learning_status: Mapped[str] = mapped_column(String(32), default="PENDING")
    created_at: Mapped[datetime] = _ts()


class LearningApplication(Base):
    """Guarantees an evaluation updates a learning dimension at most once."""
    __tablename__ = "learning_applications"
    __table_args__ = (UniqueConstraint("evaluation_id", "dimension"),)
    application_id: Mapped[str] = _id("lap")
    evaluation_id: Mapped[str] = mapped_column(ForeignKey("trade_evaluations.evaluation_id"))
    dimension: Mapped[str] = mapped_column(String(120))
    applied_at: Mapped[datetime] = _ts()


class SourceLearningUpdate(Base):
    __tablename__ = "source_learning_updates"
    __table_args__ = (UniqueConstraint("evaluation_id", "source_id", "dimension"),)
    learning_update_id: Mapped[str] = _id("lup")
    source_id: Mapped[str] = mapped_column(ForeignKey("news_sources.source_id"), index=True)
    dimension: Mapped[str] = mapped_column(String(32))
    evaluation_id: Mapped[str] = mapped_column(ForeignKey("trade_evaluations.evaluation_id"))
    previous_weight: Mapped[Decimal] = mapped_column(QTY)
    updated_weight: Mapped[Decimal] = mapped_column(QTY)
    sample_count: Mapped[Decimal] = mapped_column(QTY)
    update_reason: Mapped[str] = mapped_column(String(300))
    effective_timestamp: Mapped[datetime] = _ts()


class EventPerformanceStatistic(Base):
    __tablename__ = "event_performance_statistics"
    event_type: Mapped[str] = mapped_column(String(48), primary_key=True)
    sample_count: Mapped[int] = mapped_column(Integer, default=0)
    positive_outcomes: Mapped[int] = mapped_column(Integer, default=0)
    negative_outcomes: Mapped[int] = mapped_column(Integer, default=0)
    sum_return: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    average_return: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    sum_benchmark_relative: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    benchmark_relative_return: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    benchmark_samples: Mapped[int] = mapped_column(Integer, default=0)
    uncertainty: Mapped[str] = mapped_column(String(32), default="LIMITED_SAMPLE")
    updated_at: Mapped[datetime] = _ts()


class DecisionLearningCase(Base):
    __tablename__ = "decision_learning_cases"
    case_id: Mapped[str] = _id("dlc")
    evaluation_id: Mapped[str] = mapped_column(ForeignKey("trade_evaluations.evaluation_id"), unique=True)
    trade_id: Mapped[str] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(48), index=True)
    ticker: Mapped[str] = mapped_column(String(16))
    source_ids: Mapped[list] = mapped_column(JSON, default=list)
    directional_hypothesis: Mapped[str] = mapped_column(Text)
    original_uncertainty: Mapped[str] = mapped_column(String(32))
    evidence_ids: Mapped[list] = mapped_column(JSON, default=list)
    outcome_return: Mapped[Decimal] = mapped_column(QTY)
    error_category: Mapped[str] = mapped_column(String(48))
    shortcomings: Mapped[str] = mapped_column(Text, default="")
    available_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # no look-ahead retrieval
    created_at: Mapped[datetime] = _ts()


class ExecutionQualityStatistic(Base):
    __tablename__ = "execution_quality_statistics"
    stat_id: Mapped[str] = _id("eqs")
    order_intent_id: Mapped[str] = mapped_column(ForeignKey("order_intents.order_intent_id"), unique=True)
    ticker: Mapped[str] = mapped_column(String(16))
    side: Mapped[str] = mapped_column(String(8))
    decision_price: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    submission_quote: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    fill_price: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    slippage_bps: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    latency_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    partial_fill: Mapped[bool] = mapped_column(Boolean, default=False)
    rejected: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _ts()


# ---------------------------------------------------------------- portfolio
class PortfolioSnapshot(Base):
    __tablename__ = "portfolio_snapshots"
    snapshot_id: Mapped[str] = _id("pfs")
    taken_at: Mapped[datetime] = _ts()
    equity: Mapped[Decimal] = mapped_column(MONEY)
    cash: Mapped[Decimal] = mapped_column(MONEY)
    positions_value: Mapped[Decimal] = mapped_column(MONEY)
    environment: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(32))
    positions: Mapped[list] = mapped_column(JSON, default=list)
    reconciled: Mapped[bool] = mapped_column(Boolean, default=False)


# ---------------------------------------------------------------- email
class EmailMessage(Base):
    __tablename__ = "email_messages"
    email_id: Mapped[str] = _id("eml")
    provider_message_id: Mapped[str] = mapped_column(String(200), unique=True)
    rfc_message_id: Mapped[Optional[str]] = mapped_column(String(300), nullable=True, unique=True)
    thread_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    sender: Mapped[str] = mapped_column(String(320))
    sender_display: Mapped[str] = mapped_column(String(320), default="")
    recipient: Mapped[str] = mapped_column(String(320), default="")
    subject: Mapped[str] = mapped_column(String(1000), default="")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    body: Mapped[str] = mapped_column(Text, default="")
    auth_results: Mapped[dict] = mapped_column(JSON, default=dict)
    authenticated: Mapped[bool] = mapped_column(Boolean, default=False)
    auth_failure_reasons: Mapped[list] = mapped_column(JSON, default=list)
    intent: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    processing_state: Mapped[str] = mapped_column(String(32), default="RECEIVED")
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _ts()


class EmailCommand(Base):
    __tablename__ = "email_commands"
    command_id: Mapped[str] = _id("cmd")
    email_id: Mapped[str] = mapped_column(ForeignKey("email_messages.email_id"), index=True)
    command_type: Mapped[str] = mapped_column(String(48))
    parameters: Mapped[dict] = mapped_column(JSON, default=dict)
    validation_status: Mapped[str] = mapped_column(String(32))
    validation_errors: Mapped[list] = mapped_column(JSON, default=list)
    policy_version_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = _ts()


class EmailReport(Base):
    __tablename__ = "email_reports"
    report_id: Mapped[str] = _id("rpt")
    report_key: Mapped[str] = mapped_column(String(200), unique=True)
    report_type: Mapped[str] = mapped_column(String(24))
    report_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    recipient: Mapped[str] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(String(500))
    body: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    narrative_source: Mapped[str] = mapped_column(String(16), default="TEMPLATE")
    environment: Mapped[str] = mapped_column(String(16))
    related_email_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    generated_at: Mapped[datetime] = _ts()
    send_attempts: Mapped[int] = mapped_column(Integer, default=0)
    provider_message_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    delivery_status: Mapped[str] = mapped_column(String(32), default="PENDING")
    last_error: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)


# ---------------------------------------------------------------- cost
class ApiUsage(Base):
    __tablename__ = "api_usage"
    usage_id: Mapped[str] = _id("use")
    provider: Mapped[str] = mapped_column(String(64), index=True)
    model: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    category: Mapped[str] = mapped_column(String(48))
    request_type: Mapped[str] = mapped_column(String(64))
    request_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    timestamp: Mapped[datetime] = _ts()
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    billing_units: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"))
    configured_unit_price: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)
    calculated_cost: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)  # NULL => unknown, never 0
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    cost_status: Mapped[str] = mapped_column(String(24))
    pricing_version: Mapped[str] = mapped_column(String(32))
    optional: Mapped[bool] = mapped_column(Boolean, default=False)


class SystemCost(Base):
    __tablename__ = "system_costs"
    __table_args__ = (UniqueConstraint("cost_date", "category", "provider"),)
    cost_id: Mapped[str] = _id("sc")
    cost_date: Mapped[date] = mapped_column(Date)
    category: Mapped[str] = mapped_column(String(48))
    provider: Mapped[str] = mapped_column(String(64))
    amount: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    cost_status: Mapped[str] = mapped_column(String(24))
    note: Mapped[str] = mapped_column(String(300), default="")


# ---------------------------------------------------------------- operations
class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    worker_type: Mapped[str] = mapped_column(String(48))
    queues: Mapped[list] = mapped_column(JSON, default=list)
    hostname: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(24))
    current_job: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime] = _ts()
    last_heartbeat: Mapped[datetime] = _ts()


class ScheduledJob(Base):
    __tablename__ = "scheduled_jobs"
    __table_args__ = (Index("ix_jobs_claim", "queue", "status", "priority", "run_after"),)
    job_id: Mapped[str] = _id("job")
    queue: Mapped[str] = mapped_column(String(32))
    job_type: Mapped[str] = mapped_column(String(64))
    priority: Mapped[int] = mapped_column(Integer, default=50)  # lower = more urgent
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    run_after: Mapped[datetime] = _ts()
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    locked_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts()
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class TaskLock(Base):
    __tablename__ = "task_locks"
    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    owner: Mapped[str] = mapped_column(String(128))
    fencing_token: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SystemIncident(Base):
    __tablename__ = "system_incidents"
    incident_id: Mapped[str] = _id("inc")
    dedupe_key: Mapped[str] = mapped_column(String(200), index=True)
    severity: Mapped[str] = mapped_column(String(16))
    component: Mapped[str] = mapped_column(String(64))
    detected_at: Mapped[datetime] = _ts()
    description: Mapped[str] = mapped_column(Text)
    affected_entities: Mapped[list] = mapped_column(JSON, default=list)
    recovery_actions: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="OPEN")
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkflowTransition(Base):
    __tablename__ = "workflow_transitions"
    transition_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[str] = mapped_column(String(64), index=True)
    from_state: Mapped[Optional[str]] = mapped_column(String(48), nullable=True)
    to_state: Mapped[str] = mapped_column(String(48))
    correlation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    at: Mapped[datetime] = _ts()


class AuditEvent(Base):
    """Append-only, hash-chained audit log (tamper-evident within the DB; see SECURITY.md)."""
    __tablename__ = "audit_events"
    audit_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = _ts()
    component: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64), index=True)
    entity_type: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[str] = mapped_column(String(64), index=True)
    correlation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    previous_state: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    new_state: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    policy_version_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    evidence: Mapped[list] = mapped_column(JSON, default=list)
    success: Mapped[bool] = mapped_column(Boolean, default=True)
    reason_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    event_id: Mapped[str] = _id("obx")
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    schema_version: Mapped[str] = mapped_column(String(8), default="1.0")
    correlation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    causation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    entity_id: Mapped[str] = mapped_column(String(64))
    created_at_utc: Mapped[datetime] = _ts()
    producer: Mapped[str] = mapped_column(String(64))
    processing_status: Mapped[str] = mapped_column(String(16), default="PENDING", index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


ALL_TABLES: list[Any] = list(Base.metadata.tables)
