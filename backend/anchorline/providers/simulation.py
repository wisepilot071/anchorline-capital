"""ISOLATED SIMULATION ADAPTERS — clearly labelled, never used in PAPER mode.

Everything here is synthetic: fictional SIM* tickers, ``.example`` publisher domains, a
deterministic price model and a rule-based "LLM". These adapters exist so every independent
component can be exercised end-to-end without credentials. Records produced in SIMULATION
mode live in a separate database that PAPER mode refuses to open (see core/environment.py).
"""
from __future__ import annotations

import itertools
import json
import re
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from anchorline.core.resilience import ErrorClass, ProviderError
from anchorline.core.util import D, utcnow
from anchorline.providers.base import (
    ArticleExtractionProvider, AssetInfo, Bar, BrokerAccount, BrokerFillInfo, BrokerOrderInfo, BrokerPosition,
    CalendarDay, EmailProvider, ExtractedArticle, Filing, FundamentalsProvider, InboundEmail, LLMProvider,
    LLMResult, MarketClock, MarketDataProvider, NewsItem, NewsProvider, PaperBrokerProvider, ProviderStatus,
    Quote, RegulatoryFilingsProvider,
)

NY = ZoneInfo("America/New_York")
SIM_LABEL = "SIMULATION — synthetic data, not genuine market or news records"

SIM_UNIVERSE = {
    "SIMNV": {"name": "Novatek Systems (SIMULATED)", "price": "120.00", "adv": 4_000_000, "sector": "TECH"},
    "SIMHX": {"name": "Helix Biotherapeutics (SIMULATED)", "price": "45.00", "adv": 2_500_000, "sector": "HEALTH"},
    "SIMOR": {"name": "Orbital Freight (SIMULATED)", "price": "30.00", "adv": 1_800_000, "sector": "INDUSTRIAL"},
    "SIMQG": {"name": "Quantum Grid Corp (SIMULATED)", "price": "80.00", "adv": 3_000_000, "sector": "ENERGY"},
    "SIMMR": {"name": "Meridian Retail (SIMULATED)", "price": "60.00", "adv": 2_200_000, "sector": "CONSUMER"},
    "SIMTN": {"name": "Thin Trading Co (SIMULATED)", "price": "12.00", "adv": 40_000, "sector": "TECH"},
    "SIMSPY": {"name": "Simulated Broad Market Benchmark", "price": "500.00", "adv": 50_000_000, "sector": "BENCHMARK"},
}


# ------------------------------------------------------------------------ clock & market
class SimClock:
    def __init__(self, now: datetime | None = None):
        self._now = now or datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)  # 10:00 ET Monday
        self._lock = threading.Lock()

    def now(self) -> datetime:
        with self._lock:
            return self._now

    def set(self, dt: datetime) -> None:
        with self._lock:
            self._now = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    def advance(self, **kw) -> None:
        with self._lock:
            self._now += timedelta(**kw)


def nyse_sessions(start: date, end: date) -> list[CalendarDay]:
    """Fallback NYSE calendar (regular hours) used by the simulator and when the broker calendar
    is unavailable. Covers 2026 holidays; early closes on 27 Nov and 24 Dec 2026 at 13:00 ET."""
    holidays = {date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
                date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
                date(2027, 1, 1)}
    early = {date(2026, 11, 27), date(2026, 12, 24)}
    out, d = [], start
    while d <= end:
        if d.weekday() < 5 and d not in holidays:
            close_t = time(13, 0) if d in early else time(16, 0)
            out.append(CalendarDay(d, datetime.combine(d, time(9, 30), NY).astimezone(timezone.utc),
                                   datetime.combine(d, close_t, NY).astimezone(timezone.utc)))
        d += timedelta(days=1)
    return out


class SimMarket:
    """Deterministic synthetic prices. Tests move prices explicitly via ``set_price``."""

    def __init__(self, clock: SimClock):
        self.clock = clock
        self.prices = {t: D(v["price"]) for t, v in SIM_UNIVERSE.items()}
        self.prev_close = dict(self.prices)
        self.halted: set[str] = set()
        self.stale: set[str] = set()
        self.spread_bps = {t: Decimal("4") for t in SIM_UNIVERSE}
        self.spread_bps["SIMTN"] = Decimal("120")
        self.failing = False

    def set_price(self, ticker: str, price) -> None:
        self.prices[ticker] = D(price)

    def quote(self, ticker: str) -> Quote:
        if self.failing:
            raise ProviderError("simulated market data outage", ErrorClass.TEMPORARY_SERVER_FAILURE)
        if ticker not in self.prices:
            raise ProviderError(f"unknown symbol {ticker}", ErrorClass.INVALID_INPUT, 404)
        p = self.prices[ticker]
        half = (p * self.spread_bps[ticker] / Decimal("20000")).quantize(Decimal("0.01"))
        ts = self.clock.now() - (timedelta(minutes=30) if ticker in self.stale else timedelta(seconds=1))
        return Quote(ticker, p - half, p + half, p, ts, "simulated", True)

    def is_open(self) -> bool:
        now = self.clock.now()
        for s in nyse_sessions(now.astimezone(NY).date(), now.astimezone(NY).date()):
            return s.open_utc <= now < s.close_utc
        return False


# ------------------------------------------------------------------------ market data
class SimulatedMarketData(MarketDataProvider):
    mode = "SIMULATION"

    def __init__(self, market: SimMarket):
        super().__init__("simulated_market_data")
        self.market = market

    def latest_quote(self, ticker: str) -> Quote:
        q = self.tracked(lambda: self.market.quote(ticker))
        self.status.data_freshness_at = q.timestamp
        return q

    def daily_bars(self, ticker: str, start: date, end: date) -> list[Bar]:
        if ticker not in SIM_UNIVERSE:
            return []
        base = D(SIM_UNIVERSE[ticker]["price"])
        adv = SIM_UNIVERSE[ticker]["adv"]
        out, d, i = [], start, 0
        while d <= end and d < self.market.clock.now().astimezone(NY).date():  # never return future bars
            if d.weekday() < 5:
                wiggle = Decimal(((i * 37) % 11) - 5) / Decimal("1000")
                c = (base * (1 + wiggle)).quantize(Decimal("0.01"))
                out.append(Bar(d, c, c * Decimal("1.01"), c * Decimal("0.99"), c, adv + ((i * 7919) % 100_000)))
                i += 1
            d += timedelta(days=1)
        return out

    def intraday_bars(self, ticker: str, start: datetime, end: datetime) -> list[Bar]:
        return []

    def health_check(self) -> ProviderStatus:
        self.status.status = "UNAVAILABLE" if self.market.failing else "HEALTHY"
        self.status.connection_verified = not self.market.failing
        return self.status


# ------------------------------------------------------------------------ broker
@dataclass
class _SimOrder:
    info: BrokerOrderInfo
    remaining: Decimal


class SimulatedBroker(PaperBrokerProvider):
    """In-memory paper broker with fault injection (timeouts, partial fills, rejections, halts)."""
    mode = "SIMULATION"

    def __init__(self, market: SimMarket, starting_cash: Decimal = Decimal("100000")):
        super().__init__("simulated_paper_broker")
        self.market = market
        self.cash = D(starting_cash)
        self.positions: dict[str, tuple[Decimal, Decimal]] = {}  # ticker -> (qty, avg)
        self.orders: dict[str, _SimOrder] = {}
        self.by_client: dict[str, str] = {}
        self.fills: list[BrokerFillInfo] = []
        self._ids = itertools.count(1)
        self._lock = threading.RLock()
        # fault injection knobs
        self.timeout_next_submit_after_accept = False
        self.timeout_next_submit_before_accept = False
        self.reject_next = False
        self.partial_fill_ratio: Decimal | None = None
        self.auto_fill = True
        self.submit_count = 0

    def get_account(self) -> BrokerAccount:
        with self._lock:
            mv = sum((q * self.market.prices[t] for t, (q, _) in self.positions.items()), Decimal("0"))
            return BrokerAccount("SIM-PAPER-ACCOUNT", "ACTIVE", self.cash, self.cash + mv, self.cash * 2, True, False)

    def list_positions(self) -> list[BrokerPosition]:
        with self._lock:
            return [BrokerPosition(t, q, a, q * self.market.prices[t], self.market.prices[t])
                    for t, (q, a) in self.positions.items() if q != 0]

    def list_open_orders(self) -> list[BrokerOrderInfo]:
        with self._lock:
            return [o.info for o in self.orders.values() if o.info.status in ("new", "accepted", "partially_filled")]

    def submit_order(self, *, client_order_id, ticker, side, qty, order_type, time_in_force, limit_price=None):
        with self._lock:
            self.submit_count += 1
            if self.timeout_next_submit_before_accept:
                self.timeout_next_submit_before_accept = False
                raise ProviderError("simulated timeout before broker accepted", ErrorClass.NETWORK_TIMEOUT)
            if client_order_id in self.by_client:
                raise ProviderError("client_order_id must be unique", ErrorClass.INVALID_INPUT, 422)
            oid = f"sim-ord-{next(self._ids)}"
            status = "accepted"
            if self.reject_next or ticker in self.market.halted and side == "buy":
                self.reject_next = False
                status = "rejected"
            info = BrokerOrderInfo(oid, client_order_id, ticker, side, D(qty), Decimal("0"), None, status,
                                   self.market.clock.now(), {"simulated": True, "label": SIM_LABEL})
            self.orders[oid] = _SimOrder(info, D(qty))
            self.by_client[client_order_id] = oid
            if status == "accepted" and self.auto_fill:
                self._try_fill(oid)
            if self.timeout_next_submit_after_accept:
                self.timeout_next_submit_after_accept = False
                raise ProviderError("simulated timeout after broker accepted", ErrorClass.NETWORK_TIMEOUT)
            return self._copy(info)

    @staticmethod
    def _copy(i: BrokerOrderInfo) -> BrokerOrderInfo:
        return BrokerOrderInfo(i.broker_order_id, i.client_order_id, i.ticker, i.side, i.qty, i.filled_qty,
                               i.filled_avg_price, i.status, i.submitted_at, dict(i.raw))

    def _try_fill(self, oid: str) -> None:
        o = self.orders[oid]
        t = o.info.ticker
        if t in self.market.halted or not self.market.is_open():
            return
        q = self.market.quote(t)
        px = q.ask if o.info.side == "buy" else q.bid
        qty = o.remaining
        if self.partial_fill_ratio is not None:
            qty = max(Decimal("1"), (o.remaining * self.partial_fill_ratio).to_integral_value())
            self.partial_fill_ratio = None
        self._fill(o, qty, px)

    def _fill(self, o: _SimOrder, qty: Decimal, px: Decimal) -> None:
        t, side = o.info.ticker, o.info.side
        cur_q, cur_a = self.positions.get(t, (Decimal("0"), Decimal("0")))
        if side == "buy":
            new_q = cur_q + qty
            self.positions[t] = (new_q, (cur_q * cur_a + qty * px) / new_q)
            self.cash -= qty * px
        else:
            self.positions[t] = (cur_q - qty, cur_a)
            self.cash += qty * px
        prev_val = (o.info.filled_avg_price or Decimal("0")) * o.info.filled_qty
        o.info.filled_qty += qty
        o.info.filled_avg_price = (prev_val + qty * px) / o.info.filled_qty
        o.remaining -= qty
        o.info.status = "filled" if o.remaining == 0 else "partially_filled"
        self.fills.append(BrokerFillInfo(f"sim-fill-{next(self._ids)}", o.info.broker_order_id, t, side, qty, px,
                                         self.market.clock.now(), {"simulated": True}))

    def process_pending(self) -> None:
        """Advance the simulated exchange: try to fill resting orders (e.g. after a halt lifts)."""
        with self._lock:
            for oid, o in self.orders.items():
                if o.info.status in ("accepted", "partially_filled") and o.remaining > 0:
                    self._try_fill(oid)

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrderInfo | None:
        with self._lock:
            oid = self.by_client.get(client_order_id)
            return self._copy(self.orders[oid].info) if oid else None

    def cancel_order(self, broker_order_id: str) -> None:
        with self._lock:
            o = self.orders[broker_order_id]
            if o.info.status in ("accepted", "partially_filled", "new"):
                o.info.status = "canceled"

    def fills_since(self, since: datetime) -> list[BrokerFillInfo]:
        with self._lock:
            return [f for f in self.fills if f.executed_at >= since]

    def get_asset(self, ticker: str) -> AssetInfo | None:
        u = SIM_UNIVERSE.get(ticker)
        if not u:
            return None
        return AssetInfo(ticker, u["name"], "SIMX", "us_equity", ticker not in self.market.halted, False, "active", u["sector"])

    def clock(self) -> MarketClock:
        now = self.market.clock.now()
        sess = nyse_sessions(now.astimezone(NY).date(), now.astimezone(NY).date() + timedelta(days=10))
        is_open = bool(sess) and sess[0].open_utc <= now < sess[0].close_utc
        nxt_open = next(s.open_utc for s in sess if s.open_utc > now)
        nxt_close = next(s.close_utc for s in sess if s.close_utc > now)
        return MarketClock(now, is_open, nxt_open, nxt_close)

    def calendar(self, start: date, end: date) -> list[CalendarDay]:
        return nyse_sessions(start, end)

    def health_check(self) -> ProviderStatus:
        self.status.status = "HEALTHY"
        self.status.connection_verified = True
        return self.status


# ------------------------------------------------------------------------ news / extraction / filings
class SimulatedNews(NewsProvider):
    mode = "SIMULATION"

    def __init__(self, clock: SimClock):
        super().__init__("simulated_news")
        self.clock = clock
        self.items: list[NewsItem] = []
        self.failing = False

    def publish(self, item: NewsItem) -> None:
        item.is_simulated = True
        self.items.append(item)

    def fetch_latest(self, since: datetime, symbols=None, limit: int = 50) -> list[NewsItem]:
        if self.failing:
            def boom():
                raise ProviderError("simulated news outage", ErrorClass.TEMPORARY_SERVER_FAILURE)
            return self.tracked(boom)
        now = self.clock.now()
        return self.tracked(lambda: [i for i in self.items
                                     if (i.published_at is None or since <= i.published_at <= now)
                                     and (not symbols or set(symbols) & set(i.symbols))][:limit])

    def health_check(self) -> ProviderStatus:
        self.status.status = "UNAVAILABLE" if self.failing else "HEALTHY"
        self.status.connection_verified = not self.failing
        return self.status


class SimulatedExtractor(ArticleExtractionProvider):
    mode = "SIMULATION"

    def __init__(self):
        super().__init__("simulated_extractor")
        self.pages: dict[str, ExtractedArticle] = {}

    def extract(self, url: str, allowed_domains: list[str]) -> ExtractedArticle:
        from anchorline.core.ssrf import validate_url

        validate_url(url, allowed_domains, resolve=False)
        page = self.pages.get(url)
        if page is None:
            return ExtractedArticle(url, url, 404, None, "", None, None, "", "FAILED", Decimal("0"))
        return page

    def health_check(self) -> ProviderStatus:
        self.status.status, self.status.connection_verified = "HEALTHY", True
        return self.status


class SimulatedFilings(RegulatoryFilingsProvider):
    mode = "SIMULATION"

    def __init__(self):
        super().__init__("simulated_sec_filings")
        self.filings: list[Filing] = []

    def recent_filings(self, tickers, forms=("8-K",), since=None) -> list[Filing]:
        return [f for f in self.filings if f.ticker in tickers and f.form in forms and (not since or f.filed_at >= since)]

    def ticker_map(self) -> dict[str, dict]:
        return {t: {"cik": f"999{i:07d}", "name": v["name"]} for i, (t, v) in enumerate(SIM_UNIVERSE.items())}

    def health_check(self) -> ProviderStatus:
        self.status.status, self.status.connection_verified = "HEALTHY", True
        return self.status


class SimulatedFundamentals(FundamentalsProvider):
    mode = "SIMULATION"

    def __init__(self):
        super().__init__("simulated_fundamentals")

    def fundamentals(self, ticker: str) -> dict:
        if ticker not in SIM_UNIVERSE or ticker == "SIMSPY":
            return {"available": False, "missing": ["revenue", "net_income", "analyst_expectations"]}
        return {"available": True, "data": {"revenue": {"value": "1500000000", "period_end": "2026-09-30",
                                                         "form": "10-Q", "fiscal_period": "2026Q3"},
                                             "net_income": {"value": "120000000", "period_end": "2026-09-30",
                                                            "form": "10-Q", "fiscal_period": "2026Q3"}},
                "missing": ["analyst_expectations"], "source": "SIMULATED fundamentals"}

    def health_check(self) -> ProviderStatus:
        self.status.status, self.status.connection_verified = "HEALTHY", True
        return self.status


# ------------------------------------------------------------------------ email
class SimulatedEmail(EmailProvider):
    mode = "SIMULATION"

    def __init__(self, clock: SimClock):
        super().__init__("simulated_email")
        self.clock = clock
        self.inbox: list[InboundEmail] = []
        self.sent: list[dict] = []
        self._sent_keys: dict[str, str] = {}
        self.fail_sends = 0

    def deliver(self, sender: str, subject: str, body: str, *, dkim="pass", spf="pass", dmarc="pass",
                message_id: str | None = None, display: str = "") -> InboundEmail:
        n = len(self.inbox) + 1
        m = InboundEmail(message_id or f"sim-msg-{n}", f"<sim-{n}@sim.example>", f"sim-thread-{n}", sender.lower(),
                         display, "anchorline-system@sim.example", subject, self.clock.now(), body,
                         {"spf": spf, "dkim": dkim, "dmarc": dmarc, "dkim_domain": sender.split("@")[-1].lower(),
                          "dmarc_from_domain": sender.split("@")[-1].lower()}, True)
        self.inbox.append(m)
        return m

    def fetch_new(self, cursor: str | None):
        start = int(cursor or 0)
        return self.tracked(lambda: (self.inbox[start:], str(len(self.inbox))))

    def send(self, to, subject, body, *, idempotency_key, in_reply_to=None) -> str:
        if idempotency_key in self._sent_keys:
            return self._sent_keys[idempotency_key]
        if self.fail_sends > 0:
            self.fail_sends -= 1
            raise ProviderError("simulated SMTP failure", ErrorClass.TEMPORARY_SERVER_FAILURE)
        mid = f"sim-sent-{len(self.sent) + 1}"
        self.sent.append({"to": to, "subject": subject, "body": body, "id": mid, "key": idempotency_key})
        self._sent_keys[idempotency_key] = mid
        return mid

    def health_check(self) -> ProviderStatus:
        self.status.status, self.status.connection_verified = "HEALTHY", True
        return self.status


# ------------------------------------------------------------------------ rule-based LLM
POSITIVE = ("beat", "beats", "raises", "raised", "record", "approval", "approved", "wins", "awarded", "contract",
            "partnership", "exceeds", "exceeded", "upgrade", "accelerat", "expands")
NEGATIVE = ("miss", "misses", "cuts", "lowers", "lowered", "recall", "investigation", "lawsuit", "downgrade",
            "decline", "loss", "resigns", "delay", "halts", "warning")
EVENT_KEYWORDS = [
    ("GUIDANCE_CHANGE", ("guidance", "outlook", "forecast")),
    ("EARNINGS", ("earnings", "quarter", "revenue", "eps", "results")),
    ("REGULATORY", ("fda", "approval", "regulator", "sec ", "clearance")),
    ("BUSINESS_CONTRACT", ("contract", "awarded", "order from", "agreement")),
    ("CORPORATE_TRANSACTION", ("acquire", "acquisition", "merger", "buyback")),
    ("MANAGEMENT_CHANGE", ("ceo", "cfo", "resign", "appoint")),
    ("PRODUCT_ANNOUNCEMENT", ("launch", "unveil", "product")),
]
_SENT = re.compile(r"(?<=[.!?])\s+")
_NUM = re.compile(r"(\$?\d[\d,]*(?:\.\d+)?\s?(?:%|percent|million|billion)?)", re.I)


def classify_event_type(text: str) -> str:
    low = text.lower()
    for et, kws in EVENT_KEYWORDS:
        if any(k in low for k in kws):
            return et
    return "OTHER"


def polarity(text: str) -> int:
    low = text.lower()
    return sum(low.count(p) for p in POSITIVE) - sum(low.count(n) for n in NEGATIVE)


class SimulatedLLM(LLMProvider):
    """Deterministic rule-based stand-in for an LLM. Labelled SIMULATION; supports fault injection:
    faults[task] in {"fail", "invalid_json", "invent_ticker", "invent_url", "invent_evidence", "overconfident"}."""
    mode = "SIMULATION"

    def __init__(self, name: str = "simulated_llm", model: str = "rule-based-sim-v1"):
        super().__init__(name)
        self.model = model
        self.faults: dict[str, str] = {}
        self.calls: list[str] = []

    def complete_json(self, system: str, user: str, *, max_tokens: int = 2000, task: str = "") -> LLMResult:
        req = json.loads(user)
        task = req["task"]
        self.calls.append(task)
        fault = self.faults.get(task)
        if fault == "fail":
            def boom():
                raise ProviderError("simulated LLM outage", ErrorClass.TEMPORARY_SERVER_FAILURE)
            return self.tracked(boom)
        out = getattr(self, f"_t_{task}")(req["input"])
        if fault == "invent_ticker" and isinstance(out, dict) and "ticker" in out:
            out["ticker"] = "FAKEX"
        if fault == "invent_url":
            out["citations_urls"] = ["https://made-up-news.example/story"]
        if fault == "invent_evidence":
            for k in ("supporting_evidence_ids", "evidence_ids"):
                if k in out:
                    out[k] = out[k] + ["ev_nonexistent"]
        if fault == "overconfident" and "uncertainty_level" in out:
            out["uncertainty_level"] = "LOW"
        text = "not json {" if fault == "invalid_json" else json.dumps(out, default=str)
        self._record_success(1)
        return LLMResult(text, self.name, self.model, len(user) // 4, len(text) // 4, 1, None)

    # ---- tasks
    def _t_fact_extraction(self, inp: dict) -> dict:
        facts, nums = [], []
        all_text = " ".join(e["text"] for e in inp["evidence"])
        for e in inp["evidence"][:3]:
            sents = [s for s in _SENT.split(e["text"]) if len(s.split()) >= 5][:2]
            for s in sents:
                facts.append({"statement": s, "evidence_ids": [e["evidence_id"]], "quote": s})
                for m in _NUM.findall(s)[:1]:
                    if any(ch.isdigit() for ch in m):
                        nums.append({"statement": s, "value": m.strip(), "evidence_ids": [e["evidence_id"]], "quote": s})
        return {"verified_facts": facts, "unverified_claims": [], "numerical_claims": nums,
                "company_entities": [inp["event"]["ticker"]], "event_timestamp": inp["evidence"][0].get("published_at"),
                "event_type": classify_event_type(inp["event"]["title"] + " " + all_text),
                "direct_evidence": [e["evidence_id"] for e in inp["evidence"]], "contradictions": [],
                "uncertainties": ["analyst expectations unavailable"]}

    def _t_research(self, inp: dict) -> dict:
        return {"event_summary": inp["title"], "verified_facts": inp["verified_facts"][:4],
                "affected_entities": [inp["ticker"]], "material_claims": [f["statement"] for f in inp["verified_facts"][:3]],
                "evidence_ids": inp["evidence_ids"], "uncertainties": ["market expectations unavailable"],
                "missing_information": inp.get("missing_data", [])}

    def _text(self, inp: dict) -> str:
        return inp["title"] + " " + " ".join(f["statement"] for f in inp["verified_facts"])

    def _t_financial(self, inp: dict) -> dict:
        p = polarity(self._text(inp))
        sig = "HIGH" if abs(p) >= 2 else "MEDIUM" if abs(p) == 1 else "LOW"
        return {"financial_significance": sig, "expected_business_impact":
                f"Event polarity score {p}; impact assessed from verified facts only.",
                "supporting_evidence": inp["evidence_ids"], "assumptions": ["reported figures are final"],
                "contradictory_evidence": [], "missing_data": ["analyst_expectations"],
                "uncertainty_level": "MEDIUM", "short_term_vs_long_term": "short-term catalyst; long-term effect uncertain"}

    def _t_market(self, inp: dict) -> dict:
        ms = inp["market_snapshot"]
        chg = D(ms.get("session_change_pct") or "0")
        p = polarity(self._text(inp))
        liq = "ADEQUATE" if inp["liquidity_context"].get("adequate") else (
            "INSUFFICIENT_DATA" if inp["liquidity_context"].get("insufficient_data") else "LIMITED")
        priced = "LIKELY" if abs(chg) >= 8 else "PARTIAL" if abs(chg) >= 4 else "UNLIKELY"
        return {"observed_price_reaction": f"session change {chg}% vs previous close",
                "market_context": f"benchmark change {inp['market_context'].get('benchmark_change_pct')}%",
                "liquidity_assessment": liq, "possible_pricing_in": priced,
                "directional_hypothesis": "UP" if p > 0 else "DOWN" if p < 0 else "NEUTRAL",
                "evidence_ids": inp["evidence_ids"], "uncertainty_level": "MEDIUM"}

    def _t_ai_risk(self, inp: dict) -> dict:
        return {"downside_risks": ["catalyst may already be priced in", "broad market reversal"],
                "conflicting_information": [], "execution_limitations": [],
                "uncertainties": ["no analyst consensus available"], "challenged_assumptions": [],
                "thesis_invalidation_conditions": ["verified report contradicting the catalyst",
                                                   "price falls below pre-announcement level"],
                "risk_level": "MEDIUM"}

    def _t_decision(self, inp: dict) -> dict:
        ev, fin, mkt, risk = inp["event"], inp["financial"], inp["market"], inp["ai_risk"]
        go = (mkt["directional_hypothesis"] == "UP" and fin["financial_significance"] in ("HIGH", "MEDIUM")
              and mkt["possible_pricing_in"] != "LIKELY" and mkt["liquidity_assessment"] == "ADEQUATE")
        sig_score = {"HIGH": 90, "MEDIUM": 70, "LOW": 40, "NOT_MATERIAL": 10}[fin["financial_significance"]]
        prev = inp.get("critic_feedback")
        return {
            "event_id": ev["event_id"], "ticker": ev["ticker"],
            "proposed_action": "OPEN_LONG_CANDIDATE" if go else ("MONITOR" if fin["financial_significance"] != "LOW" else "SKIP"),
            "event_summary": ev["title"],
            "decision_rationale": (f"{ev['title']}. Financial significance {fin['financial_significance']}, market "
                                   f"hypothesis {mkt['directional_hypothesis']}, pricing-in {mkt['possible_pricing_in']}, "
                                   f"liquidity {mkt['liquidity_assessment']}." + (" Revised after critic review." if prev else "")),
            "supporting_evidence_ids": ev["evidence_ids"], "contradictory_evidence_ids": [],
            "material_claims": ev["verified_facts"][:2], "directional_hypothesis": mkt["directional_hypothesis"],
            "proposed_holding_period_sessions": 2, "thesis_invalidation_conditions": risk["thesis_invalidation_conditions"],
            "uncertainty_level": "MEDIUM", "missing_data": ev.get("missing_data", []),
            "suggested_position_size_pct": "8",
            "rubric_inputs": {"financial_significance": sig_score,
                              "market_context": 80 if mkt["possible_pricing_in"] == "UNLIKELY" else 55,
                              "risk_reward": 75 if go else 40},
            "citations_urls": [e["url"] for e in ev["evidence"]],
        }

    def _t_critic(self, inp: dict) -> dict:
        d, known = inp["decision"], set(inp["known_evidence_ids"])
        issues, unsupported = [], []
        missing_ev = [e for e in d["supporting_evidence_ids"] if e not in known]
        if missing_ev:
            unsupported.append(f"unknown evidence ids {missing_ev}")
        if d["ticker"] != inp["event_ticker"]:
            issues.append("ticker does not match the verified event")
        if d["proposed_action"] == "OPEN_LONG_CANDIDATE" and d["uncertainty_level"] == "LOW" and (d["missing_data"] or inp.get("missing_data")):
            issues.append("excessive certainty while market expectations are unavailable")
            verdict = "REVISE"
        else:
            verdict = "PASS"
        if issues and verdict != "REVISE" or unsupported:
            verdict = "REJECT"
        return {"verdict": verdict, "material_issues": issues, "unsupported_claims": unsupported,
                "evidence_conflicts": [], "missing_information": ["analyst expectations"],
                "suggested_corrections": ["lower stated certainty"] if verdict == "REVISE" else [],
                "review_summary": f"Simulated critic verdict {verdict}."}

    def _t_thesis(self, inp: dict) -> dict:
        new = inp.get("new_evidence", [])
        if not new:
            return {"status": "INSUFFICIENT_NEW_EVIDENCE", "evidence_ids": [], "explanation": "no new verified evidence"}
        p = sum(polarity(e["text"]) for e in new)
        st = "THESIS_INVALIDATED" if p <= -2 else "THESIS_WEAKENED" if p < 0 else "THESIS_VALID"
        return {"status": st, "evidence_ids": [e["evidence_id"] for e in new], "explanation": f"new evidence polarity {p}"}

    def _t_email_intent(self, inp: dict) -> dict:
        from anchorline.engines.email.parser import rule_based_parse

        return rule_based_parse(inp["subject"], inp["body"])

    def _t_report_narrative(self, inp: dict) -> dict:
        return {"narrative": inp["deterministic_summary"]}

    def health_check(self) -> ProviderStatus:
        self.status.status, self.status.connection_verified = "HEALTHY", True
        return self.status


@dataclass
class SimulationWorld:
    clock: SimClock
    market: SimMarket
    broker: SimulatedBroker
    market_data: SimulatedMarketData
    news: SimulatedNews
    extractor: SimulatedExtractor
    filings: SimulatedFilings
    fundamentals: SimulatedFundamentals
    email: SimulatedEmail
    llm_primary: SimulatedLLM
    llm_secondary: SimulatedLLM
    extra: dict = field(default_factory=dict)


def build_world(now: datetime | None = None) -> SimulationWorld:
    clock = SimClock(now)
    market = SimMarket(clock)
    return SimulationWorld(
        clock=clock, market=market, broker=SimulatedBroker(market), market_data=SimulatedMarketData(market),
        news=SimulatedNews(clock), extractor=SimulatedExtractor(), filings=SimulatedFilings(),
        fundamentals=SimulatedFundamentals(), email=SimulatedEmail(clock),
        llm_primary=SimulatedLLM("simulated_llm_primary"), llm_secondary=SimulatedLLM("simulated_llm_secondary", "rule-based-critic-sim-v1"),
    )


__all__ = ["build_world", "SimulationWorld", "SIM_UNIVERSE", "SIM_LABEL", "nyse_sessions", "utcnow"]
