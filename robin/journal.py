"""Journal system — Markdown-based trade log, strategy, and agent memory.

All files live under journal/ and serve as both persistent storage and
LLM context that the agent reads every cycle.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


JOURNAL_DIR = Path("journal")
JOURNAL_FILE = JOURNAL_DIR / "journal.md"
TRADES_FILE = JOURNAL_DIR / "trades.md"
STRATEGY_FILE = JOURNAL_DIR / "strategy.md"
NOTES_FILE = JOURNAL_DIR / "notes.md"
WATCHLIST_FILE = JOURNAL_DIR / "watchlist.md"
RETRO_DIR = JOURNAL_DIR / "retro"
DIGEST_DIR = JOURNAL_DIR / "digests"
STRATEGY_HISTORY_DIR = JOURNAL_DIR / "strategy_history"
ARCHIVE_DIR = JOURNAL_DIR / "archive"


def _ensure_dirs() -> None:
    for d in [JOURNAL_DIR, RETRO_DIR, DIGEST_DIR, STRATEGY_HISTORY_DIR, ARCHIVE_DIR]:
        d.mkdir(parents=True, exist_ok=True)


def _ensure_file(path: Path, header: str = "") -> None:
    if not path.exists():
        _ensure_dirs()
        path.write_text(header + "\n")


# ---------------------------------------------------------------------------
# Journal (per-cycle agent log)
# ---------------------------------------------------------------------------

def append_journal_entry(
    ticker: str | None,
    action: str,
    reasoning: str,
    confidence: str = "",
    details: dict[str, Any] | None = None,
) -> None:
    """Append an entry to journal.md after an agent cycle."""
    _ensure_file(JOURNAL_FILE, "# Trading Journal\n")
    now = datetime.now().strftime("%Y-%m-%d %H:%M ET")
    header = f"## {now}"
    if ticker:
        header += f" | {ticker}"

    lines = [
        "",
        header,
        "",
        f"**Action**: {action}",
    ]
    if details:
        for k, v in details.items():
            lines.append(f"**{k}**: {v}")
    lines.append(f"**Reasoning**: {reasoning}")
    if confidence:
        lines.append(f"**Confidence**: {confidence}")
    lines.append("")
    lines.append("---")
    lines.append("")

    with open(JOURNAL_FILE, "a") as f:
        f.write("\n".join(lines))


# ---------------------------------------------------------------------------
# Trades log
# ---------------------------------------------------------------------------

def log_trade(
    ticker: str,
    side: str,
    quantity: float,
    price: float | None,
    strategy: str,
    reasoning: str,
    status: str = "executed",
) -> None:
    """Prepend a trade record to trades.md (newest first)."""
    _ensure_file(TRADES_FILE, "# Trade Log\n\n| Date | Ticker | Side | Qty | Price | Strategy | Status |\n|------|--------|------|-----|-------|----------|--------|\n")
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    price_str = f"${price:.2f}" if price else "market"

    row = f"| {now} | {ticker} | {side} | {quantity} | {price_str} | {strategy} | {status} |\n"
    detail = f"\n> **{now} {ticker} {side}**: {reasoning}\n\n"

    # Prepend new entry after the header (line 5) so newest appears first
    lines = TRADES_FILE.read_text().splitlines(keepends=True)
    # Split at the end of header (first empty line after table header)
    header_end = 0
    for i, line in enumerate(lines):
        if line.strip() == "" and i >= 4:
            header_end = i + 1
            break
    if header_end == 0:
        header_end = len(lines)

    body = "".join(lines[header_end:])
    header = "".join(lines[:header_end])
    TRADES_FILE.write_text(f"{header}{row}{detail}{body}")


# ---------------------------------------------------------------------------
# Strategy
# ---------------------------------------------------------------------------

def read_strategy() -> str:
    _ensure_file(STRATEGY_FILE, "# Trading Strategy\n")
    return STRATEGY_FILE.read_text()


def update_strategy(new_content: str) -> None:
    """Update strategy.md and save a versioned snapshot."""
    _ensure_dirs()
    # Version the old one
    if STRATEGY_FILE.exists():
        ts = datetime.now().strftime("%Y-%m-%d")
        dest = STRATEGY_HISTORY_DIR / f"strategy-{ts}.md"
        # Avoid overwriting same-day snapshots
        counter = 0
        while dest.exists():
            counter += 1
            dest = STRATEGY_HISTORY_DIR / f"strategy-{ts}-{counter}.md"
        shutil.copy2(STRATEGY_FILE, dest)
    STRATEGY_FILE.write_text(new_content)


# ---------------------------------------------------------------------------
# Notes (human ↔ agent dialogue)
# ---------------------------------------------------------------------------

def read_notes() -> str:
    _ensure_file(NOTES_FILE, "# Notes & Alignment\n")
    return NOTES_FILE.read_text()


def append_note(text: str, author: str = "human") -> None:
    """Append a note to notes.md."""
    _ensure_file(NOTES_FILE, "# Notes & Alignment\n")
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    prefix = "Agent" if author == "agent" else "You"
    entry = f"\n**{prefix}** ({now}): {text}\n"
    with open(NOTES_FILE, "a") as f:
        f.write(entry)


# ---------------------------------------------------------------------------
# Context builder (for LLM)
# ---------------------------------------------------------------------------

def build_journal_context(max_journal_lines: int = 100) -> str:
    """Build the memory context string from journal files for the LLM."""
    parts: list[str] = []

    # Strategy (always include full)
    parts.append(read_strategy())

    # Notes (always include full)
    parts.append(read_notes())

    # Recent journal entries (tail)
    if JOURNAL_FILE.exists():
        lines = JOURNAL_FILE.read_text().splitlines()
        recent = lines[-max_journal_lines:] if len(lines) > max_journal_lines else lines
        parts.append("# Recent Journal Entries\n\n" + "\n".join(recent))

    # Recent trades (last 20 lines)
    if TRADES_FILE.exists():
        lines = TRADES_FILE.read_text().splitlines()
        # Keep header (first 3 lines) + last 20 data lines
        if len(lines) > 23:
            parts.append("# Recent Trades\n\n" + "\n".join(lines[:3] + lines[-20:]))
        else:
            parts.append("# Recent Trades\n\n" + "\n".join(lines))

    return "\n\n---\n\n".join(parts)


# ---------------------------------------------------------------------------
# Watchlist
# ---------------------------------------------------------------------------

def read_watchlist() -> tuple[list[str], list[str]]:
    """Read watchlist.md and return (pinned, auto_discovered) tickers."""
    _ensure_file(WATCHLIST_FILE, "# Watchlist\n\n## Pinned Tickers\n\n## Auto-Discovered\n")
    content = WATCHLIST_FILE.read_text()

    pinned: list[str] = []
    auto: list[str] = []
    section = None

    for line in content.splitlines():
        stripped = line.strip()
        if "## Pinned" in stripped:
            section = "pinned"
            continue
        elif "## Auto-Discovered" in stripped:
            section = "auto"
            continue

        if stripped.startswith("- ") and section:
            ticker = stripped[2:].strip().split()[0].upper()
            if ticker and not ticker.startswith("<!--"):
                if section == "pinned":
                    pinned.append(ticker)
                else:
                    auto.append(ticker)

    return pinned, auto


def update_watchlist(pinned: list[str], auto_discovered: list[str]) -> None:
    """Rewrite watchlist.md with updated tickers."""
    _ensure_dirs()
    lines = ["# Watchlist\n", "\n## Pinned Tickers\n"]
    for t in pinned:
        lines.append(f"- {t}\n")
    lines.append("\n## Auto-Discovered\n")
    for t in auto_discovered:
        lines.append(f"- {t}\n")
    WATCHLIST_FILE.write_text("".join(lines))


# ---------------------------------------------------------------------------
# Retro / Digest files
# ---------------------------------------------------------------------------

def read_journal_range(weeks: int = 2) -> str:
    """Read journal + trades + archives for retrospective analysis.

    Includes the active journal.md plus archived daily files from the
    lookback period, giving retros access to the full history.
    """
    parts: list[str] = []

    # Include archived daily files within the lookback window
    if ARCHIVE_DIR.exists():
        cutoff = datetime.now() - timedelta(weeks=weeks)
        for archive_file in sorted(ARCHIVE_DIR.glob("*.md")):
            # Parse date from filename like "2026-06-21.md"
            try:
                file_date = datetime.strptime(archive_file.stem, "%Y-%m-%d")
                if file_date >= cutoff:
                    parts.append(archive_file.read_text())
            except ValueError:
                continue

    # Active journal (recent entries not yet archived)
    if JOURNAL_FILE.exists():
        parts.append(JOURNAL_FILE.read_text())
    if TRADES_FILE.exists():
        parts.append(TRADES_FILE.read_text())
    parts.append(read_strategy())
    parts.append(read_notes())
    return "\n\n---\n\n".join(parts)


def save_retro(date_str: str, content_en: str, content_zh: str) -> tuple[Path, Path]:
    """Save retrospective files (EN + ZH)."""
    _ensure_dirs()
    en_path = RETRO_DIR / f"retro-{date_str}.md"
    zh_path = RETRO_DIR / f"retro-{date_str}-zh.md"
    en_path.write_text(content_en)
    zh_path.write_text(content_zh)
    return en_path, zh_path


def save_digest(date_str: str, content_en: str, content_zh: str) -> tuple[Path, Path]:
    """Save daily digest files (EN + ZH)."""
    _ensure_dirs()
    en_path = DIGEST_DIR / f"digest-{date_str}.md"
    zh_path = DIGEST_DIR / f"digest-{date_str}-zh.md"
    en_path.write_text(content_en)
    zh_path.write_text(content_zh)
    return en_path, zh_path


# ---------------------------------------------------------------------------
# Journal compaction
# ---------------------------------------------------------------------------

COMPACT_PROMPT = """\
Summarize the following trading journal entries from a single day into a concise \
daily summary paragraph. Include: number of cycles run, any trades proposed/executed, \
key observations, and notable market conditions mentioned. Keep it under 200 words.

{entries}
"""


def compact_journal(date_str: str | None = None) -> bool:
    """Archive today's raw journal entries and replace with LLM summary.

    1. Moves raw entries to journal/archive/YYYY-MM-DD.md
    2. Generates a short LLM summary of the day
    3. Rewrites journal.md with only the summary (keeps header)

    Returns True if compaction happened, False if nothing to compact.
    """
    if not JOURNAL_FILE.exists():
        return False

    content = JOURNAL_FILE.read_text()
    lines = content.splitlines()

    # Need at least a header + some entries
    if len(lines) < 5:
        return False

    date_str = date_str or datetime.now().strftime("%Y-%m-%d")
    _ensure_dirs()

    # Archive raw entries
    archive_path = ARCHIVE_DIR / f"{date_str}.md"
    if archive_path.exists():
        # Append to existing archive (multiple compactions in a day)
        with open(archive_path, "a") as f:
            f.write("\n" + content)
    else:
        archive_path.write_text(content)

    # Generate summary using LLM (lazy import to avoid circular dep)
    from robin.llm import chat

    summary_text = chat(
        [{"role": "user", "content": COMPACT_PROMPT.format(entries=content)}],
        role="scan",  # use cheaper model for summarization
    )

    # Rewrite journal.md with just the header + today's summary
    JOURNAL_FILE.write_text(
        f"# Trading Journal\n\n"
        f"## Daily Summary — {date_str}\n\n"
        f"{summary_text}\n\n---\n\n"
    )

    print(f"[journal] Compacted {len(lines)} lines → archive/{date_str}.md")
    return True
