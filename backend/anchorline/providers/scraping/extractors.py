"""Article extraction: Trafilatura over a hardened HTTP fetcher, plus a Firecrawl adapter.

Security: SSRF validation of the initial URL *and every redirect hop*, allowlisted domains,
bounded response size and timeouts. No paywall / auth bypass: 401/402/403 => ACCESS_DENIED.
Playwright is intentionally not used by default (only when HTTP extraction is insufficient
and access is permitted); see documentation/ARCHITECTURE.md.
"""
from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from urllib.parse import urljoin, urlparse
from urllib.request import getproxies, proxy_bypass

import httpx
from dateutil import parser as dtparser

from anchorline.core.resilience import ErrorClass, ProviderError
from anchorline.core.ssrf import UnsafeURL, validate_url
from anchorline.providers.base import ArticleExtractionProvider, ExtractedArticle, HttpProvider, ProviderStatus

MAX_BYTES = 3_000_000
MAX_REDIRECTS = 4
ACCESS_DENIED_MARKERS = ("subscribe to continue", "access denied", "are you a robot", "enable javascript",
                         "403 forbidden", "please verify you are a human")


def quality_of(text: str, title: str | None, published: datetime | None) -> tuple[str, Decimal]:
    words = len(text.split())
    low = text.lower()
    if words == 0:
        return "EMPTY", Decimal("0")
    if any(m in low for m in ACCESS_DENIED_MARKERS) and words < 400:
        return "ACCESS_DENIED", Decimal("0")
    score = Decimal("0.4") if words >= 120 else Decimal("0.15")
    score += Decimal("0.2") if words >= 300 else Decimal("0")
    score += Decimal("0.2") if title else Decimal("0")
    score += Decimal("0.2") if published else Decimal("0")
    return ("OK" if words >= 120 else "PARTIAL"), min(score, Decimal("1"))


class TrafilaturaExtractor(HttpProvider, ArticleExtractionProvider):
    mode = "GENUINE"
    kind = "article_extraction"

    def __init__(self, client: httpx.Client | None = None, resolve_dns: bool = True):
        super().__init__("trafilatura_http", {}, client)
        self.resolve_dns = resolve_dns

    def _fetch(self, url: str, allowed: list[str]) -> tuple[httpx.Response, str]:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            validate_url(current, allowed, resolve=self.resolve_dns)
            with self._client.stream("GET", current, headers={"User-Agent": "AnchorlineResearchBot/1.0"},
                                     follow_redirects=False) as r:
                if r.is_redirect:
                    current = urljoin(current, r.headers.get("location", ""))
                    continue
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) > MAX_BYTES:
                        raise ProviderError("response exceeds size limit", ErrorClass.INVALID_INPUT)
                r._content = bytes(buf)  # noqa: SLF001 - materialise bounded body
                return r, current
        raise ProviderError("too many redirects", ErrorClass.INVALID_INPUT)

    def extract(self, url: str, allowed_domains: list[str]) -> ExtractedArticle:
        import trafilatura

        host = (urlparse(url).hostname or "").lower()
        try:
            r, final = self.tracked(lambda: self._fetch(url, allowed_domains))
        except UnsafeURL as exc:
            raise ProviderError(f"unsafe url: {exc}", ErrorClass.INVALID_INPUT) from exc
        if r.status_code in (401, 402, 403):
            return ExtractedArticle(url, final, r.status_code, None, "", None, None, host, "ACCESS_DENIED", Decimal("0"))
        if r.status_code >= 400:
            return ExtractedArticle(url, final, r.status_code, None, "", None, None, host, "FAILED", Decimal("0"))
        html = r.text
        raw = trafilatura.extract(html, output_format="json", with_metadata=True, include_comments=False,
                                  favor_precision=True)
        meta = json.loads(raw) if raw else {}
        text = (meta.get("text") or "").strip()
        published = None
        if meta.get("date"):
            try:
                published = dtparser.parse(meta["date"])
            except (ValueError, OverflowError):
                published = None
        status, q = quality_of(text, meta.get("title"), published)
        return ExtractedArticle(url=url, final_url=final, http_status=r.status_code, title=meta.get("title"),
                                text=text, author=meta.get("author"), published_at=published,
                                publisher_domain=(urlparse(final).hostname or host).lower(), status=status, quality=q)

    def health_check(self) -> ProviderStatus:
        self.status.status = "HEALTHY" if self.status.status in ("UNKNOWN", "HEALTHY") else self.status.status
        self.status.connection_verified = True  # local library; no external dependency to verify
        return self.status


class FirecrawlExtractor(HttpProvider, ArticleExtractionProvider):
    """Firecrawl /v1/scrape adapter (optional fallback extractor)."""
    mode = "GENUINE"
    kind = "article_extraction"

    def __init__(self, api_key: str, client: httpx.Client | None = None):
        super().__init__("firecrawl", {"FIRECRAWL_API_KEY": api_key}, client)
        self.key = api_key

    def extract(self, url: str, allowed_domains: list[str]) -> ExtractedArticle:
        validate_url(url, allowed_domains, resolve=False)
        js = self._request("POST", "https://api.firecrawl.dev/v1/scrape",
                           headers={"Authorization": f"Bearer {self.key}"},
                           json={"url": url, "formats": ["markdown"], "onlyMainContent": True}).json()
        data = js.get("data") or {}
        md = data.get("metadata") or {}
        text = (data.get("markdown") or "").strip()
        published = None
        for k in ("publishedTime", "article:published_time", "og:published_time"):
            if md.get(k):
                try:
                    published = dtparser.parse(md[k])
                    break
                except (ValueError, OverflowError):
                    pass
        status_code = int(md.get("statusCode") or 200)
        status, q = quality_of(text, md.get("title"), published)
        if status_code in (401, 402, 403):
            status, q = "ACCESS_DENIED", Decimal("0")
        host = (urlparse(md.get("sourceURL") or url).hostname or "").lower()
        return ExtractedArticle(url, md.get("sourceURL") or url, status_code, md.get("title"), text,
                                md.get("author"), published, host, status, q)

    def health_check(self) -> ProviderStatus:
        if not self.awaiting_credentials:
            self.status.connection_verified = False
            data = self._request("GET", "https://api.firecrawl.dev/v2/team/credit-usage",
                                 headers={"Authorization": f"Bearer {self.key}"}).json()
            self.status.connection_verified = data.get("success") is True
        return self.status


class ScrapingBeeExtractor(TrafilaturaExtractor):
    """Last fallback for allowed public pages. Keep query credentials out of HTTP logs."""
    def __init__(self, api_key: str):
        HttpProvider.__init__(self, "scrapingbee", {"SCRAPINGBEE_API_KEY": api_key})
        self.key = api_key

    def _get(self, path: str, **params) -> httpx.Response:
        # Use the transport directly because Client.send logs complete request URLs.
        req = httpx.Request("GET", "https://app.scrapingbee.com/api/v1/" + path,
                            params={"api_key": self.key, **params},
                            extensions={"timeout": self.timeout.as_dict()})
        proxy = None if proxy_bypass(req.url.host) else getproxies().get("https")
        with httpx.HTTPTransport(proxy=proxy) as transport:
            response = transport.handle_request(req)
            try:
                if response.status_code != 200:
                    raise ProviderError(f"ScrapingBee HTTP {response.status_code}", ErrorClass.INVALID_INPUT)
                chunks = bytearray()
                for chunk in response.iter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > MAX_BYTES:
                        raise ProviderError("Response too large", ErrorClass.INVALID_INPUT)
                return httpx.Response(200, content=bytes(chunks), headers={
                    "Spb-Resolved-Url": response.headers.get("Spb-Resolved-Url", ""),
                    "Spb-Initial-Status-Code": response.headers.get("Spb-Initial-Status-Code", ""),
                })
            finally:
                response.close()

    def _fetch(self, url: str, allowed: list[str]) -> tuple[httpx.Response, str]:
        validate_url(url, allowed)
        response = self._get("", url=url, render_js="false", transparent_status_code="true")
        final = response.headers["Spb-Resolved-Url"]
        if response.headers["Spb-Initial-Status-Code"] != "200" or not final:
            raise ProviderError("Unexpected upstream response", ErrorClass.INVALID_INPUT)
        validate_url(final, allowed)
        return response, final

    def health_check(self) -> ProviderStatus:
        if not self.awaiting_credentials:
            self.status.connection_verified = False
            self.status.connection_verified = "max_api_credit" in self.tracked(lambda: self._get("usage")).json()
        return self.status
