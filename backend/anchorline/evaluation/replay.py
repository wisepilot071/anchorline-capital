"""Historical replay framework (spec 39) — optional, and kept strictly apart from the deterministic
simulation and from the live paper pilot. Every result it produces is labelled HISTORICAL_EVALUATION.

Guards against the classic backtest errors:
  * look-ahead / future-news leakage  -> PointInTimeStore only serves items with timestamp <= as_of
                                          (and raises LookAheadError on any attempt to read beyond it)
  * future-price leakage + unrealistic fills -> FillModel fills at the OPEN of the first bar that starts
                                          strictly after the decision time, plus adverse slippage, capped
                                          by a share of that bar's volume (partial fills); never the bar
                                          the decision was made in, never the close that prompted it
  * duplicate catalyst counting        -> dedupe_catalysts() keeps one event per fingerprint
  * survivor-only selection            -> universe_as_of() uses listing/delisting dates, so instruments
                                          that later disappeared are still in the historical universe

Layer ablation (baseline headline, + verification, + enrichment, + critic, + scoring) measures
factual accuracy and decision quality SEPARATELY from simulated returns; it never assumes that more
layers help — each layer's incremental value is reported, including when it is zero or negative.

No genuine historical dataset ships with the repository (none can be obtained without provider
credentials); the framework loads point-in-time data from files the operator supplies.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Callable, Iterable

LABEL = "HISTORICAL_EVALUATION"


class LookAheadError(RuntimeError):
    """Raised when evaluation code asks for data from the future of the current as-of time."""


@dataclass(frozen=True)
class NewsItem:
    published_at: datetime
    ticker: str
    headline: str
    source: str
    fingerprint: str
    payload: dict = field(default_factory=dict, compare=False, hash=False)


@dataclass(frozen=True)
class Bar:
    ticker: str
    start: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int


@dataclass(frozen=True)
class Listing:
    ticker: str
    listed: date
    delisted: date | None = None


class PointInTimeStore:
    def __init__(self, news: Iterable[NewsItem], bars: Iterable[Bar]):
        self._news = sorted(news, key=lambda n: n.published_at)
        self._bars: dict[str, list[Bar]] = {}
        for b in sorted(bars, key=lambda b: b.start):
            self._bars.setdefault(b.ticker, []).append(b)
        self.as_of: datetime | None = None

    def advance(self, t: datetime) -> None:
        if self.as_of is not None and t < self.as_of:
            raise LookAheadError("replay time can only move forward")
        self.as_of = t

    def _check(self, until: datetime | None) -> datetime:
        if self.as_of is None:
            raise LookAheadError("advance() must be called before reading data")
        if until is not None and until > self.as_of:
            raise LookAheadError(f"requested data until {until.isoformat()} beyond as-of {self.as_of.isoformat()}")
        return until or self.as_of

    def news(self, until: datetime | None = None) -> list[NewsItem]:
        t = self._check(until)
        return [n for n in self._news if n.published_at <= t]

    def bars(self, ticker: str, until: datetime | None = None) -> list[Bar]:
        """Only bars that have fully completed by the as-of time (a bar's close is not known at its start)."""
        t = self._check(until)
        out = []
        for b in self._bars.get(ticker, []):
            nxt = self._next_start(ticker, b)
            if nxt is not None and nxt <= t:
                out.append(b)
        return out

    def _next_start(self, ticker: str, bar: Bar) -> datetime | None:
        seq = self._bars.get(ticker, [])
        i = seq.index(bar)
        return seq[i + 1].start if i + 1 < len(seq) else None

    def future_bars_for_fill(self, ticker: str) -> list[Bar]:
        """For the fill model only: bars starting strictly after as-of. Never exposed to decision code."""
        t = self._check(None)
        return [b for b in self._bars.get(ticker, []) if b.start > t]


@dataclass
class Fill:
    ticker: str
    side: str
    requested_qty: int
    filled_qty: int
    price: Decimal | None
    bar_start: datetime | None
    note: str


@dataclass
class FillModel:
    slippage_bps: Decimal = Decimal("10")
    max_volume_share: Decimal = Decimal("0.01")

    def fill(self, store: PointInTimeStore, ticker: str, side: str, qty: int) -> Fill:
        nxt = store.future_bars_for_fill(ticker)
        if not nxt:
            return Fill(ticker, side, qty, 0, None, None, "no later bar: unfilled")
        b = nxt[0]
        cap = int(Decimal(b.volume) * self.max_volume_share)
        filled = min(qty, cap)
        if filled <= 0:
            return Fill(ticker, side, qty, 0, None, b.start, "volume cap: unfilled")
        adj = self.slippage_bps / Decimal(10000)
        px = b.open * (1 + adj) if side == "buy" else b.open * (1 - adj)
        note = "filled at next bar open with adverse slippage" + (" (partial: volume cap)" if filled < qty else "")
        return Fill(ticker, side, qty, filled, px.quantize(Decimal("0.0001")), b.start, note)


def dedupe_catalysts(items: Iterable[NewsItem]) -> list[NewsItem]:
    """One catalyst per fingerprint (earliest report wins); syndicated copies are not new evidence."""
    seen: dict[str, NewsItem] = {}
    for n in sorted(items, key=lambda n: n.published_at):
        seen.setdefault(n.fingerprint, n)
    return list(seen.values())


def universe_as_of(listings: Iterable[Listing], d: date) -> list[str]:
    return sorted(l.ticker for l in listings if l.listed <= d and (l.delisted is None or d < l.delisted))


# ------------------------------------------------------------------ layer ablation

@dataclass(frozen=True)
class LabelledCase:
    """A historical catalyst with ground truth established after the fact by a reviewer."""
    case_id: str
    headline: str
    claims_true: bool          # were the article's material claims factually correct?
    should_trade: bool         # reviewer's after-the-fact label for a sound trade decision
    realized_return: Decimal | None = None
    features: dict = field(default_factory=dict, compare=False, hash=False)


Layer = Callable[[LabelledCase, bool], bool]   # (case, decision_so_far) -> decision


def ablation(cases: list[LabelledCase], layers: list[tuple[str, Layer]]) -> dict:
    """Run cumulative configurations (baseline, baseline+L1, ...). Report factual accuracy (did the system
    act only on true claims?), decision precision/recall against reviewer labels, and — separately —
    average realized return of acted-on cases. Incremental deltas are reported as measured."""
    if not layers:
        raise ValueError("at least a baseline layer is required")
    results, prev = [], None
    for k in range(1, len(layers) + 1):
        name = " + ".join(n for n, _ in layers[:k])
        acted = []
        for c in cases:
            decision = True
            for _, layer in layers[:k]:
                decision = layer(c, decision)
            if decision:
                acted.append(c)
        tp = sum(1 for c in acted if c.should_trade)
        pos = sum(1 for c in cases if c.should_trade)
        rets = [c.realized_return for c in acted if c.realized_return is not None]
        row = {
            "configuration": name, "label": LABEL, "cases": len(cases), "acted": len(acted),
            "factual_accuracy_of_acted": round(sum(c.claims_true for c in acted) / len(acted), 4) if acted else None,
            "decision_precision": round(tp / len(acted), 4) if acted else None,
            "decision_recall": round(tp / pos, 4) if pos else None,
            "avg_return_of_acted": str((sum(rets) / len(rets)).quantize(Decimal("0.0001"))) if rets else None,
            "return_sample_size": len(rets),
        }
        if prev:
            row["incremental"] = {k2: (None if row[k2] is None or prev[k2] is None else round(row[k2] - prev[k2], 4))
                                  for k2 in ("factual_accuracy_of_acted", "decision_precision", "decision_recall")}
        results.append(row)
        prev = row
    return {"label": LABEL, "note": "Historical evaluation only; never merged with simulation or paper results.",
            "sufficient_data": len(cases) >= 30, "results": results}


def load_jsonl(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]
