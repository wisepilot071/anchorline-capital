"""SEC EDGAR: official filings, the SEC ticker->CIK map and XBRL company facts (fundamentals).

SEC fair-access policy: declared User-Agent with contact info and <= 10 requests/second.
No API key is required, but SEC_USER_AGENT must be configured.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from decimal import Decimal

import httpx
from dateutil import parser as dtparser

from anchorline.core.util import D
from anchorline.providers.base import (
    FundamentalsProvider, Filing, HttpProvider, ProviderStatus, RegulatoryFilingsProvider,
)

FUNDAMENTAL_CONCEPTS = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"],
    "net_income": ["NetIncomeLoss"],
    "operating_income": ["OperatingIncomeLoss"],
    "eps_diluted": ["EarningsPerShareDiluted"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
}


def html_to_text(html: str) -> str:
    try:
        import trafilatura

        txt = trafilatura.extract(html, include_comments=False, include_tables=True) or ""
    except Exception:  # noqa: BLE001
        txt = ""
    if not txt:
        import re

        txt = re.sub(r"<[^>]+>", " ", html)
        txt = re.sub(r"\s+", " ", txt)
    return txt.strip()


class _SecBase(HttpProvider):
    min_interval = 0.12  # stay under 10 req/s

    def __init__(self, name: str, user_agent: str, client: httpx.Client | None = None):
        super().__init__(name, {"SEC_USER_AGENT": user_agent}, client)
        self.ua = user_agent
        self._lock = threading.Lock()
        self._last = 0.0

    def _sec_get(self, url: str) -> httpx.Response:
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
        return self._request("GET", url, headers={"User-Agent": self.ua, "Accept-Encoding": "gzip, deflate"})


class SecEdgarFilings(_SecBase, RegulatoryFilingsProvider):
    mode = "GENUINE"
    kind = "regulatory_filings"

    def __init__(self, user_agent: str, client: httpx.Client | None = None):
        super().__init__("sec_edgar", user_agent, client)
        self._ticker_map: dict[str, dict] | None = None

    def ticker_map(self) -> dict[str, dict]:
        if self._ticker_map is None:
            js = self._sec_get("https://www.sec.gov/files/company_tickers.json").json()
            self._ticker_map = {
                v["ticker"].upper(): {"cik": str(v["cik_str"]).zfill(10), "name": v["title"]} for v in js.values()
            }
        return self._ticker_map

    def recent_filings(self, tickers, forms=("8-K",), since=None) -> list[Filing]:
        tm = self.ticker_map()
        out: list[Filing] = []
        for t in tickers:
            info = tm.get(t.upper())
            if not info:
                continue
            js = self._sec_get(f"https://data.sec.gov/submissions/CIK{info['cik']}.json").json()
            r = js.get("filings", {}).get("recent", {})
            for i, form in enumerate(r.get("form", [])):
                if form not in forms:
                    continue
                accepted = dtparser.isoparse(r["acceptanceDateTime"][i])
                if accepted.tzinfo is None:
                    accepted = accepted.replace(tzinfo=timezone.utc)
                if since and accepted < since:
                    continue
                acc = r["accessionNumber"][i]
                doc = r["primaryDocument"][i]
                url = f"https://www.sec.gov/Archives/edgar/data/{int(info['cik'])}/{acc.replace('-', '')}/{doc}"
                text = html_to_text(self._sec_get(url).text)
                out.append(Filing(cik=info["cik"], ticker=t.upper(), form=form, accession=acc, filed_at=accepted,
                                  url=url, primary_document_text=text[:60000],
                                  items=[x for x in (r.get("items", [""] * (i + 1))[i] or "").split(",") if x],
                                  company_name=js.get("name", info["name"])))
        return out

    def health_check(self) -> ProviderStatus:
        try:
            self.status.connection_verified = "AAPL" in self.ticker_map()
        except Exception:  # noqa: BLE001
            self.status.connection_verified = False
        return self.status


class SecCompanyFacts(_SecBase, FundamentalsProvider):
    """Reported fundamentals from XBRL company facts. Never fabricates consensus/expectations."""
    mode = "GENUINE"
    kind = "fundamentals"

    def __init__(self, user_agent: str, filings: SecEdgarFilings, client: httpx.Client | None = None):
        super().__init__("sec_company_facts", user_agent, client)
        self.filings = filings

    def fundamentals(self, ticker: str) -> dict:
        info = self.filings.ticker_map().get(ticker.upper())
        if not info:
            return {"available": False, "missing": list(FUNDAMENTAL_CONCEPTS) + ["analyst_expectations"]}
        js = self._sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{info['cik']}.json").json()
        gaap = js.get("facts", {}).get("us-gaap", {})
        data, missing = {}, []
        for key, concepts in FUNDAMENTAL_CONCEPTS.items():
            found = None
            for c in concepts:
                units = gaap.get(c, {}).get("units", {})
                series = units.get("USD") or units.get("USD/shares") or []
                quarterly = [x for x in series if x.get("form") in ("10-Q", "10-K") and x.get("fp")]
                if quarterly:
                    latest = max(quarterly, key=lambda x: (x["end"], x.get("filed", "")))
                    found = {"value": str(D(latest["val"])), "period_end": latest["end"], "form": latest["form"],
                             "fiscal_period": f"{latest.get('fy')}{latest.get('fp')}", "filed": latest.get("filed"),
                             "concept": c}
                    break
            if found:
                data[key] = found
            else:
                missing.append(key)
        # SEC data never contains analyst consensus; it is explicitly marked unavailable.
        missing.append("analyst_expectations")
        return {"available": True, "cik": info["cik"], "company_name": js.get("entityName"),
                "data": data, "missing": missing, "source": "SEC XBRL companyfacts"}

    def health_check(self) -> ProviderStatus:
        try:
            self.fundamentals("AAPL")
            self.status.connection_verified = True
        except Exception:  # noqa: BLE001
            self.status.connection_verified = False
        return self.status


__all__ = ["SecEdgarFilings", "SecCompanyFacts", "html_to_text", "Decimal", "datetime"]
