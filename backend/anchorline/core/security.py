"""Password hashing (scrypt) and signed, expiring bearer tokens (HMAC-SHA256)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, digest_b64 = stored.split("$")
    except ValueError:
        return False
    salt = base64.b64decode(salt_b64)
    expected = base64.b64decode(digest_b64)
    actual = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(expected, actual)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def issue_token(secret: str, claims: dict, ttl_seconds: int = 8 * 3600) -> str:
    body = dict(claims, exp=int(time.time()) + ttl_seconds)
    payload = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True).encode())
    sig = _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{sig}"


def verify_token(secret: str, token: str) -> dict | None:
    try:
        payload, sig = token.split(".")
    except ValueError:
        return None
    expected = _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, sig):
        return None
    claims = json.loads(_unb64(payload))
    if claims.get("exp", 0) < time.time():
        return None
    return claims


# ------------------------------------------------------------------ secret redaction (defence in depth)
_SECRET_SETTINGS = ("APP_SECRET_KEY", "ALPACA_PAPER_API_KEY", "ALPACA_PAPER_API_SECRET", "PRIMARY_LLM_API_KEY",
                    "SCRAPINGBEE_API_KEY", "EMAIL_ACCESS_TOKEN", "EMAIL_CLIENT_ID",
                    "SECONDARY_LLM_API_KEY", "FIRECRAWL_API_KEY", "EMAIL_CLIENT_SECRET", "EMAIL_REFRESH_TOKEN",
                    "INVESTMENT_HEAD_PASSWORD", "EXECUTIVE_PASSWORD", "FAMILY_VIEWER_PASSWORD")
_PATTERNS = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:api[_-]?key|apikey|key|token|secret|password|access_token|refresh_token)=)[^&\s\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(postgres(?:ql)?(?:\+\w+)?://[^:/\s]+:)[^@\s]+@"), r"\1[REDACTED]@"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"), "[REDACTED]"),
]


def redact(text: object) -> str:
    """Remove configured secret values and credential-shaped substrings from any text that may be stored,
    displayed or printed (exception messages, provider errors, job errors, incidents)."""
    out = str(text)
    try:
        from anchorline.core.config import get_settings
        st = get_settings()
        for name in _SECRET_SETTINGS:
            v = getattr(st, name, "") or ""
            if len(v) >= 6:
                out = out.replace(v, "[REDACTED]")
    except Exception:  # noqa: BLE001 - redaction must never raise
        pass
    for rx, rep in _PATTERNS:
        out = rx.sub(rep, out)
    return out
