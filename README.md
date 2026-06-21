# Robin — AI Trading Agent

Personal AI trading agent that connects to Robinhood Agentic Trading via MCP.
Polls during US market hours, executes trades within configurable safety limits,
and maintains a Markdown journal that doubles as agent memory.

## Features

- Multi-provider LLM (OpenRouter, Anthropic, OpenAI)
- Robinhood Agentic Trading via MCP
- Auto/suggest/dry_run execution modes
- Percentage-based safety controls (daily loss limit, position sizing)
- Markdown journal (trade log, strategy, human↔agent notes)
- News layer with domain whitelist (Polygon.io)
- Bi-weekly retrospective with bilingual output (EN + ZH)
- Email notifications via SMTP

## Setup

```bash
cp .env.example .env
# fill in your API keys

uv sync
uv run robin --help
```

## Quick Start

```bash
robin start        # begin polling during market hours
robin status       # current positions and today's P&L
robin journal      # tail recent journal entries
robin mode set suggest   # require approval for every trade
```

## File Structure

```
config.yaml              # all settings
journal/
  journal.md             # per-cycle agent log
  trades.md              # executed/proposed trade log
  strategy.md            # active strategy (human + LLM co-authored)
  notes.md               # human↔agent async dialogue
  watchlist.md           # pinned + auto-discovered tickers
  retro/                 # bi-weekly retrospective reports
  digests/               # daily end-of-day summaries
  strategy_history/      # versioned strategy snapshots
```
