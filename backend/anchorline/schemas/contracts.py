"""Validated data contracts exchanged between engines (spec sections 8, 10-16).

Every stage validates its input against these schemas before processing; AI outputs
are parsed into them and anything that fails validation is treated as a failed agent run.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

Uncertainty = Literal["LOW", "MEDIUM", "HIGH"]
EventType = Literal[
    "EARNINGS", "GUIDANCE_CHANGE", "REGULATORY", "CORPORATE_TRANSACTION", "PRODUCT_ANNOUNCEMENT",
    "BUSINESS_CONTRACT", "MANAGEMENT_CHANGE", "LEGAL", "MACRO", "OTHER",
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class WorkflowEvent(Strict):
    event_id: str
    event_type: str
    schema_version: str = "1.0"
    correlation_id: Optional[str]
    causation_id: Optional[str]
    entity_id: str
    created_at_utc: datetime
    producer: str
    processing_status: str
    attempt_count: int = 0
    payload: dict


class RawNewsArticle(Strict):
    """Output of the collection engine (spec 10 'Required output')."""
    provider: str
    provider_article_id: Optional[str] = None
    publisher_domain: str
    publisher_name: str
    canonical_url: str
    headline: str = Field(min_length=1)
    extracted_content: str = ""
    author: Optional[str] = None
    publication_time: Optional[datetime]
    updated_time: Optional[datetime] = None
    collection_time: datetime
    content_hash: str
    extraction_status: Literal["OK", "PARTIAL", "EMPTY", "FAILED", "ACCESS_DENIED", "API_SUMMARY_ONLY"]
    extraction_quality: Decimal = Field(ge=0, le=1)
    candidate_tickers: list[str] = Field(default_factory=list)
    provider_metadata: dict = Field(default_factory=dict)
    is_simulated: bool = False


class EvidenceRef(Strict):
    evidence_id: str
    quote: Optional[str] = None


class Fact(Strict):
    statement: str
    evidence_ids: list[str] = Field(min_length=1)
    quote: Optional[str] = None


class NumericalClaim(Strict):
    statement: str
    value: str
    evidence_ids: list[str] = Field(min_length=1)
    quote: str


class FactExtraction(Strict):
    verified_facts: list[Fact]
    unverified_claims: list[str] = Field(default_factory=list)
    numerical_claims: list[NumericalClaim] = Field(default_factory=list)
    company_entities: list[str] = Field(default_factory=list)
    event_timestamp: Optional[datetime] = None
    event_type: EventType
    direct_evidence: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)


class EnrichedFinancialEvent(Strict):
    snapshot_version: str
    event_id: str
    event_type: str
    title: str
    verified_facts: list[Fact]
    evidence_ids: list[str]
    evidence: list[dict]  # [{evidence_id, url, publisher, published_at, excerpt}]
    ticker: str
    ticker_validation: dict
    market_snapshot_id: Optional[str]
    market_snapshot: dict
    historical_context: dict
    fundamentals: dict
    market_context: dict
    liquidity_context: dict
    learning_context: dict = Field(default_factory=dict)
    missing_data: list[str]
    enrichment_timestamp: datetime
    data_quality_status: Literal["COMPLETE", "PARTIAL", "INSUFFICIENT"]


class ResearchAnalysis(Strict):
    event_summary: str
    verified_facts: list[Fact]
    affected_entities: list[str]
    material_claims: list[str]
    evidence_ids: list[str] = Field(min_length=1)
    uncertainties: list[str]
    missing_information: list[str]


class FinancialAnalysis(Strict):
    financial_significance: Literal["HIGH", "MEDIUM", "LOW", "NOT_MATERIAL"]
    expected_business_impact: str
    supporting_evidence: list[str] = Field(min_length=1)
    assumptions: list[str]
    contradictory_evidence: list[str]
    missing_data: list[str]
    uncertainty_level: Uncertainty
    short_term_vs_long_term: str = ""


class MarketAnalysis(Strict):
    observed_price_reaction: str
    market_context: str
    liquidity_assessment: Literal["ADEQUATE", "LIMITED", "INSUFFICIENT_DATA"]
    possible_pricing_in: Literal["LIKELY", "PARTIAL", "UNLIKELY", "UNKNOWN"]
    directional_hypothesis: Literal["UP", "DOWN", "NEUTRAL", "UNCLEAR"]
    evidence_ids: list[str]
    uncertainty_level: Uncertainty


class RiskObservations(Strict):
    downside_risks: list[str]
    conflicting_information: list[str]
    execution_limitations: list[str]
    uncertainties: list[str]
    challenged_assumptions: list[str]
    thesis_invalidation_conditions: list[str] = Field(min_length=1)
    risk_level: Uncertainty


class DecisionProposalModel(Strict):
    event_id: str
    ticker: str
    proposed_action: Literal["OPEN_LONG_CANDIDATE", "HOLD_EXISTING", "CLOSE_EXISTING", "MONITOR", "SKIP"]
    event_summary: str
    decision_rationale: str = Field(min_length=20)
    supporting_evidence_ids: list[str]
    contradictory_evidence_ids: list[str] = Field(default_factory=list)
    material_claims: list[Fact] = Field(default_factory=list)
    directional_hypothesis: Literal["UP", "DOWN", "NEUTRAL", "UNCLEAR"]
    proposed_holding_period_sessions: int = Field(ge=1, le=3)
    thesis_invalidation_conditions: list[str]
    uncertainty_level: Uncertainty
    missing_data: list[str]
    suggested_position_size_pct: Decimal = Field(ge=0, le=100)  # advisory only
    rubric_inputs: dict = Field(default_factory=dict)  # 0-100 qualitative sub-scores (validated later)
    citations_urls: list[str] = Field(default_factory=list)

    @field_validator("ticker")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper()


class CriticReviewModel(Strict):
    verdict: Literal["PASS", "REVISE", "REJECT", "INSUFFICIENT_EVIDENCE"]
    material_issues: list[str]
    unsupported_claims: list[str]
    evidence_conflicts: list[str]
    missing_information: list[str]
    suggested_corrections: list[str]
    review_summary: str


class ThesisCheck(Strict):
    status: Literal["THESIS_VALID", "THESIS_WEAKENED", "THESIS_INVALIDATED", "INSUFFICIENT_NEW_EVIDENCE"]
    evidence_ids: list[str]
    explanation: str


class EmailIntent(Strict):
    intent: Literal["POLICY_CHANGE", "INFORMATION_REQUEST", "CLARIFICATION", "UNRELATED", "AMBIGUOUS", "SUSPICIOUS"]
    commands: list[dict] = Field(default_factory=list)
    ambiguous_elements: list[str] = Field(default_factory=list)


class RiskDecisionModel(Strict):
    approved: bool
    approved_quantity: Decimal
    approved_notional: Decimal
    policy_version: str
    account_snapshot_id: Optional[str]
    exposure_before: Decimal
    exposure_after: Decimal
    cash_before: Decimal
    projected_cash_after: Decimal
    check_results: list[dict]
    rejection_codes: list[str]
    validation_timestamp: datetime
    approval_expiry: Optional[datetime]
