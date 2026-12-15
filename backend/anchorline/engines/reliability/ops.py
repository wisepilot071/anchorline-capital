"""Operational reliability: provider health persistence, incidents, emergency safe mode, costs."""
from __future__ import annotations

import json
import os
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from anchorline.core.util import D, NY, utcnow
from anchorline.database.audit import audit
from anchorline.database.models import ApiUsage, ProviderHealth, SystemCost, SystemIncident, SystemMeta

# ------------------------------------------------------------------ provider health


def persist_provider_health(s: Session, ctx, run_checks: bool = False) -> list[ProviderHealth]:
    rows = []
    for p in ctx.providers():
        st = p.health_check() if run_checks else p.status
        row = s.get(ProviderHealth, p.name) or ProviderHealth(provider=p.name, kind=p.kind, mode=p.mode, status="UNKNOWN")
        row.kind, row.mode = p.kind, p.mode
        row.status = st.status if st.status != "UNKNOWN" else ("AWAITING_CREDENTIALS" if st.missing_credentials else "UNKNOWN")
        row.auth_status = st.auth_status
        row.last_success_at, row.last_error_at = st.last_success_at, st.last_error_at
        row.last_error_class, row.last_error_message = st.last_error_class, st.last_error_message
        row.latency_ms, row.rate_limit_remaining, row.usage_count = st.latency_ms, st.rate_limit_remaining, st.usage_count
        row.data_freshness_at, row.circuit_state = st.data_freshness_at, p.breaker.state
        row.connection_verified = st.connection_verified
        row.updated_at = utcnow()
        s.merge(row)
        rows.append(row)
    s.flush()
    return rows


# ------------------------------------------------------------------ incidents


def raise_incident(s: Session, *, severity: str, component: str, description: str, dedupe_key: str,
                   affected: list | None = None, recovery: list | None = None) -> SystemIncident:
    inc = s.execute(select(SystemIncident).where(SystemIncident.dedupe_key == dedupe_key,
                                                 SystemIncident.status == "OPEN")).scalar_one_or_none()
    if inc:
        inc.recovery_actions = list(inc.recovery_actions or []) + (recovery or [])
        return inc
    inc = SystemIncident(dedupe_key=dedupe_key, severity=severity, component=component, description=description,
                         affected_entities=affected or [], recovery_actions=recovery or [])
    s.add(inc)
    s.flush()
    audit(s, component=component, action="INCIDENT_RAISED", entity_type="INCIDENT", entity_id=inc.incident_id,
          new_state="OPEN", success=False, reason_code=dedupe_key[:64], details={"severity": severity, "description": description})
    return inc


def resolve_incident(s: Session, dedupe_key: str, note: str) -> None:
    for inc in s.execute(select(SystemIncident).where(SystemIncident.dedupe_key == dedupe_key,
                                                      SystemIncident.status == "OPEN")).scalars():
        inc.status, inc.resolved_at = "RESOLVED", utcnow()
        inc.recovery_actions = list(inc.recovery_actions or []) + [note]
        audit(s, component=inc.component, action="INCIDENT_RESOLVED", entity_type="INCIDENT",
              entity_id=inc.incident_id, previous_state="OPEN", new_state="RESOLVED", details={"note": note})


# ------------------------------------------------------------------ safe mode
SAFE_MODE_ACTIONS = ["BLOCK_NEW_ENTRIES", "PRESERVE_EXISTING_POSITION_MONITORING",
                     "CONTINUE_PERMITTED_MANDATORY_EXITS", "RECORD_INCIDENT", "ATTEMPT_SAFE_RECOVERY"]


def _meta(s: Session, key: str) -> SystemMeta | None:
    return s.get(SystemMeta, key)


def get_meta(s: Session, key: str, default=None):
    m = _meta(s, key)
    return json.loads(m.value) if m else default


def set_meta(s: Session, key: str, value) -> None:
    m = _meta(s, key)
    if m is None:
        s.add(SystemMeta(key=key, value=json.dumps(value, default=str)))
    else:
        m.value, m.updated_at = json.dumps(value, default=str), utcnow()
    s.flush()


def safe_mode(s: Session) -> dict:
    return get_meta(s, "safe_mode", {"active": False, "reasons": {}})


def enter_safe_mode(s: Session, reason_key: str, description: str) -> None:
    sm = safe_mode(s)
    if reason_key not in sm["reasons"]:
        sm["reasons"][reason_key] = {"description": description, "since": utcnow().isoformat()}
        sm["active"] = True
        sm["actions"] = SAFE_MODE_ACTIONS
        set_meta(s, "safe_mode", sm)
        raise_incident(s, severity="HIGH", component="safe_mode", description=description,
                       dedupe_key=f"safe_mode:{reason_key}", recovery=["new entries blocked; mandatory exits continue"])
        audit(s, component="safe_mode", action="SAFE_MODE_ENTERED", entity_type="SYSTEM", entity_id="safe_mode",
              new_state="ACTIVE", reason_code=reason_key, details={"description": description})


def clear_safe_mode_reason(s: Session, reason_key: str) -> None:
    sm = safe_mode(s)
    if reason_key in sm["reasons"]:
        del sm["reasons"][reason_key]
        sm["active"] = bool(sm["reasons"])
        set_meta(s, "safe_mode", sm)
        resolve_incident(s, f"safe_mode:{reason_key}", "condition recovered")
        audit(s, component="safe_mode", action="SAFE_MODE_REASON_CLEARED", entity_type="SYSTEM",
              entity_id="safe_mode", new_state="ACTIVE" if sm["active"] else "INACTIVE", reason_code=reason_key)


# ------------------------------------------------------------------ costs
PRICING_VERSION = "pricing-2026-12-v1"
FREE_PROVIDERS = {
    "alpaca_paper_broker": "Alpaca paper trading is free",
    "alpaca_market_data": "Alpaca Basic (IEX) market data is free",
    "alpaca_news": "Alpaca news API included with Basic plan",
    "sec_edgar": "SEC EDGAR is free", "sec_company_facts": "SEC XBRL API is free",
    "gmail": "Gmail API has no per-request charge", "trafilatura_http": "local library",
}


def configured_llm_prices() -> dict:
    """Per-million-token prices must be configured explicitly (LLM_PRICING_JSON); never guessed.
    Example: {"claude-sonnet-5-5": {"input": "3.00", "output": "15.00"}}"""
    from dotenv import dotenv_values
    raw = os.environ.get("LLM_PRICING_JSON") or dotenv_values(".env").get("LLM_PRICING_JSON", "")
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {}


def record_usage(s: Session, *, provider: str, mode: str, category: str, request_type: str, model: str | None = None,
                 input_tokens: int = 0, output_tokens: int = 0, units: Decimal = Decimal("1"),
                 request_id: str | None = None, optional: bool = False) -> ApiUsage:
    price_cfg = configured_llm_prices().get(model or "", None) if category.endswith("llm") else None
    if mode == "SIMULATION":
        status, cost, unit_price = "FREE_TIER", Decimal("0"), Decimal("0")
    elif provider in FREE_PROVIDERS:
        status, cost, unit_price = "FREE_TIER", Decimal("0"), Decimal("0")
    elif price_cfg:
        cost = (D(price_cfg["input"]) * input_tokens + D(price_cfg["output"]) * output_tokens) / Decimal(1_000_000)
        status, unit_price = "ESTIMATED_COST", D(price_cfg["input"])
    else:
        status, cost, unit_price = "UNKNOWN_COST", None, None
    u = ApiUsage(provider=provider, model=model, category=category, request_type=request_type, request_id=request_id,
                 input_tokens=input_tokens, output_tokens=output_tokens, billing_units=units,
                 configured_unit_price=unit_price, calculated_cost=cost, cost_status=status,
                 pricing_version=PRICING_VERSION, optional=optional)
    s.add(u)
    s.flush()
    return u


def daily_cost(s: Session, day: date) -> dict:
    start = datetime.combine(day, time(0), NY)
    end = start + timedelta(days=1)
    rows = s.execute(select(ApiUsage).where(ApiUsage.timestamp >= start, ApiUsage.timestamp < end)).scalars().all()
    by_provider: dict[str, dict] = {}
    known, unknown_count = Decimal("0"), 0
    for r in rows:
        b = by_provider.setdefault(r.provider, {"requests": 0, "known_cost": Decimal("0"), "unknown_requests": 0,
                                                "statuses": set(), "input_tokens": 0, "output_tokens": 0})
        b["requests"] += 1
        b["input_tokens"] += r.input_tokens
        b["output_tokens"] += r.output_tokens
        b["statuses"].add(r.cost_status)
        if r.calculated_cost is None:
            b["unknown_requests"] += 1
            unknown_count += 1
        else:
            b["known_cost"] += r.calculated_cost
            known += r.calculated_cost
    infra = s.execute(select(SystemCost).where(SystemCost.cost_date == day)).scalars().all()
    for c in infra:
        if c.amount is None:
            unknown_count += 1
        else:
            known += c.amount
    for b in by_provider.values():
        b["statuses"] = sorted(b["statuses"])
    return {"date": day.isoformat(), "known_cost_usd": known, "unknown_cost_items": unknown_count,
            "total_is_complete": unknown_count == 0, "by_provider": by_provider,
            "infrastructure": [{"category": c.category, "provider": c.provider, "amount": c.amount,
                                "status": c.cost_status, "note": c.note} for c in infra]}


def ai_budget_exhausted(s: Session, ctx) -> bool:
    today = ctx.now().astimezone(NY).date()
    spent = daily_cost(s, today)["known_cost_usd"]
    return spent >= ctx.settings.DAILY_AI_BUDGET_USD


def ensure_infrastructure_cost_rows(s: Session, day: date) -> None:
    """Hosting allocation is unknown until configured (HOSTING_DAILY_COST_USD) — never shown as zero."""
    hosting = os.environ.get("HOSTING_DAILY_COST_USD")
    exists = s.execute(select(func.count()).select_from(SystemCost).where(
        SystemCost.cost_date == day, SystemCost.category == "hosting")).scalar()
    if not exists:
        s.add(SystemCost(cost_date=day, category="hosting", provider="infrastructure",
                         amount=D(hosting) if hosting else None,
                         cost_status="ESTIMATED_COST" if hosting else "UNKNOWN_COST",
                         note="configured allocation" if hosting else "set HOSTING_DAILY_COST_USD to estimate"))
        s.flush()
