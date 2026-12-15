"""Gmail API email provider (OAuth2 refresh-token flow).

Inbound: polls messages newer than the persisted cursor (internalDate ms); the DB unique key
on provider_message_id prevents duplicate processing regardless of cursor overlap.
Outbound: each send carries a deterministic Message-ID derived from the idempotency key, so an
ambiguous send failure can be reconciled by searching ``rfc822msgid:`` before any retry.
"""
from __future__ import annotations

import base64
import hashlib
import re
import time
from datetime import datetime, timezone
from email.message import EmailMessage as MimeMessage
from email.utils import getaddresses, parseaddr

import httpx

from anchorline.core.resilience import ErrorClass, ProviderError
from anchorline.providers.base import EmailProvider, HttpProvider, InboundEmail, ProviderStatus

API = "https://gmail.googleapis.com/gmail/v1/users/me"


def parse_auth_results(header_values: list[str]) -> dict:
    """Parse Authentication-Results headers into {'spf': 'pass', 'dkim': 'pass', 'dmarc': 'pass', ...}."""
    out: dict = {"raw": header_values}
    for hv in header_values:
        for mech in ("spf", "dkim", "dmarc"):
            m = re.search(rf"\b{mech}=(\w+)", hv, re.I)
            if m and mech not in out:
                out[mech] = m.group(1).lower()
        m = re.search(r"header\.(?:i|d)=@?([\w.-]+)", hv, re.I)
        if m and "dkim_domain" not in out:
            out["dkim_domain"] = m.group(1).lower()
        m = re.search(r"header\.from=([\w.-]+)", hv, re.I)
        if m and "dmarc_from_domain" not in out:
            out["dmarc_from_domain"] = m.group(1).lower()
    return out


def _b64url_decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _plain_body(payload: dict) -> str:
    if payload.get("mimeType", "").startswith("text/plain") and payload.get("body", {}).get("data"):
        return _b64url_decode(payload["body"]["data"])
    for part in payload.get("parts", []) or []:
        txt = _plain_body(part)
        if txt:
            return txt
    if payload.get("mimeType", "").startswith("text/html") and payload.get("body", {}).get("data"):
        return re.sub(r"<[^>]+>", " ", _b64url_decode(payload["body"]["data"]))
    return ""


def deterministic_message_id(idempotency_key: str, domain: str) -> str:
    h = hashlib.sha256(idempotency_key.encode()).hexdigest()[:32]
    return f"<anchorline-{h}@{domain or 'anchorline.local'}>"


class GmailProvider(HttpProvider, EmailProvider):
    mode = "GENUINE"
    kind = "email"

    def __init__(self, address: str, client_id: str, client_secret: str, refresh_token: str,
                 client: httpx.Client | None = None):
        super().__init__("gmail", {"EMAIL_ADDRESS": address, "EMAIL_CLIENT_ID": client_id,
                                   "EMAIL_CLIENT_SECRET": client_secret, "EMAIL_REFRESH_TOKEN": refresh_token}, client)
        self.address, self.client_id, self.client_secret, self.refresh_token = address, client_id, client_secret, refresh_token
        self._token: str | None = None
        self._token_exp = 0.0

    def _access_token(self) -> str:
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        js = self._request("POST", "https://oauth2.googleapis.com/token", data={
            "client_id": self.client_id, "client_secret": self.client_secret,
            "refresh_token": self.refresh_token, "grant_type": "refresh_token"}).json()
        self._token = js["access_token"]
        self._token_exp = time.time() + int(js.get("expires_in", 3600))
        return self._token

    def _api(self, method: str, path: str, **kw) -> dict:
        r = self._request(method, f"{API}{path}", headers={"Authorization": f"Bearer {self._access_token()}"}, **kw)
        return r.json() if r.content else {}

    def fetch_new(self, cursor: str | None) -> tuple[list[InboundEmail], str | None]:
        after_ms = int(cursor) if cursor else int((time.time() - 3 * 86400) * 1000)
        from anchorline.core.config import PERMANENT
        q = f"in:inbox from:{PERMANENT.authorized_sender} after:{after_ms // 1000}"
        ids, token = [], None
        while True:
            params = {"q": q, "maxResults": 100}
            if token:
                params["pageToken"] = token
            js = self._api("GET", "/messages", params=params)
            ids += [m["id"] for m in js.get("messages", [])]
            token = js.get("nextPageToken")
            if not token:
                break
        out, max_ms = [], after_ms
        for mid in ids:
            m = self._api("GET", f"/messages/{mid}", params={"format": "full"})
            internal = int(m.get("internalDate", "0"))
            if internal < after_ms:
                continue
            headers = m.get("payload", {}).get("headers", [])
            hv = lambda n: [h["value"] for h in headers if h["name"].lower() == n.lower()]  # noqa: E731
            display, addr = parseaddr((hv("From") or [""])[0])
            to = ", ".join(a for _, a in getaddresses(hv("To")))
            out.append(InboundEmail(
                provider_message_id=m["id"], rfc_message_id=(hv("Message-ID") or [None])[0], thread_id=m.get("threadId"),
                sender_address=addr.lower(), sender_display=display, recipient=to, subject=(hv("Subject") or [""])[0],
                received_at=datetime.fromtimestamp(internal / 1000, tz=timezone.utc), body=_plain_body(m.get("payload", {})),
                auth_results=parse_auth_results([v for v in hv("Authentication-Results") if v.strip().lower().startswith("mx.google.com;")][:1]),
            ))
            max_ms = max(max_ms, internal)
        return out, str(max_ms)

    def _already_sent(self, message_id: str) -> str | None:
        js = self._api("GET", "/messages", params={"q": f"in:sent rfc822msgid:{message_id.strip('<>')}"})
        msgs = js.get("messages") or []
        return msgs[0]["id"] if msgs else None

    def send(self, to: str, subject: str, body: str, *, idempotency_key: str, in_reply_to: str | None = None) -> str:
        msg_id = deterministic_message_id(idempotency_key, self.address.split("@")[-1])
        existing = self._already_sent(msg_id)
        if existing:
            return existing
        mime = MimeMessage()
        mime["To"], mime["From"], mime["Subject"], mime["Message-ID"] = to, self.address, subject, msg_id
        if in_reply_to:
            mime["In-Reply-To"] = in_reply_to
            mime["References"] = in_reply_to
        mime.set_content(body)
        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
        try:
            return self._api("POST", "/messages/send", json={"raw": raw})["id"]
        except ProviderError as exc:
            if exc.error_class == ErrorClass.NETWORK_TIMEOUT:
                found = self._already_sent(msg_id)
                if found:
                    return found
            raise

    def health_check(self) -> ProviderStatus:
        try:
            self._api("GET", "/profile")
            self.status.connection_verified = True
        except Exception:  # noqa: BLE001
            self.status.connection_verified = False
        return self.status
