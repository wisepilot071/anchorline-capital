"""Versioned policy registry (spec 24 layers 6-9, 17 layer 1).

Operational policy values live in ``policy_versions``. Every candidate policy is checked
against the permanent constraints; a policy may tighten them but never loosen them.
Exactly one version is active at a time (unique ``is_active``).
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from anchorline.core.config import PERMANENT, get_settings
from anchorline.core.util import D, utcnow
from anchorline.database.audit import audit, emit
from anchorline.database.models import PolicyChange, PolicyVersion

POLICY_FIELDS = {
    "max_stock_exposure_pct": Decimal,
    "entry_target_exposure_pct": Decimal,
    "min_cash_reserve_usd": Decimal,
    "max_holding_sessions": int,
    "new_positions_enabled": bool,
    "restricted_tickers": list,
    "restricted_sectors": list,
    "requested_closures": list,
    "paper_trading_only": bool,
    "verified_news_required": bool,
    "audit_logging_enabled": bool,
    "deterministic_risk_checks": bool,
}


class PolicyViolation(ValueError):
    def __init__(self, codes: list[str]):
        super().__init__("; ".join(codes))
        self.codes = codes


def default_policy_values() -> dict:
    s = get_settings()
    return {
        "max_stock_exposure_pct": str(s.MAX_STOCK_EXPOSURE_PERCENT),
        "entry_target_exposure_pct": str(s.ENTRY_TARGET_EXPOSURE_PERCENT),
        "min_cash_reserve_usd": str(s.MIN_CASH_RESERVE_USD),
        "max_holding_sessions": s.MAX_HOLDING_TRADING_SESSIONS,
        "new_positions_enabled": True,
        "restricted_tickers": [],
        "restricted_sectors": [],
        "requested_closures": [],
        "paper_trading_only": True,
        "verified_news_required": True,
        "audit_logging_enabled": True,
        "deterministic_risk_checks": True,
    }


def validate_against_permanent(values: dict) -> list[str]:
    """Return violation codes; empty list means the policy respects every permanent boundary."""
    v: list[str] = []
    unknown = set(values) - set(POLICY_FIELDS)
    if unknown:
        v.append("UNKNOWN_POLICY_FIELDS:" + ",".join(sorted(unknown)))
    if values.get("paper_trading_only") is not True:
        v.append("PERMANENT_LIVE_TRADING_FORBIDDEN")
    if values.get("verified_news_required") is not True:
        v.append("PERMANENT_VERIFIED_NEWS_REQUIRED")
    if values.get("audit_logging_enabled") is not True:
        v.append("PERMANENT_AUDIT_REQUIRED")
    if values.get("deterministic_risk_checks") is not True:
        v.append("PERMANENT_RISK_CHECKS_REQUIRED")
    try:
        exp = D(values["max_stock_exposure_pct"])
        if exp > PERMANENT.max_stock_exposure_fraction * 100:
            v.append("PERMANENT_EXPOSURE_ABOVE_10PCT")
        if exp <= 0:
            v.append("EXPOSURE_MUST_BE_POSITIVE")
        tgt = D(values["entry_target_exposure_pct"])
        if tgt > exp or tgt <= 0:
            v.append("ENTRY_TARGET_INVALID")
    except (KeyError, ValueError):
        v.append("EXPOSURE_INVALID")
    try:
        if D(values["min_cash_reserve_usd"]) < 0:
            v.append("PERMANENT_CASH_MUST_REMAIN_POSITIVE")
    except (KeyError, ValueError):
        v.append("CASH_RESERVE_INVALID")
    hs = values.get("max_holding_sessions")
    if not isinstance(hs, int) or isinstance(hs, bool) or not (1 <= hs <= PERMANENT.max_holding_trading_sessions):
        v.append("PERMANENT_HOLDING_ABOVE_3_SESSIONS")
    return v


def get_active_policy(s: Session) -> PolicyVersion:
    pv = s.execute(select(PolicyVersion).where(PolicyVersion.is_active.is_(True))).scalar_one_or_none()
    if pv is None:
        pv = _bootstrap(s)
    return pv


def _bootstrap(s: Session) -> PolicyVersion:
    values = default_policy_values()
    errs = validate_against_permanent(values)
    if errs:
        raise PolicyViolation(errs)
    pv = PolicyVersion(version_number=1, values=values, is_active=True)
    s.add(pv)
    s.flush()
    audit(s, component="policy_registry", action="POLICY_BOOTSTRAPPED", entity_type="POLICY",
          entity_id=pv.policy_version_id, new_state="ACTIVE", policy_version_id=pv.policy_version_id,
          details={"values": values})
    return pv


def apply_policy_change(
    s: Session, new_values: dict, *, originating_email_id: str | None = None, command_id: str | None = None,
    expected_active_version_id: str | None = None,
) -> tuple[PolicyVersion, PolicyChange]:
    """Atomically supersede the active policy. Raises PolicyViolation if any permanent rule breaks."""
    current = get_active_policy(s)
    if expected_active_version_id and current.policy_version_id != expected_active_version_id:
        raise PolicyViolation(["POLICY_VERSION_CONFLICT"])
    merged = dict(current.values)
    merged.update(new_values)
    errs = validate_against_permanent(merged)
    changed = sorted(k for k in new_values if current.values.get(k) != merged.get(k))
    if errs:
        pc = PolicyChange(previous_version_id=current.policy_version_id, originating_email_id=originating_email_id,
                          command_id=command_id, changed_fields=changed,
                          previous_values={k: current.values.get(k) for k in changed},
                          new_values={k: merged.get(k) for k in changed},
                          validation_results={"violations": errs}, application_status="REJECTED")
        s.add(pc)
        audit(s, component="policy_registry", action="POLICY_CHANGE_REJECTED", entity_type="POLICY",
              entity_id=current.policy_version_id, success=False, reason_code=errs[0], details={"violations": errs})
        s.flush()
        raise PolicyViolation(errs)
    next_number = (s.execute(select(func.max(PolicyVersion.version_number))).scalar() or 0) + 1
    current.is_active = None
    s.flush()
    pv = PolicyVersion(version_number=next_number, previous_version_id=current.policy_version_id, values=merged,
                       is_active=True, effective_at=utcnow(), originating_email_id=originating_email_id)
    s.add(pv)
    s.flush()
    pc = PolicyChange(policy_version_id=pv.policy_version_id, previous_version_id=current.policy_version_id,
                      originating_email_id=originating_email_id, command_id=command_id, changed_fields=changed,
                      previous_values={k: current.values.get(k) for k in changed},
                      new_values={k: merged.get(k) for k in changed},
                      validation_results={"violations": [], "permanent_constraints": "RESPECTED"},
                      application_status="APPLIED")
    s.add(pc)
    audit(s, component="policy_registry", action="POLICY_VERSION_ACTIVATED", entity_type="POLICY",
          entity_id=pv.policy_version_id, previous_state=current.policy_version_id, new_state="ACTIVE",
          policy_version_id=pv.policy_version_id, details={"changed": changed, "new_values": merged})
    emit(s, event_type="POLICY_ACTIVATED", entity_id=pv.policy_version_id, producer="policy_registry",
         payload={"previous": current.policy_version_id, "changed_fields": changed})
    s.flush()
    return pv, pc


def exposure_limit_fraction(values: dict) -> Decimal:
    return min(D(values["max_stock_exposure_pct"]) / 100, PERMANENT.max_stock_exposure_fraction)


def entry_target_fraction(values: dict) -> Decimal:
    return min(D(values["entry_target_exposure_pct"]) / 100, exposure_limit_fraction(values))
