"""Price data layer — yfinance quotes and fundamentals.

Free, no API key. Supplements news with real-time price/volume/fundamentals.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class TickerSnapshot:
    ticker: str = ""
    price: float = 0.0
    change_pct: float = 0.0
    volume: int = 0
    avg_volume_10d: int = 0
    pe_ratio: float | None = None
    market_cap: float | None = None
    beta: float | None = None
    fifty_two_week_high: float | None = None
    fifty_two_week_low: float | None = None
    analyst_target: float | None = None
    short_pct: float | None = None


def _sf(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def fetch_snapshots(tickers: list[str], max_tickers: int = 18) -> list[TickerSnapshot]:
    import yfinance as yf

    unique = list(dict.fromkeys(tickers))[:max_tickers]
    if not unique:
        return []

    # Batch download
    try:
        data = yf.download(
            unique,
            period="5d",
            interval="1d",
            progress=False,
            prepost=False,
            group_by="ticker",
        )
    except Exception:
        data = None

    results = []
    for ticker in unique:
        info = {}
        try:
            info = yf.Ticker(ticker).info or {}
        except Exception:
            pass

        price = _sf(info.get("regularMarketPrice") or info.get("currentPrice"))
        prev_close = _sf(info.get("regularMarketPreviousClose") or info.get("previousClose"))
        change_pct = ((price - prev_close) / prev_close * 100) if prev_close > 0 else 0.0

        results.append(TickerSnapshot(
            ticker=ticker,
            price=price,
            change_pct=round(change_pct, 2),
            volume=int(_sf(info.get("regularMarketVolume") or info.get("volume"))),
            avg_volume_10d=int(_sf(info.get("averageVolume10days") or info.get("averageVolume"))),
            pe_ratio=info.get("trailingPE") or info.get("forwardPE"),
            market_cap=info.get("marketCap"),
            beta=info.get("beta"),
            fifty_two_week_high=info.get("fiftyTwoWeekHigh"),
            fifty_two_week_low=info.get("fiftyTwoWeekLow"),
            analyst_target=info.get("targetMeanPrice"),
            short_pct=_sf(info.get("shortPercentOfFloat")) or None,
        ))

    return results


def format_for_context(snapshots: list[TickerSnapshot]) -> str:
    if not snapshots:
        return "No price data available."

    lines = [
        "## Market Data (yfinance)",
        "| Ticker | Price | Chg% | Vol (10d avg) | PE | Target | Beta |",
        "|--------|-------|------|---------------|-----|--------|------|",
    ]
    for s in snapshots:
        vol = f"{s.volume:,} ({s.avg_volume_10d:,})" if s.avg_volume_10d else f"{s.volume:,}"
        pe = f"{s.pe_ratio:.1f}" if s.pe_ratio else "—"
        target = f"${s.analyst_target:.0f}" if s.analyst_target else "—"
        beta = f"{s.beta:.1f}" if s.beta else "—"
        lines.append(
            f"| {s.ticker} | ${s.price:.2f} | {s.change_pct:+.1f}% "
            f"| {vol} | {pe} | {target} | {beta} |"
        )

    return "\n".join(lines)
