"""News layer with domain whitelist filtering.

Fetches market news for watchlist tickers via Polygon.io.
Filters by user-defined trusted sources (global + per-ticker).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from polygon import RESTClient

from robin.config import AppConfig, Secrets, get_config, get_secrets


@dataclass
class Article:
    title: str
    source: str
    url: str
    summary: str
    published: str
    tickers: list[str] = field(default_factory=list)


class NewsClient:
    """Polygon.io news client with whitelist filtering."""

    def __init__(self, cfg: AppConfig | None = None, secrets: Secrets | None = None):
        self._cfg = cfg or get_config()
        self._secrets = secrets or get_secrets()
        self._client = RESTClient(api_key=self._secrets.polygon_api_key)
        self._news_cfg = self._cfg.news

    def _is_whitelisted(self, source_domain: str, ticker: str | None = None) -> bool:
        """Check if a source domain passes the whitelist filter."""
        domain = source_domain.lower().strip()

        # Check ticker-specific whitelist first
        if ticker and ticker in self._news_cfg.ticker_whitelist:
            ticker_sources = [d.lower() for d in self._news_cfg.ticker_whitelist[ticker]]
            if domain in ticker_sources:
                return True

        # Check global whitelist
        global_sources = [d.lower() for d in self._news_cfg.global_whitelist]
        if not global_sources:
            return True  # no whitelist = allow all
        return domain in global_sources

    def _extract_domain(self, url: str) -> str:
        """Extract domain from a URL or publisher name."""
        if "://" in url:
            from urllib.parse import urlparse
            parsed = urlparse(url)
            domain = parsed.hostname or ""
            # Strip www. prefix
            if domain.startswith("www."):
                domain = domain[4:]
            return domain
        return url.lower().strip()

    def fetch_news(
        self,
        tickers: list[str],
        limit: int | None = None,
    ) -> list[Article]:
        """Fetch news for given tickers, filtered by whitelist."""
        limit = limit or self._news_cfg.max_articles_per_cycle
        all_articles: list[Article] = []

        for ticker in tickers:
            try:
                results = self._client.list_ticker_news(
                    ticker=ticker,
                    limit=limit * 3,  # over-fetch to compensate for whitelist filtering
                )
                for item in results:
                    source_url = getattr(item, "article_url", "") or ""
                    publisher = getattr(item, "publisher", None)
                    source_name = ""
                    if publisher:
                        source_name = (
                            getattr(publisher, "homepage_url", "")
                            or getattr(publisher, "name", "")
                            or ""
                        )

                    domain = self._extract_domain(source_name or source_url)

                    if not self._is_whitelisted(domain, ticker):
                        continue

                    article_tickers = []
                    for t in getattr(item, "tickers", []) or []:
                        article_tickers.append(t)

                    all_articles.append(Article(
                        title=getattr(item, "title", "") or "",
                        source=domain or source_name,
                        url=source_url,
                        summary=getattr(item, "description", "") or "",
                        published=str(getattr(item, "published_utc", "")),
                        tickers=article_tickers,
                    ))
            except Exception as e:
                # Non-critical: log and continue with other tickers
                print(f"[news] Failed to fetch news for {ticker}: {e}")
                continue

        # Deduplicate by URL and limit
        seen_urls: set[str] = set()
        unique: list[Article] = []
        for a in all_articles:
            if a.url not in seen_urls:
                seen_urls.add(a.url)
                unique.append(a)

        return unique[:limit]

    def format_for_context(self, articles: list[Article]) -> str:
        """Format articles as a text block for LLM context."""
        if not articles:
            return "No recent news from whitelisted sources."

        lines = ["## Recent News\n"]
        for i, a in enumerate(articles, 1):
            tickers_str = ", ".join(a.tickers) if a.tickers else "general"
            lines.append(
                f"{i}. **{a.title}** ({a.source}, {a.published[:10]})\n"
                f"   Tickers: {tickers_str}\n"
                f"   {a.summary[:300]}\n"
            )
        return "\n".join(lines)
