"""News layer with domain whitelist filtering and provider rotation.

Fetches market news via multiple providers (Polygon.io, NewsAPI.org)
and rotates between them to avoid throttling any single source.
Filters by user-defined trusted sources (global + per-ticker).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from time import sleep
from urllib.parse import urlparse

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
    """Multi-provider news client with whitelist filtering and rotation."""

    def __init__(self, cfg: AppConfig | None = None, secrets: Secrets | None = None):
        self._cfg = cfg or get_config()
        self._secrets = secrets or get_secrets()
        self._news_cfg = self._cfg.news
        self._cycle_count = 0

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
            parsed = urlparse(url)
            domain = parsed.hostname or ""
            if domain.startswith("www."):
                domain = domain[4:]
            return domain
        return url.lower().strip()

    # -------------------------------------------------------------------
    # Provider: Polygon.io
    # -------------------------------------------------------------------

    def _fetch_polygon(self, tickers: list[str], limit: int) -> list[Article]:
        from polygon import RESTClient

        client = RESTClient(api_key=self._secrets.polygon_api_key)
        articles: list[Article] = []

        for ticker in tickers:
            try:
                results = client.list_ticker_news(
                    ticker=ticker,
                    limit=limit,  # one page only — avoids pagination API calls
                )
                count = 0
                for item in results:
                    if count >= limit:
                        break
                    count += 1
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

                    article_tickers = list(getattr(item, "tickers", []) or [])
                    articles.append(Article(
                        title=getattr(item, "title", "") or "",
                        source=domain or source_name,
                        url=source_url,
                        summary=getattr(item, "description", "") or "",
                        published=str(getattr(item, "published_utc", "")),
                        tickers=article_tickers,
                    ))
            except Exception as e:
                print(f"[news:polygon] Failed for {ticker}: {e}")
                continue

            # Rate limit: sleep between ticker requests
            sleep(self._POLYGON_REQUEST_DELAY)

        return articles

    # -------------------------------------------------------------------
    # Provider: NewsAPI.org
    # -------------------------------------------------------------------

    def _fetch_newsapi(self, tickers: list[str], limit: int) -> list[Article]:
        import httpx

        api_key = self._secrets.newsapi_api_key
        if not api_key:
            return []

        articles: list[Article] = []
        # NewsAPI allows comma-separated query
        query = " OR ".join(tickers)
        # Build domain whitelist for NewsAPI's domains param
        domains = ",".join(self._news_cfg.global_whitelist) if self._news_cfg.global_whitelist else ""

        try:
            params = {
                "q": query,
                "apiKey": api_key,
                "language": "en",
                "sortBy": "publishedAt",
                "pageSize": limit * 3,
            }
            if domains:
                params["domains"] = domains

            resp = httpx.get("https://newsapi.org/v2/everything", params=params, timeout=15)
            resp.raise_for_status()
            data = resp.json()

            for item in data.get("articles", []):
                source_name = item.get("source", {}).get("name", "")
                url = item.get("url", "")
                domain = self._extract_domain(url or source_name)

                if not self._is_whitelisted(domain):
                    continue

                # Match tickers mentioned in title/description
                text = (item.get("title", "") + " " + item.get("description", "")).upper()
                matched_tickers = [t for t in tickers if t in text]

                articles.append(Article(
                    title=item.get("title", ""),
                    source=domain or source_name,
                    url=url,
                    summary=item.get("description", "") or "",
                    published=item.get("publishedAt", "")[:19],
                    tickers=matched_tickers,
                ))
        except Exception as e:
            print(f"[news:newsapi] Failed: {e}")

        return articles

    # -------------------------------------------------------------------
    # Rotation logic
    # -------------------------------------------------------------------

    def _get_providers(self) -> list[str]:
        """Return available providers based on configured API keys."""
        providers = []
        if self._secrets.polygon_api_key:
            providers.append("polygon")
        if self._secrets.newsapi_api_key:
            providers.append("newsapi")
        if not providers:
            providers.append("polygon")  # fallback even without key (will error gracefully)
        return providers

    # Polygon free tier: 5 req/min. Cap tickers per cycle and add delay.
    _POLYGON_MAX_TICKERS = 1
    _POLYGON_REQUEST_DELAY = 3.0  # seconds between ticker requests

    def fetch_news(
        self,
        tickers: list[str],
        limit: int | None = None,
    ) -> list[Article]:
        """Fetch news, rotating provider each cycle to avoid throttling."""
        limit = limit or self._news_cfg.max_articles_per_cycle
        providers = self._get_providers()

        # Rotate: pick provider based on cycle count
        provider = providers[self._cycle_count % len(providers)]
        self._cycle_count += 1

        if provider == "newsapi":
            # NewsAPI handles all tickers in one OR query — no rate limit issue
            articles = self._fetch_newsapi(tickers, limit)
        else:
            # Polygon: cap to N tickers per cycle, rotating through the full list
            if len(tickers) > self._POLYGON_MAX_TICKERS:
                offset = (self._cycle_count - 1) % len(tickers)
                rotated = tickers[offset:] + tickers[:offset]
                tickers_batch = rotated[:self._POLYGON_MAX_TICKERS]
            else:
                tickers_batch = tickers
            articles = self._fetch_polygon(tickers_batch, limit)

        # If primary provider returned nothing, try the other
        if not articles and len(providers) > 1:
            fallback = [p for p in providers if p != provider][0]
            print(f"[news] {provider} returned nothing, falling back to {fallback}")
            if fallback == "newsapi":
                articles = self._fetch_newsapi(tickers, limit)
            else:
                articles = self._fetch_polygon(tickers, limit)

        # Deduplicate by URL
        seen_urls: set[str] = set()
        unique: list[Article] = []
        for a in articles:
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
