"""Engine / session factory. PostgreSQL in deployment; SQLite for local tests & simulation."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import JSON, Numeric, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

MONEY = Numeric(20, 6)
QTY = Numeric(20, 6)


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON}


_engine = None
_SessionLocal: sessionmaker | None = None


def init_engine(url: str, echo: bool = False):
    global _engine, _SessionLocal
    kwargs: dict = {"echo": echo, "future": True, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    _engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):

        @event.listens_for(_engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _):  # pragma: no cover - driver hook
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, autoflush=True)
    return _engine


def get_engine():
    if _engine is None:
        from anchorline.core.config import get_settings

        init_engine(get_settings().DATABASE_URL)
    return _engine


def SessionLocal() -> Session:
    if _SessionLocal is None:
        get_engine()
    assert _SessionLocal is not None
    return _SessionLocal()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transaction boundary: commit on success, roll back on any exception."""
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def is_postgres() -> bool:
    return get_engine().dialect.name == "postgresql"


def research_checkpoint(s: Session, *, local_only: bool = False) -> None:
    """Yield SQLite's single writer between resumable paper research units."""
    local = s.get_bind().dialect.name == "sqlite"
    if local or not local_only:
        s.commit()
    if local:
        # sqlite3 busy handlers poll at up to 100 ms intervals. Give a waiting
        # exit or heartbeat a turn before research starts another transaction.
        import time
        time.sleep(0.15)
