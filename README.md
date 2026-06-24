# Robin — AI Trading Agent

Personal AI trading agent that connects to Robinhood Agentic Trading via MCP.
Polls every 5 minutes during US market hours, reasons about your portfolio using
an LLM, executes trades within configurable safety limits, and maintains a
Markdown journal as its memory.

---

## Features

- **Multi-provider LLM** — OpenRouter (default), Anthropic, OpenAI
- **Robinhood Agentic Trading** via MCP with OAuth 2.1
- **Auto / suggest / dry_run** execution modes
- **Percentage-based risk controls** — daily loss limit, position sizing, concentration
- **News** from Polygon.io + NewsAPI, curated to 7 financial journalism sources (no PR wires)
- **Real-time price data** via yfinance — price, change%, PE, analyst targets, Beta, volume, short interest
- **Trade execution safety** — detects phantom "executed" status when orders actually fail (insufficient funds, etc.)
- **Markdown journal** — trade log, strategy, human↔agent notes, watchlist
- **Bi-weekly retrospective** — deep review with bilingual output (EN + ZH), auto-applies strategy updates
- **Email notifications** — trade approvals, daily summaries, retro reports via Gmail SMTP

---

## Setup

### 1. Clone and install dependencies

```bash
git clone <your-repo>
cd robin
uv sync
```

### 2. Configure secrets

```bash
cp .env.example .env
```

Edit `.env` and fill in:

| Key | Where to get it |
|-----|----------------|
| `OPENROUTER_API_KEY` | openrouter.ai → Keys |
| `ROBINHOOD_MCP_TOKEN` | Robinhood app → Settings → Agentic Trading |
| `POLYGON_API_KEY` | polygon.io → Dashboard |
| `NEWSAPI_API_KEY` | newsapi.org → Dashboard |
| `EMAIL_USER` | Your Gmail address |
| `EMAIL_APP_PASSWORD` | Google Account → Security → App Passwords (16 chars, no spaces) |
| `EMAIL_TO` | Where to send notifications |

### 3. Authenticate with Robinhood

```bash
robin auth
```

This opens your browser for OAuth login. Tokens are saved to `.robin_tokens.json` and reused automatically.

### 4. Install as a global command

```bash
uv tool install --editable .
```

Now `robin` works from anywhere. Always run it from the project directory so it finds `config.yaml` and `journal/`.

---

## Daily Usage

### Start / stop

```bash
robin start               # run in foreground (Ctrl+C to stop)
robin start --daemon      # run in background
robin stop                # stop the background agent
robin status              # current mode, P&L, positions
```

### Check what the agent is doing

```bash
robin journal             # last 30 lines of the agent log
robin journal "AAPL"      # filter entries mentioning AAPL
robin journal -n 50       # show last 50 lines
```

### Talk to the agent

Leave notes in `journal/notes.md` — the agent reads them every cycle and replies.

```bash
robin note "NVDA position feels too large, consider trimming"
robin note "I want to try more small-cap plays this week"
robin note "avoid trades on Fridays for now"
```

The agent will acknowledge your note and factor it into the next cycle.

### Change execution mode

```bash
robin mode show               # see current mode
robin mode set auto           # auto-execute within safety limits (default)
robin mode set suggest        # propose trades but require your approval for all
robin mode set dry_run        # simulate only, no real trades
```

---

## Strategy

Your trading strategy lives in `journal/strategy.md`. It's plain English — write
what you want the agent to do, how aggressive to be, what to avoid.

```bash
robin strategy show           # view current strategy
robin strategy edit           # open in $EDITOR
robin strategy review         # ask the LLM to suggest improvements
```

**Tips:**
- Keep it high-level — goals, philosophy, risk appetite
- Don't over-specify rules; let the agent reason freely within your intent
- The retrospective will refine the strategy automatically over time

---

## Risk Controls

All limits are set in `config.yaml` as percentages of your actual balance (fetched live from Robinhood):

```yaml
risk:
  max_position_size: 0.30      # max 30% of balance in one stock
  max_concentration: 0.40      # max 40% of balance in any position
  max_daily_loss: 0.12         # halt trading if down 12% on the day
  loss_cooldown_cycles: 1      # cycles to skip after hitting loss trigger
  loss_cooldown_trigger: 0.05  # trigger cooldown if down 5% in a cycle

execution:
  approval_threshold: 0.30     # ask you before trades larger than 30% of balance
```

When the daily loss limit is hit, the agent switches to `dry_run` automatically
and sends you an email. It resets the next trading day.

---

## Email Notifications

You'll receive emails for:

| Trigger | What it means |
|---------|--------------|
| `approval_request` | A trade exceeds 30% of balance — reply **YES** or **NO** |
| `daily_summary` | End-of-day recap of trades and P&L |
| `agent_halted` | Daily loss limit hit, agent paused |
| `retro_report` | Bi-weekly deep review (EN + ZH) |
| `model_swap` | You changed the LLM — baseline review triggered |

Reply to approval emails with just `YES` or `NO`. Robin checks your inbox on every poll cycle.

---

## Retrospective

A deep review runs automatically every two weeks (and on model swaps or manually).
It analyzes all trades, identifies patterns, and updates the strategy.

```bash
robin retro               # run manually
robin retro --weeks 4     # look back 4 weeks
```

Reports are saved to `journal/retro/` in both English and Chinese.

---

## Journal Files

```
journal/
  journal.md          # per-cycle agent log (compacted daily)
  trades.md           # every trade proposed or executed
  strategy.md         # active strategy — edit this to guide the agent
  notes.md            # your dialogue with the agent
  watchlist.md        # pinned tickers + auto-discovered by the agent
  archive/            # daily compressed journal archives
  retro/              # retrospective reports
  digests/            # daily summaries
  strategy_history/   # versioned strategy snapshots (auto-saved before changes)
```

---

## Configuration Reference

Edit `config.yaml` directly, or use the CLI:

```bash
robin config llm.model "anthropic/claude-opus-4-6"
robin config polling.interval_minutes 10
robin config risk.max_daily_loss 0.15
```

Key settings:

```yaml
llm:
  provider: openrouter          # openrouter | anthropic | openai
  model: deepseek/deepseek-v4-pro
  scan_model:                   # optional cheaper model for news scans

polling:
  interval_minutes: 5
  trading_hours:
    start: "09:45"
    end: "15:45"
    timezone: America/New_York

news:
  global_whitelist:             # 7 curated financial journalism sources — no PR wires
    - reuters.com
    - bloomberg.com
    - wsj.com
    - seekingalpha.com
    - fool.com
    - marketwatch.com
    - finance.yahoo.com
```

---

## Troubleshooting

**Agent not connecting to Robinhood**
```bash
robin auth    # re-authenticate
```

**Trades not executing**
- Check `robin status` — agent may be halted or in dry_run mode
- Check `robin journal` for rejection reasons

**No news articles**
- Polygon free tier: 5 requests/min — don't test rapidly
- Check your whitelist in `config.yaml` — may be filtering all sources
- NewsAPI is the fallback provider; both have rate limits on free tiers

**Trades showing as executed but not reflected in portfolio**
- The agent now detects phantom "executed" status from the MCP layer — if a trade fails (insufficient funds, etc.), it will be logged as failed rather than appearing to succeed
- Check `robin journal` for RuntimeError messages from place_order

**Email not sending**
- Use a Gmail App Password (16 chars, no spaces, no hyphens)
- Run `robin test-email` to verify setup
