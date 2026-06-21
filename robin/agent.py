"""Agent reasoning loop.

Builds context from portfolio + news + journal memory + strategy,
sends to LLM, and parses structured trade proposals.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from robin.broker import Portfolio, RobinhoodMCP
from robin.config import AppConfig, get_config
from robin.journal import build_journal_context
from robin.llm import build_system_prompt, chat
from robin.news import Article, NewsClient


@dataclass
class TradeProposal:
    ticker: str
    side: str  # buy | sell
    quantity: float
    reasoning: str
    confidence: str  # low | medium | medium-high | high
    estimated_price: float = 0.0


@dataclass
class CycleResult:
    """Output of a single agent reasoning cycle."""
    proposals: list[TradeProposal] = field(default_factory=list)
    watchlist_adds: list[str] = field(default_factory=list)
    watchlist_removes: list[str] = field(default_factory=list)
    journal_entry: str = ""
    notes_reply: str = ""
    raw_response: str = ""


RESPONSE_FORMAT_INSTRUCTIONS = """
Respond in valid JSON with this exact structure:
{
  "proposals": [
    {
      "ticker": "AAPL",
      "side": "buy",
      "quantity": 2,
      "reasoning": "...",
      "confidence": "medium-high",
      "estimated_price": 213.40
    }
  ],
  "watchlist_adds": ["MSFT"],
  "watchlist_removes": [],
  "journal_entry": "Scanned 5 tickers. AAPL showing momentum bounce...",
  "notes_reply": ""
}

Rules:
- "proposals" can be empty if no trades are warranted this cycle
- "side" must be "buy" or "sell"
- "confidence" must be one of: low, medium, medium-high, high
- "journal_entry" should summarize your analysis this cycle (2-4 sentences)
- "notes_reply" should only be non-empty if the user left a question/comment in notes.md
- Always explain your reasoning in plain English for a beginner investor
- Be aggressive with suggestions and explanations — the user wants to learn
"""


def build_context(
    portfolio: Portfolio,
    news_text: str,
    journal_context: str,
    watchlist_tickers: list[str],
) -> str:
    """Assemble full context for the LLM."""
    # Portfolio summary
    pos_lines = []
    for p in portfolio.positions:
        pl_pct = f"{p.unrealized_pl_pct:+.1f}%"
        pos_lines.append(
            f"  - {p.ticker}: {p.quantity} shares @ ${p.avg_cost:.2f} "
            f"(now ${p.current_price:.2f}, {pl_pct})"
        )
    positions_str = "\n".join(pos_lines) if pos_lines else "  (no open positions)"

    portfolio_section = (
        f"## Current Portfolio\n\n"
        f"Equity: ${portfolio.equity:.2f}\n"
        f"Buying Power: ${portfolio.buying_power:.2f}\n"
        f"Positions:\n{positions_str}\n"
        f"Watchlist: {', '.join(watchlist_tickers) if watchlist_tickers else '(empty)'}"
    )

    return f"{portfolio_section}\n\n---\n\n{news_text}\n\n---\n\n{journal_context}"


def parse_response(raw: str) -> CycleResult:
    """Parse the LLM's JSON response into a CycleResult."""
    # Strip markdown code fences if present
    text = raw.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        # Remove first and last lines (code fences)
        lines = [l for l in lines if not l.strip().startswith("```")]
        text = "\n".join(lines)

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # Try to find JSON within the response
        start = text.find("{")
        end = text.rfind("}") + 1
        if start >= 0 and end > start:
            try:
                data = json.loads(text[start:end])
            except json.JSONDecodeError:
                return CycleResult(
                    journal_entry="Failed to parse agent response.",
                    raw_response=raw,
                )
        else:
            return CycleResult(
                journal_entry="Failed to parse agent response.",
                raw_response=raw,
            )

    proposals = []
    for p in data.get("proposals", []):
        proposals.append(TradeProposal(
            ticker=p["ticker"].upper(),
            side=p["side"].lower(),
            quantity=float(p["quantity"]),
            reasoning=p.get("reasoning", ""),
            confidence=p.get("confidence", "medium"),
            estimated_price=float(p.get("estimated_price", 0)),
        ))

    return CycleResult(
        proposals=proposals,
        watchlist_adds=[t.upper() for t in data.get("watchlist_adds", [])],
        watchlist_removes=[t.upper() for t in data.get("watchlist_removes", [])],
        journal_entry=data.get("journal_entry", ""),
        notes_reply=data.get("notes_reply", ""),
        raw_response=raw,
    )


async def run_reasoning_cycle(
    broker: RobinhoodMCP,
    news_client: NewsClient,
    cfg: AppConfig | None = None,
) -> CycleResult:
    """Execute one full reasoning cycle: gather data → reason → propose."""
    cfg = cfg or get_config()

    # 1. Gather portfolio state
    portfolio = await broker.get_portfolio()

    # 2. Read journal context (strategy, notes, recent history)
    journal_context = build_journal_context()

    # 3. Build watchlist from journal
    from robin.journal import read_watchlist
    pinned, auto = read_watchlist()
    all_tickers = list(set(pinned + auto))
    # Also include tickers from current positions
    for p in portfolio.positions:
        if p.ticker not in all_tickers:
            all_tickers.append(p.ticker)

    # 4. Fetch news for watchlist
    news_text = "No news available."
    if all_tickers:
        articles = news_client.fetch_news(all_tickers)
        news_text = news_client.format_for_context(articles)

    # 5. Build full context
    context = build_context(portfolio, news_text, journal_context, all_tickers)

    # 6. Call LLM
    system = build_system_prompt(cfg)
    messages = [
        {
            "role": "user",
            "content": (
                f"{context}\n\n---\n\n"
                "Based on the above portfolio, news, strategy, and notes, "
                "analyze the current situation and propose any trades or adjustments. "
                "If no action is warranted, explain why.\n\n"
                f"{RESPONSE_FORMAT_INSTRUCTIONS}"
            ),
        }
    ]

    raw = chat(messages, role="reasoning", cfg=cfg, system=system)

    # 7. Parse response
    result = parse_response(raw)
    return result
