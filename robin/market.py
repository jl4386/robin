"""Market context helpers — regime detection and earnings calendar.

Provides signals that the agent and executor use for risk adjustments.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from polygon import RESTClient

from robin.config import Secrets, get_secrets


@dataclass
class MarketRegime:
    spy_price: float
    spy_ma50: float
    is_bullish: bool  # SPY above 50-day MA
    sizing_factor: float  # 1.0 in bull, 0.5-0.7 in bear


@dataclass
class EarningsInfo:
    ticker: str
    date: date
    is_today: bool
    is_tomorrow: bool


def get_market_regime(secrets: Secrets | None = None) -> MarketRegime:
    """Check if SPY is above/below its 50-day MA.

    Returns a MarketRegime with a sizing factor:
    - Bullish (above MA): sizing_factor = 1.0
    - Bearish (below MA): sizing_factor = 0.6
    """
    secrets = secrets or get_secrets()
    client = RESTClient(api_key=secrets.polygon_api_key)

    try:
        # Get SPY aggregates for last 60 trading days
        end_date = date.today()
        start_date = end_date - timedelta(days=90)  # ~60 trading days

        aggs = list(client.list_aggs(
            ticker="SPY",
            multiplier=1,
            timespan="day",
            from_=start_date.isoformat(),
            to=end_date.isoformat(),
            limit=60,
        ))

        if not aggs or len(aggs) < 50:
            return MarketRegime(0, 0, True, 1.0)  # default bullish if no data

        closes = [a.close for a in aggs if a.close]
        current_price = closes[-1]
        ma50 = sum(closes[-50:]) / 50

        is_bullish = current_price >= ma50
        sizing_factor = 1.0 if is_bullish else 0.6

        return MarketRegime(
            spy_price=current_price,
            spy_ma50=round(ma50, 2),
            is_bullish=is_bullish,
            sizing_factor=sizing_factor,
        )
    except Exception as e:
        print(f"[market] Failed to get regime data: {e}")
        return MarketRegime(0, 0, True, 1.0)


def check_earnings(
    tickers: list[str],
    secrets: Secrets | None = None,
) -> list[EarningsInfo]:
    """Check if any tickers have earnings today or tomorrow."""
    secrets = secrets or get_secrets()
    client = RESTClient(api_key=secrets.polygon_api_key)
    today = date.today()
    tomorrow = today + timedelta(days=1)

    results: list[EarningsInfo] = []
    for ticker in tickers:
        try:
            # Polygon ticker details / financials endpoint
            events = client.list_ticker_events(ticker)
            for event in events:
                if hasattr(event, "type") and "earnings" in str(event.type).lower():
                    event_date = getattr(event, "date", None)
                    if event_date:
                        if isinstance(event_date, str):
                            event_date = date.fromisoformat(event_date)
                        results.append(EarningsInfo(
                            ticker=ticker,
                            date=event_date,
                            is_today=event_date == today,
                            is_tomorrow=event_date == tomorrow,
                        ))
        except Exception:
            # Earnings calendar not available for this ticker — skip
            continue

    return results


def format_regime_for_context(regime: MarketRegime) -> str:
    """Format market regime as text for LLM context."""
    status = "BULLISH (above 50-day MA)" if regime.is_bullish else "BEARISH (below 50-day MA)"
    sizing = f"{regime.sizing_factor:.0%}"
    return (
        f"## Market Regime\n\n"
        f"SPY: ${regime.spy_price:.2f} | 50-day MA: ${regime.spy_ma50:.2f}\n"
        f"Regime: {status}\n"
        f"Position sizing adjustment: {sizing} of normal\n"
    )
