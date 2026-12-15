"""Audit log, transactional outbox and persisted state transitions.

All three are written inside the caller's transaction, so a state change and its
audit/outbox record commit (or roll back) atomically.
"""
from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.core.util import ensure_utc, sha256_text, utcnow
from anchorline.database.models import AuditEvent, OutboxEvent, WorkflowTransition
from anchorline.domain.states import check_transition

GENESIS = "0" * 64


def _jsonable(obj):
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_jsonable(v) for v in obj]
    return obj


def jsonable(obj):
    return _jsonable(obj)


def _canonical(e: AuditEvent) -> str:
    return json.dumps(
        {
            "component": e.component, "action": e.action, "entity_type": e.entity_type,
            "entity_id": e.entity_id, "correlation_id": e.correlation_id,
            "previous_state": e.previous_state, "new_state": e.new_state,
            "policy_version_id": e.policy_version_id, "evidence": e.evidence,
            "success": e.success, "reason_code": e.reason_code, "details": e.details,
            "timestamp": ensure_utc(e.timestamp).isoformat() if e.timestamp else None,
        },
        sort_keys=True, separators=(",", ":"), default=str,
    )


def audit(
    s: Session, *, component: str, action: str, entity_type: str, entity_id: str,
    correlation_id: str | None = None, previous_state: str | None = None, new_state: str | None = None,
    policy_version_id: str | None = None, evidence: list | None = None, success: bool = True,
    reason_code: str | None = None, details: dict | None = None,
) -> AuditEvent:
    if s.get_bind().dialect.name == "postgresql":
        from sqlalchemy import text
        s.execute(text("SELECT pg_advisory_xact_lock(728194)"))
    last = s.execute(select(AuditEvent.hash).order_by(AuditEvent.audit_id.desc()).limit(1)).scalar()
    ev = AuditEvent(
        timestamp=utcnow().replace(microsecond=0), component=component, action=action,
        entity_type=entity_type, entity_id=entity_id, correlation_id=correlation_id,
        previous_state=previous_state, new_state=new_state, policy_version_id=policy_version_id,
        evidence=_jsonable(evidence or []), success=success, reason_code=reason_code,
        details=_jsonable(details or {}), prev_hash=last or GENESIS, hash="",
    )
    ev.hash = sha256_text(ev.prev_hash + _canonical(ev))
    s.add(ev)
    s.flush()
    return ev


def verify_audit_chain(s: Session) -> tuple[bool, int | None]:
    """Recompute the hash chain. Returns (ok, first_broken_audit_id)."""
    prev = GENESIS
    for ev in s.execute(select(AuditEvent).order_by(AuditEvent.audit_id)).scalars():
        if ev.prev_hash != prev or sha256_text(ev.prev_hash + _canonical(ev)) != ev.hash:
            return False, ev.audit_id
        prev = ev.hash
    return True, None


def emit(
    s: Session, *, event_type: str, entity_id: str, producer: str, payload: dict | None = None,
    correlation_id: str | None = None, causation_id: str | None = None,
) -> OutboxEvent:
    ob = OutboxEvent(
        event_type=event_type, entity_id=entity_id, producer=producer, payload=_jsonable(payload or {}),
        correlation_id=correlation_id, causation_id=causation_id,
    )
    s.add(ob)
    s.flush()
    return ob


def transition(
    s: Session, entity, *, attr: str, new_state: str, table: dict[str, set[str]], entity_type: str,
    entity_id: str, component: str, correlation_id: str | None = None, reason: str | None = None,
    policy_version_id: str | None = None,
) -> None:
    current = getattr(entity, attr)
    check_transition(table, current, new_state, entity_type)
    setattr(entity, attr, new_state)
    if hasattr(entity, "updated_at"):
        entity.updated_at = utcnow()
    s.add(WorkflowTransition(entity_type=entity_type, entity_id=entity_id, from_state=current,
                             to_state=new_state, correlation_id=correlation_id, reason=reason))
    audit(s, component=component, action=f"{entity_type}_STATE_CHANGE", entity_type=entity_type,
          entity_id=entity_id, correlation_id=correlation_id, previous_state=current, new_state=new_state,
          policy_version_id=policy_version_id, reason_code=reason)
