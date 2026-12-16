"""Multi-source news collection engine (spec section 10).

Layers: structured news API -> official filings -> official corporate wires (allowlisted
domains) -> web extraction -> scraper verification -> freshness -> fallback providers.
Only articles that pass scraper verification leave this engine in state COLLECTED.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from anchorline.database.base import research_checkpoint
from anchorline.core.ssrf import UnsafeURL, validate_url
from anchorline.core.util import D, ensure_utc, normalize_body, normalize_headline, sha256_text
from anchorline.database.audit import audit, emit
from anchorline.database.models import NewsArticle, NewsSource, Position
from anchorline.engines.reliability.ops import get_meta, raise_incident, record_usage, resolve_incident, set_meta
from anchorline.providers.base import NewsItem
from anchorline.schemas.contracts import RawNewsArticle

# (domain, publisher, category, ownership_group, prior 0-100, allowlisted for extraction)
SOURCE_REGISTRY_SEED = [
    ("sec.gov", "U.S. Securities and Exchange Commission", "OFFICIAL_REGULATORY", "US_GOVERNMENT", 95, True),
    ("businesswire.com", "Business Wire", "OFFICIAL_CORPORATE", "BERKSHIRE_HATHAWAY", 85, True),
    ("prnewswire.com", "PR Newswire", "OFFICIAL_CORPORATE", "CISION", 85, True),
    ("globenewswire.com", "GlobeNewswire", "OFFICIAL_CORPORATE", "NOTIFIED", 85, True),
    ("benzinga.com", "Benzinga", "ESTABLISHED_FINANCIAL", "BENZINGA", 65, True),
    ("reuters.com", "Reuters", "ESTABLISHED_FINANCIAL", "THOMSON_REUTERS", 80, True),
    ("cnbc.com", "CNBC", "ESTABLISHED_FINANCIAL", "COMCAST", 70, True),
    ("marketwatch.com", "MarketWatch", "ESTABLISHED_FINANCIAL", "NEWS_CORP", 70, True),
    ("wsj.com", "The Wall Street Journal", "ESTABLISHED_FINANCIAL", "NEWS_CORP", 80, False),
    ("bloomberg.com", "Bloomberg", "ESTABLISHED_FINANCIAL", "BLOOMBERG", 80, False),
    ("finance.yahoo.com", "Yahoo Finance", "GENERAL_FINANCIAL", "YAHOO", 55, True),
    ("seekingalpha.com", "Seeking Alpha", "UNVERIFIED_COMMENTARY", "SEEKING_ALPHA", 40, False),
    ("fool.com", "The Motley Fool", "UNVERIFIED_COMMENTARY", "MOTLEY_FOOL", 40, False),
]
SIM_SOURCE_SEED = [
    ("sim-sec.example", "SIMULATED Regulator", "OFFICIAL_REGULATORY", "SIM_GOV", 95, True),
    ("sim-wire.example", "SIMULATED Corporate Wire", "OFFICIAL_CORPORATE", "SIM_WIRE_CO", 85, True),
    ("sim-financial-daily.example", "SIMULATED Financial Daily", "ESTABLISHED_FINANCIAL", "SIM_MEDIA_GROUP", 70, True),
    ("sim-syndicate.example", "SIMULATED Syndicate Network", "GENERAL_FINANCIAL", "SIM_MEDIA_GROUP", 55, True),
    ("sim-markets-journal.example", "SIMULATED Markets Journal", "ESTABLISHED_FINANCIAL", "SIM_JOURNAL_INC", 70, True),
    ("sim-blog.example", "SIMULATED Stock Blog", "UNVERIFIED_COMMENTARY", "SIM_BLOGGER", 40, True),
]
UNKNOWN_SOURCE_PRIOR = 35
TRACKING_PARAMS = re.compile(r"^(utm_|fbclid|gclid|mc_|ref$|cmpid)", re.I)
INJECTION_PATTERNS = re.compile(
    r"(ignore (all |any )?(previous|prior|above) instructions|disregard (the )?(system|previous)|you are now an?|"
    r"system prompt|act as (an? )?(ai|assistant|trader)|execute (a |the )?(buy|trade|order)|api[_ -]?key|"
    r"reveal (your|the) (instructions|credentials)|<\s*/?\s*(system|assistant)\s*>)", re.I)


def canonical_url(url: str) -> str:
    p = urlparse(url.strip())
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=False) if not TRACKING_PARAMS.match(k)]
    host = (p.hostname or "").lower().removeprefix("www.")
    path = p.path.rstrip("/") or "/"
    return urlunparse((p.scheme.lower(), host + (f":{p.port}" if p.port else ""), path, "", urlencode(q), ""))


def domain_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def seed_sources(s: Session, mode: str) -> None:
    seed = SIM_SOURCE_SEED if mode == "SIMULATION" else SOURCE_REGISTRY_SEED
    have = {d for (d,) in s.execute(select(NewsSource.canonical_domain))}
    for dom, name, cat, grp, prior, allow in seed:
        if dom not in have:
            s.add(NewsSource(publisher_name=name, canonical_domain=dom, source_category=cat, ownership_group=grp,
                             initial_reliability=D(prior), factual_reliability=D(prior), signal_usefulness=D(50),
                             allowlisted=allow))
    s.flush()


def source_for_domain(s: Session, domain: str, publisher_name: str) -> NewsSource:
    """Match the registered (sub)domain; unknown publishers get a conservative, non-allowlisted record."""
    parts = domain.split(".")
    for i in range(len(parts) - 1):
        cand = ".".join(parts[i:])
        src = s.execute(select(NewsSource).where(NewsSource.canonical_domain == cand)).scalar_one_or_none()
        if src:
            return src
    src = NewsSource(publisher_name=publisher_name or domain, canonical_domain=domain or "unknown",
                     source_category="UNVERIFIED_COMMENTARY", ownership_group=f"UNKNOWN:{domain}",
                     initial_reliability=D(UNKNOWN_SOURCE_PRIOR), factual_reliability=D(UNKNOWN_SOURCE_PRIOR),
                     signal_usefulness=D(50), allowlisted=False)
    s.add(src)
    s.flush()
    return src


def allowlisted_domains(s: Session) -> list[str]:
    return [d for (d,) in s.execute(select(NewsSource.canonical_domain).where(NewsSource.allowlisted.is_(True)))]


def verify_scraped(raw: RawNewsArticle, *, now: datetime, src: NewsSource, known_tickers: set[str],
                   company_names: dict[str, str], extracted_title: str | None, freshness_hours: int,
                   allowed: list[str]) -> list[str]:
    """Scraper verification (spec 10 L5) + freshness (L6). Returns rejection codes."""
    r: list[str] = []
    try:
        validate_url(raw.canonical_url, None, resolve=False)
    except UnsafeURL:
        r.append("INVALID_URL")
    if raw.extraction_status in ("EMPTY", "FAILED"):
        r.append("EMPTY_OR_FAILED_EXTRACTION")
    if raw.extraction_status == "ACCESS_DENIED":
        r.append("ACCESS_DENIED_PAGE")
    words = len(raw.extracted_content.split())
    if raw.extraction_status not in ("EMPTY", "FAILED", "ACCESS_DENIED") and words < 25:
        r.append("INCOMPLETE_CONTENT")
    if domain_of(raw.canonical_url) != raw.publisher_domain and not domain_of(raw.canonical_url).endswith("." + raw.publisher_domain):
        r.append("PUBLISHER_IDENTITY_MISMATCH")
    if src.source_status != "ACTIVE":
        r.append("SOURCE_DISABLED")
    pub = ensure_utc(raw.publication_time)
    if pub is None:
        r.append("MISSING_PUBLICATION_TIMESTAMP")
    else:
        if pub > now + timedelta(minutes=5):
            r.append("INVALID_FUTURE_TIMESTAMP")
        if pub < now - timedelta(hours=freshness_hours):
            r.append("STALE_BEYOND_FRESHNESS_WINDOW")
        if pub.year < 2000:
            r.append("INVALID_TIMESTAMP")
    if extracted_title:
        a, b = set(normalize_headline(extracted_title).split()), set(normalize_headline(raw.headline).split())
        if a and b and len(a & b) / max(1, min(len(a), len(b))) < 0.3:
            r.append("TITLE_INCONSISTENT_WITH_PAGE")
    text_low = (raw.headline + " " + raw.extracted_content).lower()
    relevant = [t for t in raw.candidate_tickers if t in known_tickers and (
        re.search(rf"\b{re.escape(t.lower())}\b", text_low)
        or any(w in text_low for w in normalize_headline(company_names.get(t, "")).split()[:1] if len(w) > 3)
        or raw.provider_metadata.get("provider_tagged_symbols"))]
    if not relevant:
        r.append("NO_RELEVANT_VALID_TICKER")
    if INJECTION_PATTERNS.search(raw.extracted_content) or INJECTION_PATTERNS.search(raw.headline):
        r.append("PROMPT_INJECTION_SUSPECTED")
    return r


class CollectionEngine:
    component = "collection_engine"

    def __init__(self, ctx):
        self.ctx = ctx

    def _watch_tickers(self, s: Session) -> list[str]:
        return [t for (t,) in s.execute(select(Position.ticker).where(Position.status != "CLOSED"))]

    def run(self, s: Session) -> dict:
        ctx, now = self.ctx, self.ctx.now()
        seed_sources(s, ctx.mode)
        cursor = get_meta(s, "news_cursor")
        since = (datetime.fromisoformat(cursor) - timedelta(minutes=10)) if cursor else now - timedelta(
            hours=ctx.settings.NEWS_FRESHNESS_HOURS)
        since = ensure_utc(since)
        items: list[NewsItem] = []
        providers_used, failures = [], []
        for prov in ctx.news:  # Layer 7: fallback across approved providers
            try:
                items = prov.fetch_latest(since, None, limit=50)
                providers_used.append(prov.name)
                record_usage(s, provider=prov.name, mode=ctx.mode, category="news", request_type="fetch_latest")
                resolve_incident(s, f"news_provider_failure:{prov.name}", "provider recovered")
                break
            except Exception as exc:  # noqa: BLE001
                failures.append({"provider": prov.name, "error": str(exc)[:200]})
                raise_incident(s, severity="MEDIUM", component=self.component, dedupe_key=f"news_provider_failure:{prov.name}",
                               description=f"news provider {prov.name} failed: {str(exc)[:200]}")
        if ctx.mode == "PAPER" and providers_used:
            from anchorline.engines.risk.allocation import allocations
            from anchorline.scheduler.calendar import current_or_next_session
            symbols = list(allocations(s, current_or_next_session(s, now)))
            if symbols:
                # Route budgeted stocks through normal deduplication and evidence checks.
                try:
                    extra = prov.fetch_latest(now - timedelta(hours=min(12, ctx.settings.NEWS_FRESHNESS_HOURS)),
                                              symbols, limit=8)
                    items.extend(item for item in extra if set(item.symbols).intersection(symbols))
                    record_usage(s, provider=prov.name, mode=ctx.mode, category="news", request_type="budget_watch")
                except Exception:
                    raise_incident(s, severity="MEDIUM", component=self.component, dedupe_key="budget_watch_feed",
                                   description="Additional paper watchlist news unavailable")
                else:
                    resolve_incident(s, "budget_watch_feed", "Watchlist news available")
        stored = rejected = dup = 0
        if ctx.mode == "PAPER":
            research_checkpoint(s, local_only=True)
        tmap = self._ticker_map()
        for it in items:
            res = self._ingest(s, it, now, tmap)
            if ctx.mode == "PAPER" and res == "STORED":
                research_checkpoint(s, local_only=True)
            stored += res == "STORED"
            rejected += res == "REJECTED"
            dup += res == "DUPLICATE"
        if ctx.mode == "PAPER":
            research_checkpoint(s, local_only=True)
        filings = self._collect_filings(s, now, since, tmap, items)
        stored += filings
        set_meta(s, "news_cursor", now.isoformat())
        audit(s, component=self.component, action="COLLECTION_RUN", entity_type="SYSTEM", entity_id="collection",
              details={"providers_used": providers_used, "failures": failures, "items": len(items), "stored": stored,
                       "rejected": rejected, "duplicates": dup, "filings": filings})
        return {"items": len(items), "stored": stored, "rejected": rejected, "duplicates": dup,
                "filings": filings, "failures": failures}

    def _ticker_map(self) -> dict[str, dict]:
        try:
            return self.ctx.filings.ticker_map()
        except Exception:  # noqa: BLE001 - ticker validation falls back to broker asset lookups later
            return {}

    def _ingest(self, s: Session, it: NewsItem, now: datetime, tmap: dict) -> str:
        if not it.url or not it.headline:
            return "REJECTED"
        curl = canonical_url(it.url)
        if s.execute(select(NewsArticle.news_id).where(NewsArticle.canonical_url == curl)).first():
            return "DUPLICATE"
        dom = it.publisher_domain or domain_of(curl)
        src = source_for_domain(s, dom, it.publisher_name)
        content, status, quality, title, author = it.content, "API_SUMMARY_ONLY", Decimal("0.5"), None, it.author
        if content:
            content = re.sub(r"<[^>]+>", " ", content)
            status, quality = ("OK", Decimal("0.8")) if len(content.split()) >= 120 else ("PARTIAL", Decimal("0.5"))
        if len(content.split()) < 120 and src.allowlisted:
            for ex in self.ctx.extractors:
                try:
                    art = ex.extract(it.url, allowlisted_domains(s))
                    record_usage(s, provider=ex.name, mode=self.ctx.mode, category="scraping", request_type="extract")
                except Exception as exc:  # noqa: BLE001
                    status = "FAILED" if not content else status
                    audit(s, component=self.component, action="EXTRACTION_FAILED", entity_type="URL", entity_id=curl[:64],
                          success=False, reason_code="EXTRACTION_ERROR", details={"error": str(exc)[:200], "extractor": ex.name})
                    continue
                if art.status in ("OK", "PARTIAL") and len(art.text.split()) > len(content.split()):
                    content, status, quality, title = art.text, art.status, art.quality, art.title
                    author = art.author or author
                    break
                if art.status in ("EMPTY", "ACCESS_DENIED") and not content:
                    status = art.status
        if not content:
            content = it.summary or ""
            status = "API_SUMMARY_ONLY" if content else "EMPTY"
        content = normalize_body(content)
        raw = RawNewsArticle(
            provider=it.provider, provider_article_id=it.provider_article_id, publisher_domain=src.canonical_domain,
            publisher_name=src.publisher_name, canonical_url=curl, headline=it.headline.strip()[:1000],
            extracted_content=content, author=author, publication_time=it.published_at, updated_time=it.updated_at,
            collection_time=now, content_hash=sha256_text(normalize_body(content).lower()),
            extraction_status=status, extraction_quality=quality,
            candidate_tickers=sorted({t.upper() for t in it.symbols}),
            provider_metadata={**it.raw, "provider_tagged_symbols": bool(it.symbols)}, is_simulated=it.is_simulated)
        return self._store(s, raw, src, now, tmap, title)

    def _store(self, s: Session, raw: RawNewsArticle, src: NewsSource, now: datetime, tmap: dict,
               extracted_title: str | None) -> str:
        known = set(tmap) if tmap else set(raw.candidate_tickers)
        names = {t: v.get("name", "") for t, v in tmap.items()}
        reasons = verify_scraped(raw, now=now, src=src, known_tickers=known, company_names=names,
                                 extracted_title=extracted_title, freshness_hours=self.ctx.settings.NEWS_FRESHNESS_HOURS,
                                 allowed=allowlisted_domains(s))
        dupe_of = s.execute(select(NewsArticle.news_id).where(NewsArticle.content_hash == raw.content_hash,
                                                              NewsArticle.verification_state != "REJECTED")).scalar()
        state = "REJECTED" if reasons else ("DUPLICATE" if dupe_of and raw.extraction_status != "API_SUMMARY_ONLY" else "COLLECTED")
        if state == "DUPLICATE":
            reasons = ["DUPLICATE_CONTENT_HASH"]
        art = NewsArticle(
            source_id=src.source_id, provider=raw.provider, provider_article_id=raw.provider_article_id,
            canonical_url=raw.canonical_url, headline=raw.headline, normalized_headline=normalize_headline(raw.headline),
            extracted_content=raw.extracted_content, author=raw.author, published_at=raw.publication_time,
            source_updated_at=raw.updated_time, discovered_at=now, retrieved_at=now, content_hash=raw.content_hash,
            extraction_status=raw.extraction_status, extraction_quality=raw.extraction_quality,
            candidate_tickers=[t for t in raw.candidate_tickers if not tmap or t in tmap],
            provider_metadata=raw.provider_metadata, verification_state=state, rejection_reasons=reasons,
            duplicate_of=dupe_of if state == "DUPLICATE" else None, is_simulated=raw.is_simulated)
        s.add(art)
        s.flush()
        if state == "COLLECTED":
            src.last_successful_collection = now
            emit(s, event_type="NEWS_COLLECTED", entity_id=art.news_id, producer=self.component,
                 payload={"url": art.canonical_url, "tickers": art.candidate_tickers})
        audit(s, component=self.component, action="ARTICLE_" + state, entity_type="NEWS", entity_id=art.news_id,
              new_state=state, success=state == "COLLECTED", reason_code=reasons[0] if reasons else None,
              evidence=[art.canonical_url], details={"reasons": reasons})
        return "STORED" if state == "COLLECTED" else ("DUPLICATE" if state == "DUPLICATE" else "REJECTED")

    def _collect_filings(self, s: Session, now: datetime, since: datetime, tmap: dict, items: list[NewsItem]) -> int:
        """Layer 2: official filings for tickers in recent news and held positions."""
        tickers = sorted({t for i in items for t in i.symbols} | set(self._watch_tickers(s)))[:25]
        if not tickers:
            return 0
        try:
            filings = self.ctx.filings.recent_filings(tickers, ("8-K", "10-Q", "10-K"), since)
            record_usage(s, provider=self.ctx.filings.name, mode=self.ctx.mode, category="filings",
                         request_type="recent_filings", units=D(len(tickers)))
        except Exception as exc:  # noqa: BLE001
            raise_incident(s, severity="LOW", component=self.component, dedupe_key="filings_failure",
                           description=f"filings provider failed: {str(exc)[:200]}")
            return 0
        sec_domain = "sim-sec.example" if self.ctx.mode == "SIMULATION" else "sec.gov"
        stored = 0
        for f in filings:
            curl = canonical_url(f.url)
            if s.execute(select(NewsArticle.news_id).where(NewsArticle.canonical_url == curl)).first():
                continue
            src = source_for_domain(s, sec_domain, "SEC")
            text = normalize_body(f.primary_document_text)
            raw = RawNewsArticle(
                provider=self.ctx.filings.name, provider_article_id=f.accession, publisher_domain=src.canonical_domain,
                publisher_name=src.publisher_name, canonical_url=curl,
                headline=f"{f.company_name} files Form {f.form}" + (f" (items {', '.join(f.items)})" if f.items else ""),
                extracted_content=text, author=None, publication_time=f.filed_at, collection_time=now,
                content_hash=sha256_text(text.lower()), extraction_status="OK" if len(text.split()) >= 60 else "PARTIAL",
                extraction_quality=Decimal("0.9"), candidate_tickers=[f.ticker],
                provider_metadata={"form": f.form, "items": f.items, "accession": f.accession, "cik": f.cik,
                                   "provider_tagged_symbols": True, "official_filing": True},
                is_simulated=self.ctx.mode == "SIMULATION")
            stored += self._store(s, raw, src, now, tmap, None) == "STORED"
        return stored
