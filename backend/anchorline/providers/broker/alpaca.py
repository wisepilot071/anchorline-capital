"""Genuine Alpaca integrations (Trading API v2 paper endpoint, Market Data v2, News v1beta1).

Paper-only enforcement is structural: the adapter refuses to construct unless the trading
base URL host is exactly ``paper-api.alpaca.markets``, re-checks it before every order,
and there is no code path that accepts any other trading host.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx
from dateutil import parser as dtparser

from anchorline.core.config import ALPACA_PAPER_TRADING_HOST
from anchorline.core.resilience import ErrorClass, ProviderError
from anchorline.core.util import D, utcnow
from anchorline.providers.base import (
    AssetInfo, Bar, BrokerAccount, BrokerFillInfo, BrokerOrderInfo, BrokerPosition, CalendarDay, HttpProvider,
    MarketClock, MarketDataProvider, NewsItem, NewsProvider, PaperBrokerProvider, ProviderStatus, Quote,
)

NY = ZoneInfo("America/New_York")


class LiveTradingForbidden(RuntimeError):
    pass


def _assert_paper(url: str) -> None:
    if (urlparse(url).hostname or "").lower() != ALPACA_PAPER_TRADING_HOST:
        raise LiveTradingForbidden(f"refusing non-paper Alpaca trading host: {url}")


def _ts(v) -> datetime | None:
    return dtparser.isoparse(v) if v else None


def _dec(v) -> Decimal | None:
    return D(v) if v not in (None, "") else None


class _AlpacaAuth:
    def __init__(self, key: str, secret: str):
        self.headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


class AlpacaPaperBroker(PaperBrokerProvider):
    mode = "GENUINE"

    def __init__(self, key: str, secret: str, base_url: str, client: httpx.Client | None = None):
        _assert_paper(base_url)
        super().__init__("alpaca_paper_broker", {"ALPACA_PAPER_API_KEY": key, "ALPACA_PAPER_API_SECRET": secret})
        self.base = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0))
        self._auth = _AlpacaAuth(key, secret)

    # reuse HttpProvider request logic without multiple inheritance gymnastics
    _request = HttpProvider._request

    def _get(self, path: str, **params):
        return self._request("GET", f"{self.base}{path}", headers=self._auth.headers, params=params).json()

    def get_account(self) -> BrokerAccount:
        a = self._get("/v2/account")
        return BrokerAccount(
            account_id=a["id"], status=a.get("status", ""), cash=D(a["cash"]), equity=D(a["equity"]),
            buying_power=D(a.get("buying_power", "0")), is_paper=True,
            trading_blocked=bool(a.get("trading_blocked") or a.get("account_blocked")), currency=a.get("currency", "USD"),
        )

    def list_positions(self) -> list[BrokerPosition]:
        return [BrokerPosition(ticker=p["symbol"], qty=D(p["qty"]), avg_entry_price=D(p["avg_entry_price"]),
                               market_value=D(p["market_value"]), current_price=_dec(p.get("current_price")))
                for p in self._get("/v2/positions")]

    @staticmethod
    def _order(o: dict) -> BrokerOrderInfo:
        return BrokerOrderInfo(
            broker_order_id=o["id"], client_order_id=o["client_order_id"], ticker=o["symbol"], side=o["side"],
            qty=D(o.get("qty") or "0"), filled_qty=D(o.get("filled_qty") or "0"),
            filled_avg_price=_dec(o.get("filled_avg_price")), status=o["status"], submitted_at=_ts(o.get("submitted_at")),
            raw=o,
        )

    def list_open_orders(self) -> list[BrokerOrderInfo]:
        return [self._order(o) for o in self._get("/v2/orders", status="open", limit=500)]

    def submit_order(self, *, client_order_id, ticker, side, qty, order_type, time_in_force, limit_price=None):
        _assert_paper(self.base)
        body = {"symbol": ticker, "qty": str(qty), "side": side, "type": order_type,
                "time_in_force": time_in_force, "client_order_id": client_order_id}
        if order_type == "limit":
            if limit_price is None:
                raise ProviderError("limit order requires limit_price", ErrorClass.INVALID_INPUT)
            body["limit_price"] = str(limit_price)
        r = self._request("POST", f"{self.base}/v2/orders", headers=self._auth.headers, json=body)
        return self._order(r.json())

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrderInfo | None:
        try:
            o = self._get("/v2/orders:by_client_order_id", client_order_id=client_order_id)
        except ProviderError as exc:
            if exc.status_code == 404:
                return None
            raise
        return self._order(o)

    def cancel_order(self, broker_order_id: str) -> None:
        _assert_paper(self.base)
        self._request("DELETE", f"{self.base}/v2/orders/{broker_order_id}", headers=self._auth.headers)

    def fills_since(self, since: datetime) -> list[BrokerFillInfo]:
        acts = self._get("/v2/account/activities/FILL", after=since.isoformat(), direction="asc", page_size=100)
        return [BrokerFillInfo(fill_id=a["id"], broker_order_id=a["order_id"], ticker=a["symbol"], side=a["side"],
                               qty=D(a["qty"]), price=D(a["price"]), executed_at=_ts(a["transaction_time"]), raw=a)
                for a in acts]

    def get_asset(self, ticker: str) -> AssetInfo | None:
        try:
            a = self._get(f"/v2/assets/{ticker}")
        except ProviderError as exc:
            if exc.status_code == 404:
                return None
            raise
        return AssetInfo(ticker=a["symbol"], name=a.get("name", ""), exchange=a.get("exchange", ""),
                         asset_class=a.get("class", ""), tradable=bool(a.get("tradable")),
                         fractionable=bool(a.get("fractionable")), status=a.get("status", ""))

    def clock(self) -> MarketClock:
        c = self._get("/v2/clock")
        return MarketClock(timestamp=_ts(c["timestamp"]), is_open=bool(c["is_open"]),
                           next_open=_ts(c["next_open"]), next_close=_ts(c["next_close"]))

    def calendar(self, start: date, end: date) -> list[CalendarDay]:
        out = []
        for d in self._get("/v2/calendar", start=start.isoformat(), end=end.isoformat()):
            day = date.fromisoformat(d["date"])
            o = datetime.combine(day, time.fromisoformat(d["open"]), NY)
            c = datetime.combine(day, time.fromisoformat(d["close"]), NY)
            out.append(CalendarDay(day=day, open_utc=o.astimezone(ZoneInfo("UTC")), close_utc=c.astimezone(ZoneInfo("UTC"))))
        return out

    def health_check(self) -> ProviderStatus:
        try:
            acct = self.get_account()
            self.status.connection_verified = acct.account_id != ""
        except Exception:  # noqa: BLE001 - status already recorded
            self.status.connection_verified = False
        return self.status


class AlpacaMarketData(MarketDataProvider):
    mode = "GENUINE"

    def __init__(self, key: str, secret: str, base_url: str, feed: str, client: httpx.Client | None = None):
        super().__init__("alpaca_market_data", {"ALPACA_PAPER_API_KEY": key, "ALPACA_PAPER_API_SECRET": secret})
        self.base = base_url.rstrip("/")
        self.feed = feed
        self._client = client or httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0))
        self._auth = _AlpacaAuth(key, secret)

    _request = HttpProvider._request

    @property
    def realtime(self) -> bool:
        # IEX is real-time but covers a single venue; SIP is consolidated; delayed_sip is 15-min delayed.
        return self.feed in ("iex", "sip")

    def latest_quote(self, ticker: str) -> Quote:
        q = self._request("GET", f"{self.base}/v2/stocks/{ticker}/quotes/latest", headers=self._auth.headers,
                          params={"feed": self.feed}).json().get("quote") or {}
        t = self._request("GET", f"{self.base}/v2/stocks/{ticker}/trades/latest", headers=self._auth.headers,
                          params={"feed": self.feed}).json().get("trade") or {}
        ts_q, ts_t = _ts(q.get("t")), _ts(t.get("t"))
        self.status.data_freshness_at = max([x for x in (ts_q, ts_t) if x], default=None)
        return Quote(ticker=ticker, bid=_dec(q.get("bp")), ask=_dec(q.get("ap")), last=_dec(t.get("p")),
                     timestamp=ts_q or ts_t, feed=self.feed, realtime=self.realtime)

    def _bars(self, ticker: str, timeframe: str, start: str, end: str) -> list[Bar]:
        bars, token = [], None
        while True:
            params = {"timeframe": timeframe, "start": start, "end": end, "feed": self.feed,
                      "adjustment": "split" if timeframe == "1Day" else "raw", "limit": 10000}
            if token:
                params["page_token"] = token
            js = self._request("GET", f"{self.base}/v2/stocks/{ticker}/bars", headers=self._auth.headers,
                               params=params).json()
            for b in js.get("bars") or []:
                bars.append(Bar(day=_ts(b["t"]).astimezone(NY).date(), open=D(b["o"]), high=D(b["h"]),
                                low=D(b["l"]), close=D(b["c"]), volume=int(b["v"])))
            token = js.get("next_page_token")
            if not token:
                return bars

    def session_tape(self, ticker, opened, now):
        rows = self._request("GET", f"{self.base}/v2/stocks/{ticker}/bars", headers=self._auth.headers,
            params={"feed": self.feed, "timeframe": "1Min", "start": opened.isoformat(),
                    "end": now.replace(second=0, microsecond=0).isoformat(), "limit": 500}).json().get("bars") or []
        rows = [r for r in rows if r.get("vw") and r.get("v", 0) > 0 and opened <= _ts(r["t"]) < now.replace(second=0, microsecond=0)]
        if not rows:
            return {}
        volume = sum(r["v"] for r in rows)
        return {"session_vwap": str(sum(D(r["vw"]) * r["v"] for r in rows) / volume),
                "session_volume": volume, "feed": self.feed, "last_bar": rows[-1]["t"],
                "recent_minutes": AlpacaMarketData._minutes(rows),
                "recent_closes": [r["c"] for r in rows[-5:]]}

    def daily_bars(self, ticker: str, start: date, end: date) -> list[Bar]:
        return self._bars(ticker, "1Day", datetime.combine(start, time.min, NY).isoformat(),
                          datetime.combine(end, time(16), NY).isoformat())

    @staticmethod
    def _minutes(rows):
        return [{"time": r["t"], "close": r["c"], "volume": r["v"]} for r in rows[-7:]]

    def scan_breakouts(self, tickers, dates, opened, closed, now):
        from anchorline.engines.enrichment.breakout import assess, window
        if not tickers or len(dates) != 7:
            return []

        def fetch(frame, start, end, feed):
            params = {"symbols": ",".join(tickers), "feed": feed, "timeframe": frame,
                      "start": start.isoformat(), "end": end.isoformat(), "limit": 10000,
                      "adjustment": "split" if frame == "1Day" else "raw"}
            return self._request("GET", self.base + "/v2/stocks/bars", headers=self._auth.headers,
                                 params=params).json().get("bars") or {}

        start = datetime.combine(dates[0], time.min, NY)
        end = datetime.combine(dates[-1], time(16), NY)
        feed = "sip"
        try:
            daily = fetch("1Day", start, end, feed)
        except Exception:
            feed = self.feed
            daily = fetch("1Day", start, end, feed)
        live = opened <= now < closed
        cutoff = now.replace(second=0, microsecond=0)
        minutes = {}
        if live and cutoff > opened:
            try:
                minutes = fetch("1Min", max(opened, cutoff-timedelta(minutes=15)), cutoff, self.feed)
            except Exception:
                pass  # Show the daily range without claiming a live signal.
        result = []
        for ticker in tickers:
            bars = [Bar(day=_ts(b["t"]).astimezone(NY).date(), open=D(b["o"]), high=D(b["h"]),
                        low=D(b["l"]), close=D(b["c"]), volume=int(b["v"])) for b in daily.get(ticker, [])]
            rows = [r for r in minutes.get(ticker, []) if opened <= _ts(r["t"]) < cutoff
                    and r.get("vw") and r.get("v", 0) > 0]
            tape = {"feed": self.feed, "recent_minutes": AlpacaMarketData._minutes(rows)}
            result.append(dict(ticker=ticker, **assess(window(bars, dates, feed), tape, now, live)))
        return result

    def intraday_bars(self, ticker: str, start: datetime, end: datetime) -> list[Bar]:
        return self._bars(ticker, "5Min", start.isoformat(), end.isoformat())

    def health_check(self) -> ProviderStatus:
        try:
            self.latest_quote("SPY")
            self.status.connection_verified = True
        except Exception:  # noqa: BLE001
            self.status.connection_verified = False
        return self.status


class AlpacaNews(NewsProvider):
    """Alpaca News API (Benzinga-sourced). Uses the same paper account credentials."""
    mode = "GENUINE"

    def __init__(self, key: str, secret: str, base_url: str, client: httpx.Client | None = None):
        super().__init__("alpaca_news", {"ALPACA_PAPER_API_KEY": key, "ALPACA_PAPER_API_SECRET": secret})
        self.base = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=httpx.Timeout(15.0, connect=5.0))
        self._auth = _AlpacaAuth(key, secret)

    _request = HttpProvider._request

    def fetch_latest(self, since: datetime, symbols: list[str] | None = None, limit: int = 50) -> list[NewsItem]:
        params = {"start": since.isoformat(), "limit": min(limit, 50), "sort": "desc", "include_content": "true"}
        if symbols:
            params["symbols"] = ",".join(symbols)
        js = self._request("GET", f"{self.base}/v1beta1/news", headers=self._auth.headers, params=params).json()
        out = []
        for n in js.get("news") or []:
            url = n.get("url") or ""
            src = (n.get("source") or "").lower()
            out.append(NewsItem(
                provider=self.name, provider_article_id=str(n.get("id")), url=url, headline=n.get("headline") or "",
                summary=n.get("summary") or "", content=n.get("content") or "", author=n.get("author"),
                publisher_name=src or (urlparse(url).hostname or ""), publisher_domain=(urlparse(url).hostname or "").lower().removeprefix("www."),
                published_at=_ts(n.get("created_at")), updated_at=_ts(n.get("updated_at")),
                symbols=[s.upper() for s in n.get("symbols") or []], raw={"id": n.get("id"), "source": src},
            ))
        if out:
            self.status.data_freshness_at = max((i.published_at for i in out if i.published_at), default=None)
        return out

    def health_check(self) -> ProviderStatus:
        try:
            self.fetch_latest(utcnow() - timedelta(days=2), limit=1)
            self.status.connection_verified = True
        except Exception:  # noqa: BLE001
            self.status.connection_verified = False
        return self.status
