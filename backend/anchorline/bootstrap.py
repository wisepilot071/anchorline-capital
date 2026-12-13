"""Startup: database, environment marker, seeds (roles, users, 14 families, sources, policy, calendar)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.core.config import Settings, get_settings
from anchorline.core.context import assert_environment
from anchorline.core.security import hash_password
from anchorline.database.base import Base, SessionLocal, get_engine, init_engine
from anchorline.database.models import Family, Role, User
from anchorline.domain.policy import get_active_policy
from anchorline.engines.collection.collector import seed_sources
from anchorline.engines.reporting.metrics import ensure_families

ROLES = {
    "INVESTMENT_HEAD": "Karthik: full operational dashboard, read-only controls (no manual trading).",
    "FAMILY_VIEWER": "A family member: sees only their own 1/14 simulated allocation.",
    "EXECUTIVE_VIEWER": "Mr Anand: executive summary.",
    "SYSTEM_WORKER": "Internal service identity; cannot log in to dashboards.",
}


def init_database(settings: Settings | None = None, create_tables: bool = True):
    settings = settings or get_settings()
    init_engine(settings.DATABASE_URL)
    if create_tables:
        Base.metadata.create_all(get_engine())
    return get_engine()


def seed(s: Session, settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    assert_environment(s, settings.RUN_MODE)
    for name, desc in ROLES.items():
        if s.get(Role, name) is None:
            s.add(Role(name=name, description=desc))
    s.flush()
    fams = ensure_families(s)
    created = []

    def user(username: str, password: str, role: str, family_id: str | None = None):
        if not password:
            return
        if s.execute(select(User).where(User.username == username)).scalar_one_or_none() is None:
            s.add(User(username=username, password_hash=hash_password(password), role=role, family_id=family_id))
            created.append(username)

    user("karthik", settings.INVESTMENT_HEAD_PASSWORD, "INVESTMENT_HEAD")
    user("anand", settings.EXECUTIVE_PASSWORD, "EXECUTIVE_VIEWER")
    for f in fams:
        user(f"family{f.code[1:]}", settings.FAMILY_VIEWER_PASSWORD, "FAMILY_VIEWER", f.family_id)
    seed_sources(s, settings.RUN_MODE)
    get_active_policy(s)
    s.commit()
    return {"users_created": created, "families": len(fams)}


def startup(settings: Settings | None = None, ctx=None) -> dict:
    settings = settings or get_settings()
    init_database(settings)
    s = SessionLocal()
    try:
        out = seed(s, settings)
        if ctx is not None:
            from anchorline.scheduler.calendar import refresh_calendar
            out["calendar"] = refresh_calendar(s, ctx)
            s.commit()
        return out
    finally:
        s.close()


if __name__ == "__main__":  # pragma: no cover - deployment step: `alembic upgrade head && python -m anchorline.bootstrap`
    result = startup(get_settings())
    print(f"seeded: families={result['families']} users_created={len(result['users_created'])}")
