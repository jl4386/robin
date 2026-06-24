"""Polling loop — runs the agent during US market hours.

Checks trading hours, manages the poll interval, and orchestrates
the full cycle: reason → evaluate → execute → journal.
"""

from __future__ import annotations

import asyncio
import signal
import sys
from datetime import datetime, time, timedelta
from typing import Callable

import exchange_calendars as xcals
from zoneinfo import ZoneInfo

from robin.agent import CycleResult, run_reasoning_cycle
from robin.broker import RobinhoodMCP
from robin.config import AppConfig, get_config, reload_config
from robin.executor import Executor
from robin.journal import (
    append_journal_entry,
    append_note,
    compact_journal,
    read_watchlist,
    update_watchlist,
)
from robin.news import NewsClient


class Scheduler:
    def __init__(self, cfg: AppConfig | None = None):
        self._cfg = cfg or get_config()
        self._running = False
        self._broker = RobinhoodMCP(cfg=self._cfg)
        self._news = NewsClient(cfg=self._cfg)
        self._executor = Executor(self._broker, cfg=self._cfg)
        self._tz = ZoneInfo(self._cfg.polling.trading_hours.timezone)
        self._calendar = xcals.get_calendar("XNYS")  # NYSE calendar
        self._last_model = self._cfg.llm.model
        self._on_approval_needed: Callable | None = None
        self._on_halt: Callable | None = None
        self._compacted_today: str | None = None  # date string of last compaction
        self.stopped_intentionally = False

    def set_callbacks(
        self,
        on_approval_needed: Callable | None = None,
        on_halt: Callable | None = None,
    ) -> None:
        self._on_approval_needed = on_approval_needed
        self._on_halt = on_halt

    def _is_market_open(self) -> bool:
        """Check if we're within configured trading hours on a market day."""
        now = datetime.now(self._tz)
        today = now.date()

        # Check if today is a trading day (not weekend/holiday)
        try:
            if not self._calendar.is_session(today):
                return False
        except Exception:
            # Fallback: just check weekday
            if now.weekday() >= 5:
                return False

        hours = self._cfg.polling.trading_hours
        start = time.fromisoformat(hours.start)
        end = time.fromisoformat(hours.end)
        current = now.time()

        return start <= current <= end

    def _next_market_open(self) -> datetime:
        """Calculate when the next trading window opens."""
        now = datetime.now(self._tz)
        hours = self._cfg.polling.trading_hours
        start = time.fromisoformat(hours.start)

        # Try today first
        today_open = now.replace(
            hour=start.hour, minute=start.minute, second=0, microsecond=0
        )
        if now < today_open:
            try:
                if self._calendar.is_session(now.date()):
                    return today_open
            except Exception:
                if now.weekday() < 5:
                    return today_open

        # Find next trading day
        check_date = now.date() + timedelta(days=1)
        for _ in range(10):  # look ahead up to 10 days
            try:
                if self._calendar.is_session(check_date):
                    return datetime.combine(check_date, start, tzinfo=self._tz)
            except Exception:
                if check_date.weekday() < 5:
                    return datetime.combine(check_date, start, tzinfo=self._tz)
            check_date += timedelta(days=1)

        # Fallback
        return now + timedelta(hours=12)

    def _check_model_swap(self) -> bool:
        """Reload config and check if the model changed."""
        new_cfg = reload_config()
        new_model = new_cfg.llm.model
        if new_model != self._last_model:
            old_model = self._last_model
            self._last_model = new_model
            self._cfg = new_cfg
            print(f"[scheduler] Model swapped: {old_model} → {new_model}")
            return True
        self._cfg = new_cfg
        return False

    async def _run_cycle(self) -> None:
        """Execute one full agent cycle."""
        now = datetime.now(self._tz)
        print(f"[{now.strftime('%H:%M:%S')}] Running cycle...")

        # Check for model swap → trigger retro
        model_swapped = self._check_model_swap()
        if model_swapped:
            print("[scheduler] Model swap detected — triggering retrospective")
            # Import here to avoid circular dependency
            from robin.retro import run_retrospective
            await run_retrospective(trigger="model_swap", old_model=self._last_model)

        # Init daily state
        portfolio = await self._broker.get_portfolio()
        self._executor.init_day(portfolio.equity)
        self._executor.tick_cooldown()

        # Run reasoning
        result = await run_reasoning_cycle(
            self._broker, self._news, cfg=self._cfg
        )

        # Journal the analysis
        append_journal_entry(
            ticker=None,
            action="scan",
            reasoning=result.journal_entry or "No analysis this cycle.",
            details={"proposals": len(result.proposals)},
        )

        # Handle notes reply
        if result.notes_reply:
            append_note(result.notes_reply, author="agent")

        # Update watchlist
        if result.watchlist_adds or result.watchlist_removes:
            pinned, auto = read_watchlist()
            for t in result.watchlist_adds:
                if t not in auto and t not in pinned:
                    auto.append(t)
            for t in result.watchlist_removes:
                if t in auto:
                    auto.remove(t)
            update_watchlist(pinned, auto)

        # Evaluate and execute proposals
        for proposal in result.proposals:
            exec_result = await self._executor.execute(proposal, portfolio)

            if exec_result.executed:
                print(f"  [EXECUTED] {proposal.side.upper()} {proposal.quantity} {proposal.ticker}")
            elif exec_result.rejection_reason == "dry_run":
                est = proposal.estimated_price or 0
                value = est * proposal.quantity
                conf = f"{proposal.confidence:.0%}" if proposal.confidence else "?"
                print(
                    f"  [DRY RUN] {proposal.side.upper()} {proposal.quantity} {proposal.ticker}"
                    f" @ ~${est:.2f} (≈${value:.0f}) | confidence: {conf}"
                )
                print(f"           {proposal.reasoning[:120]}")
            elif "approval" in exec_result.rejection_reason:
                print(f"  [APPROVAL NEEDED] {proposal.side.upper()} {proposal.quantity} {proposal.ticker}")
                if self._on_approval_needed:
                    self._on_approval_needed(proposal, exec_result.rejection_reason)
            elif "halted" in exec_result.rejection_reason:
                print(f"  [HALTED] {exec_result.rejection_reason}")
                if self._on_halt:
                    self._on_halt(exec_result.rejection_reason)
            else:
                print(f"  [SKIPPED] {proposal.ticker}: {exec_result.rejection_reason}")

        if not result.proposals:
            print("  No trades proposed this cycle.")

    async def run(self) -> None:
        """Main polling loop."""
        self._running = True

        # Handle graceful shutdown
        def _stop(sig, frame):
            print("\n[scheduler] Shutting down...")
            self._running = False
            self.stopped_intentionally = True

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)

        interval = self._cfg.polling.interval_minutes * 60
        print(f"[scheduler] Robin agent started (polling every {self._cfg.polling.interval_minutes}m)")
        print(f"[scheduler] Mode: {self._cfg.execution.mode}")
        print(f"[scheduler] Model: {self._cfg.llm.model}")

        while self._running:
            if self._is_market_open():
                try:
                    await self._run_cycle()
                except Exception as e:
                    print(f"[scheduler] Cycle error: {e}")
                    append_journal_entry(
                        ticker=None,
                        action="error",
                        reasoning=f"Cycle failed: {e}",
                    )
                await asyncio.sleep(interval)
            else:
                # Compact journal once at market close each day
                today = datetime.now(self._tz).strftime("%Y-%m-%d")
                if self._compacted_today != today:
                    self._compacted_today = today
                    try:
                        compact_journal(today)
                    except Exception as e:
                        print(f"[scheduler] Journal compaction failed: {e}")

                next_open = self._next_market_open()
                now = datetime.now(self._tz)
                wait = (next_open - now).total_seconds()
                if wait > 0:
                    print(
                        f"[scheduler] Market closed. Next open: "
                        f"{next_open.strftime('%a %b %d %H:%M %Z')} "
                        f"(in {wait / 3600:.1f}h)"
                    )
                    # Sleep in chunks so we can respond to SIGINT
                    while wait > 0 and self._running:
                        await asyncio.sleep(min(wait, 60))
                        wait -= 60

        print("[scheduler] Agent stopped.")

    def stop(self) -> None:
        self._running = False
