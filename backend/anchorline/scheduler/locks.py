"""Expiring distributed locks with ownership verification and fencing tokens (scheduler layer 3).

Backed by the ``task_locks`` table so it works identically on PostgreSQL and SQLite. Each
acquire/verify/release runs in its own short transaction. A worker that has lost ownership
(lease expired and taken over) fails ``verify`` and must not submit orders.
"""
from __future__ import annotations

import socket
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.exc import IntegrityError

from anchorline.core.util import utcnow
from anchorline.database.base import SessionLocal
from anchorline.database.models import TaskLock

ACCOUNT_EXECUTION_LOCK = "account_execution"


class LockNotAcquired(RuntimeError):
    pass


class LockLost(RuntimeError):
    pass


def make_owner(label: str = "") -> str:
    return f"{socket.gethostname()}:{threading.get_ident()}:{label}:{uuid.uuid4().hex[:8]}"


def try_acquire(name: str, owner: str, ttl_seconds: int = 60) -> int | None:
    """Return the fencing token if acquired, else None."""
    now = utcnow()
    exp = now + timedelta(seconds=ttl_seconds)
    s = SessionLocal()
    try:
        try:
            s.add(TaskLock(name=name, owner=owner, expires_at=exp, fencing_token=1))
            s.commit()
            return 1
        except IntegrityError:
            s.rollback()
        res = s.execute(update(TaskLock).where(and_(TaskLock.name == name,
                                                    or_(TaskLock.expires_at < now, TaskLock.owner == owner)))
                        .values(owner=owner, expires_at=exp, fencing_token=TaskLock.fencing_token + 1))
        s.commit()
        if res.rowcount == 1:
            return s.execute(select(TaskLock.fencing_token).where(TaskLock.name == name)).scalar()
        return None
    finally:
        s.close()


def verify(name: str, owner: str, token: int | None = None) -> bool:
    s = SessionLocal()
    try:
        row = s.get(TaskLock, name)
        if row is None or row.owner != owner:
            return False
        from anchorline.core.util import ensure_utc

        if ensure_utc(row.expires_at) < utcnow():
            return False
        return token is None or row.fencing_token == token
    finally:
        s.close()


def release(name: str, owner: str) -> None:
    s = SessionLocal()
    try:
        # keep the row so fencing tokens stay strictly increasing across holders
        s.execute(update(TaskLock).where(TaskLock.name == name, TaskLock.owner == owner)
                  .values(owner="", expires_at=utcnow() - timedelta(seconds=1)))
        s.commit()
    finally:
        s.close()


@contextmanager
def held_lock(name: str, owner: str | None = None, ttl_seconds: int = 60, wait_seconds: float = 10.0):
    owner = owner or make_owner(name)
    deadline = time.monotonic() + wait_seconds
    token = try_acquire(name, owner, ttl_seconds)
    while token is None and time.monotonic() < deadline:
        time.sleep(0.05)
        token = try_acquire(name, owner, ttl_seconds)
    if token is None:
        raise LockNotAcquired(name)
    try:
        yield owner, token
    finally:
        release(name, owner)
