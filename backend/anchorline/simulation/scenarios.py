"""Simulation scenario helpers: fictional SIM* companies and .example publishers only.

Nothing here is presented as real market data or real news; every item is flagged is_simulated.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from anchorline.core.util import new_id
from anchorline.providers.base import ExtractedArticle, NewsItem

PUBLISHERS = {
    "sim-sec.example": "SIMULATED Regulator",
    "sim-wire.example": "SIMULATED Corporate Wire",
    "sim-financial-daily.example": "SIMULATED Financial Daily",
    "sim-syndicate.example": "SIMULATED Syndicate Network",
    "sim-markets-journal.example": "SIMULATED Markets Journal",
    "sim-blog.example": "SIMULATED Stock Blog",
}

FILLER = (" Management said the company would provide further details at its scheduled investor call. Analysts "
          "covering the company were not immediately available for comment on the announcement. The company noted "
          "that the information was disclosed in accordance with its continuous disclosure obligations. Shares of the "
          "company are listed on a simulated exchange used only for testing purposes in this environment. The "
          "statement also reiterated the company's existing capital allocation framework and dividend policy. ")


def publish_story(world, ticker: str, headline: str, facts: str, *, domains: list[str], minutes_ago: int = 20,
                  body_words: int = 150, symbols: list[str] | None = None, published_at: datetime | None = None,
                  vary: bool = True) -> list[str]:
    """Publish the same event from several publishers (each with its own full-text page)."""
    urls = []
    base_time = published_at or (world.clock.now() - timedelta(minutes=minutes_ago))
    for i, dom in enumerate(domains):
        slug = new_id("story")[-10:]
        url = f"https://{dom}/news/{ticker.lower()}-{slug}"
        lead = facts if not vary else (facts if i == 0 else f"{facts} The report was confirmed by {PUBLISHERS.get(dom, dom)}.")
        text = lead
        while len(text.split()) < body_words:
            text += FILLER
        pub = base_time + timedelta(minutes=i)
        world.extractor.pages[url] = ExtractedArticle(url, url, 200, headline, text, "Simulation Desk", pub, dom, "OK",
                                                      Decimal("0.9"))
        world.news.publish(NewsItem(provider="simulated_news", provider_article_id=slug, url=url, headline=headline,
                                    summary=facts[:200], content="", author="Simulation Desk",
                                    publisher_name=PUBLISHERS.get(dom, dom), publisher_domain=dom, published_at=pub,
                                    updated_at=None, symbols=symbols if symbols is not None else [ticker]))
        urls.append(url)
    return urls


def positive_earnings(world, ticker: str = "SIMNV", **kw) -> list[str]:
    return publish_story(
        world, ticker, f"{ticker} beats quarterly earnings estimates and raises full-year guidance",
        f"{ticker} reported quarterly revenue of $2.4 billion, up 18% from a year earlier, and raised its full-year "
        f"revenue guidance to $9.8 billion. The company said record demand for its data-centre products drove the beat.",
        domains=kw.pop("domains", ["sim-wire.example", "sim-financial-daily.example", "sim-markets-journal.example"]), **kw)
