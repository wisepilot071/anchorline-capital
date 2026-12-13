"""Spec 39: the historical replay framework's leakage guards and ablation reporting."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from anchorline.evaluation.replay import (
    LABEL, Bar, FillModel, LabelledCase, Listing, LookAheadError, NewsItem, PointInTimeStore, ablation,
    dedupe_catalysts, universe_as_of,
)

T0 = datetime(2025, 3, 3, 14, 30, tzinfo=timezone.utc)


def bars(n=4, vol=100_000):
    return [Bar("XYZ", T0 + timedelta(minutes=5 * i), Decimal(100 + i), Decimal(101 + i), Decimal(99 + i), Decimal("100.5") + i, vol)
            for i in range(n)]


def store():
    news = [NewsItem(T0 + timedelta(minutes=2), "XYZ", "XYZ beats", "wire", "fp1"),
            NewsItem(T0 + timedelta(minutes=12), "XYZ", "XYZ guidance", "wire", "fp2")]
    return PointInTimeStore(news, bars())


def test_future_news_is_invisible_and_explicit_future_reads_raise():
    s = store()
    s.advance(T0 + timedelta(minutes=5))
    assert [n.fingerprint for n in s.news()] == ["fp1"]
    with pytest.raises(LookAheadError):
        s.news(until=T0 + timedelta(minutes=30))
    with pytest.raises(LookAheadError):
        s.advance(T0)  # time never moves backwards


def test_reading_before_advance_is_refused():
    with pytest.raises(LookAheadError):
        store().news()


def test_only_completed_bars_are_visible():
    s = store()
    s.advance(T0 + timedelta(minutes=7))  # bar 0 complete (bar 1 started at +5), bar 1 still forming
    assert [b.start for b in s.bars("XYZ")] == [T0]


def test_fill_uses_next_bar_open_with_adverse_slippage_never_current_bar():
    s = store()
    s.advance(T0 + timedelta(minutes=6))
    f = FillModel(slippage_bps=Decimal("10")).fill(s, "XYZ", "buy", 50)
    assert f.bar_start == T0 + timedelta(minutes=10)
    assert f.price == Decimal("102.1020")  # open 102 * 1.001
    sell = FillModel(slippage_bps=Decimal("10")).fill(s, "XYZ", "sell", 50)
    assert sell.price < Decimal("102")


def test_fill_is_partial_under_volume_cap_and_unfilled_without_later_bar():
    s = PointInTimeStore([], bars(vol=1000))
    s.advance(T0 + timedelta(minutes=1))
    f = FillModel(max_volume_share=Decimal("0.01")).fill(s, "XYZ", "buy", 50)
    assert (f.filled_qty, "partial" in f.note) == (10, True)
    s.advance(T0 + timedelta(hours=2))
    assert FillModel().fill(s, "XYZ", "buy", 5).filled_qty == 0


def test_duplicate_catalysts_count_once():
    a = NewsItem(T0, "XYZ", "XYZ beats", "wire", "same")
    b = NewsItem(T0 + timedelta(minutes=3), "XYZ", "XYZ beats (syndicated)", "aggregator", "same")
    assert dedupe_catalysts([b, a]) == [a]


def test_universe_includes_later_delisted_names():
    ls = [Listing("OLD", date(2010, 1, 1), date(2025, 6, 1)), Listing("NEW", date(2025, 4, 1)), Listing("XYZ", date(2015, 1, 1))]
    assert universe_as_of(ls, date(2025, 3, 3)) == ["OLD", "XYZ"]
    assert universe_as_of(ls, date(2025, 7, 1)) == ["NEW", "XYZ"]


def test_ablation_reports_quality_separately_and_shows_non_improving_layers():
    cases = [LabelledCase(f"c{i}", "h", claims_true=i % 3 != 0, should_trade=i % 2 == 0,
                          realized_return=Decimal("0.01") if i % 2 == 0 else Decimal("-0.01")) for i in range(12)]
    layers = [("headline", lambda c, d: True),
              ("verification", lambda c, d: d and c.claims_true),
              ("useless_layer", lambda c, d: d)]
    out = ablation(cases, layers)
    assert out["label"] == LABEL and out["sufficient_data"] is False
    base, ver, useless = out["results"]
    assert base["factual_accuracy_of_acted"] < ver["factual_accuracy_of_acted"] == 1.0
    assert useless["incremental"] == {"factual_accuracy_of_acted": 0.0, "decision_precision": 0.0, "decision_recall": 0.0}
    assert all(r["label"] == LABEL for r in out["results"])
