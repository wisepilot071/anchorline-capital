"""Small shared helpers: ids, time, money."""
from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
NY = ZoneInfo("America/New_York")


def new_id(prefix: str = "") -> str:
    u = str(uuid.uuid4())
    return f"{prefix}_{u}" if prefix else u


_CLOCK_OVERRIDE = None


def set_clock(fn) -> None:
    """Simulation only: route every system timestamp through the simulated clock so that
    records, audit events and reports are consistent with simulated time. Paper mode never sets it."""
    global _CLOCK_OVERRIDE
    _CLOCK_OVERRIDE = fn


def utcnow() -> datetime:
    if _CLOCK_OVERRIDE is not None:
        return _CLOCK_OVERRIDE()
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime | None) -> datetime | None:
    """SQLite drops tzinfo; treat naive datetimes as UTC (all storage is UTC)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def display_times(dt: datetime | None) -> dict | None:
    dt = ensure_utc(dt)
    if dt is None:
        return None
    return {
        "utc": dt.isoformat(),
        "ist": dt.astimezone(IST).strftime("%d %b %Y %H:%M IST"),
        "new_york": dt.astimezone(NY).strftime("%d %b %Y %H:%M ET"),
    }


def D(value) -> Decimal:
    """Strict Decimal conversion; never goes through binary float formatting surprises."""
    if isinstance(value, Decimal):
        return value
    if value is None:
        raise ValueError("cannot convert None to Decimal")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"invalid decimal value {value!r}") from exc


def money(value) -> Decimal:
    return D(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def floor_shares(value: Decimal) -> int:
    return int(D(value).to_integral_value(rounding=ROUND_DOWN))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^a-z0-9 ]+")


def normalize_headline(h: str) -> str:
    h = h.lower()
    h = _PUNCT.sub(" ", h)
    return _WS.sub(" ", h).strip()


def normalize_body(text: str) -> str:
    return _WS.sub(" ", text or "").strip()
