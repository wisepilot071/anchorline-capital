"""Descriptive analysis of completed exchange bars, independent of trade approval."""
from datetime import datetime, timedelta
from math import isfinite


def window(bars, dates, feed):
    missing = {"available": False, "status": "INCOMPLETE"}
    rows = sorted((b for b in bars if b.day in dates), key=lambda b: b.day)
    if len(set(dates)) != 7 or [b.day for b in rows] != dates:
        return missing
    for b in rows:
        if (not all(isfinite(p) and p > 0 for p in (b.low, b.open, b.close, b.high, b.volume))
                or not b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high):
            return missing
    return {"available": True, "daily_feed": feed, "dates": [d.isoformat() for d in dates],
            "high": float(max(b.high for b in rows)), "low": float(min(b.low for b in rows)),
            "closes": [float(b.close) for b in rows],
            "change_pct": round(float(rows[-1].close / rows[0].open - 1) * 100, 3)}


def assess(levels, tape, now, is_open):
    if not levels.get("available"):
        return {"available": False, "status": "INCOMPLETE"}
    high = levels["high"]
    result = dict(levels, status="WAITING")
    if not is_open:
        price = levels["closes"][-1]
        return dict(result, status="PRIOR_CLOSE", price=price, gap_pct=round((price / high - 1)*100, 3))
    bars = tape.get("recent_minutes", [])[-7:]
    if not bars:
        return result
    times = [datetime.fromisoformat(b["time"].replace("Z", "+00:00")) for b in bars]
    if (not 60 <= (now - times[-1]).total_seconds() <= 180
            or any(t.second or t.microsecond for t in times)
            or any(not isfinite(b[k]) or b[k] <= 0 for b in bars for k in ("close", "volume"))):
        return result
    price = bars[-1]["close"]
    status = "ABOVE" if price > high else "NEAR" if price >= high * .99 else "BELOW"
    ratio = None
    if len(bars) == 7 and all(b - a == timedelta(minutes=1) for a, b in zip(times, times[1:])):
        ratio = sum(b["volume"] for b in bars[-2:]) * 5 / (2 * sum(b["volume"] for b in bars[:5]))
        if ratio >= 1.5 and min(price, bars[-2]["close"]) > high:
            status = "CONFIRMED"
    return dict(result, status=status, price=price, last_bar=bars[-1]["time"], minute_feed=tape.get("feed"),
                gap_pct=round((price / high - 1)*100, 3), volume_ratio=ratio)
