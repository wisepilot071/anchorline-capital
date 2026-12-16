"""Presentation rules shared by the scheduled paper reports."""
import re
from decimal import Decimal
from zoneinfo import ZoneInfo

from anchorline.core.util import NY

SIGN_OFF = "Thank you,\nAnchorline Capital"


def report_zone(prefs):
    return ZoneInfo("Asia/Kolkata") if prefs.get("zone") == "IST" else NY


def greeting(now, prefs):
    hour = now.astimezone(report_zone(prefs)).hour
    return "Good morning," if hour < 12 else "Good evening,"


def usd(value):
    if value is None:
        return "unavailable"
    value = Decimal(value)
    return ("−" if value < 0 else "") + f"${abs(value):,.2f}"


def summary_text(prefs, gains, losses, equity, cash, *, fees=0, closing=False):
    net = gains + losses - fees
    period = "Today" if closing else "During this reporting period"
    costs = f" after {usd(fees)} in fees" if fees else ""
    if prefs.get("tone") == "brief":
        return (f"Gains {usd(gains)} · Losses {usd(abs(losses))} · Net {usd(net)}{costs}\n"
                f"Paper portfolio {usd(equity)} · Available cash {usd(cash)}")
    result = f"a net {'gain' if net>0 else 'loss'} of {usd(abs(net))}" if net else "a flat result"
    if not gains and not losses and not fees:
        opening = f"{period}, we recorded no realized gains or losses."
    else:
        opening = (f"{period}, we realized {usd(gains)} in gains and {usd(abs(losses))} in losses, "
                   f"for {result}{costs}.")
    return f"{opening}\nThe paper portfolio is worth {usd(equity)}, with {usd(cash)} in available cash."


def without_links(text):
    # Keep the trade reasoning, including when input text contains a pasted source URL.
    return " ".join(re.sub(r"(?:https?://|www\.)\S+", "", text or "", flags=re.I).split())
