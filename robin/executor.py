"""Execution engine & safety controls.

Evaluates trade proposals against risk rules, requests approval
when needed, and executes via Robinhood MCP.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from robin.agent import TradeProposal
from robin.broker import Portfolio, RobinhoodMCP
from robin.config import AppConfig, get_config
from robin.journal import append_journal_entry, log_trade


STATE_FILE = Path(".robin_state.json")


@dataclass
class DailyState:
    """Tracks daily P&L and cooldown across cycles."""
    date: str = ""
    realized_pl: float = 0.0
    starting_equity: float = 0.0
    trades_count: int = 0
    cooldown_remaining: int = 0
    halted: bool = False

    def reset_if_new_day(self, equity: float) -> None:
        today = date.today().isoformat()
        if self.date != today:
            self.date = today
            self.realized_pl = 0.0
            self.starting_equity = equity
            self.trades_count = 0
            self.cooldown_remaining = 0
            self.halted = False

    def save(self) -> None:
        STATE_FILE.write_text(json.dumps(self.__dict__, indent=2))

    @classmethod
    def load(cls) -> DailyState:
        if STATE_FILE.exists():
            data = json.loads(STATE_FILE.read_text())
            return cls(**data)
        return cls()


@dataclass
class ExecutionDecision:
    proposal: TradeProposal
    action: Literal["execute", "approve", "reject", "skip"]
    reason: str


@dataclass
class ExecutionResult:
    proposal: TradeProposal
    executed: bool
    order_id: str = ""
    price: float | None = None
    rejection_reason: str = ""


class Executor:
    def __init__(
        self,
        broker: RobinhoodMCP,
        cfg: AppConfig | None = None,
    ):
        self._broker = broker
        self._cfg = cfg or get_config()
        self._state = DailyState.load()

    @property
    def state(self) -> DailyState:
        return self._state

    def evaluate(self, proposal: TradeProposal, portfolio: Portfolio) -> ExecutionDecision:
        """Evaluate a proposal against all safety rules. Returns decision."""
        cfg = self._cfg
        risk = cfg.risk
        mode = cfg.execution.mode

        # --- dry_run mode ---
        if mode == "dry_run":
            return ExecutionDecision(proposal, "skip", "dry_run")

        # --- daily halt check ---
        if self._state.halted:
            return ExecutionDecision(proposal, "reject", "agent halted — daily loss limit hit")

        # --- cooldown check ---
        if self._state.cooldown_remaining > 0:
            return ExecutionDecision(
                proposal, "skip",
                f"cooldown active ({self._state.cooldown_remaining} cycles remaining)"
            )

        balance = portfolio.equity
        trade_value = proposal.quantity * (proposal.estimated_price or 0)

        # --- max position size ---
        if trade_value > balance * risk.max_position_size and proposal.side == "buy":
            return ExecutionDecision(
                proposal, "reject",
                f"trade value ${trade_value:.0f} exceeds max position size "
                f"({risk.max_position_size * 100:.0f}% of ${balance:.0f})"
            )

        # --- max concentration ---
        if proposal.side == "buy":
            existing_value = 0.0
            for p in portfolio.positions:
                if p.ticker == proposal.ticker:
                    existing_value = p.market_value
            total_exposure = existing_value + trade_value
            if total_exposure > balance * risk.max_concentration:
                return ExecutionDecision(
                    proposal, "reject",
                    f"total {proposal.ticker} exposure ${total_exposure:.0f} would exceed "
                    f"concentration limit ({risk.max_concentration * 100:.0f}% of ${balance:.0f})"
                )

        # --- daily loss limit ---
        if self._state.starting_equity > 0:
            daily_loss_pct = abs(self._state.realized_pl) / self._state.starting_equity
            if self._state.realized_pl < 0 and daily_loss_pct >= risk.max_daily_loss:
                self._state.halted = True
                self._state.save()
                return ExecutionDecision(
                    proposal, "reject",
                    f"daily loss limit hit: {daily_loss_pct * 100:.1f}% "
                    f"(limit: {risk.max_daily_loss * 100:.0f}%)"
                )

        # --- suggest mode: always require approval ---
        if mode == "suggest":
            return ExecutionDecision(proposal, "approve", "suggest mode — approval required")

        # --- auto mode: check approval threshold ---
        if mode == "auto":
            if balance > 0 and trade_value / balance > cfg.execution.approval_threshold:
                return ExecutionDecision(
                    proposal, "approve",
                    f"trade is {trade_value / balance * 100:.0f}% of balance "
                    f"(threshold: {cfg.execution.approval_threshold * 100:.0f}%)"
                )
            return ExecutionDecision(proposal, "execute", "within auto-execution limits")

        return ExecutionDecision(proposal, "reject", f"unknown mode: {mode}")

    async def execute(
        self,
        proposal: TradeProposal,
        portfolio: Portfolio,
    ) -> ExecutionResult:
        """Execute a single trade proposal after evaluation."""
        decision = self.evaluate(proposal, portfolio)

        if decision.action == "reject":
            log_trade(
                ticker=proposal.ticker,
                side=proposal.side,
                quantity=proposal.quantity,
                price=proposal.estimated_price,
                strategy="agent",
                reasoning=f"REJECTED: {decision.reason}. Agent reasoning: {proposal.reasoning}",
                status="rejected",
            )
            return ExecutionResult(proposal, False, rejection_reason=decision.reason)

        if decision.action == "skip":
            status = "dry_run" if decision.reason == "dry_run" else "skipped"
            log_trade(
                ticker=proposal.ticker,
                side=proposal.side,
                quantity=proposal.quantity,
                price=proposal.estimated_price,
                strategy="agent",
                reasoning=proposal.reasoning,
                status=status,
            )
            return ExecutionResult(proposal, False, rejection_reason=decision.reason)

        if decision.action == "approve":
            # In a real system this would wait for email/CLI approval.
            # For now, log it as pending approval.
            log_trade(
                ticker=proposal.ticker,
                side=proposal.side,
                quantity=proposal.quantity,
                price=proposal.estimated_price,
                strategy="agent",
                reasoning=f"PENDING APPROVAL ({decision.reason}): {proposal.reasoning}",
                status="pending_approval",
            )
            return ExecutionResult(proposal, False, rejection_reason=f"awaiting approval: {decision.reason}")

        # --- execute ---
        try:
            order = await self._broker.place_order(
                ticker=proposal.ticker,
                side=proposal.side,
                quantity=proposal.quantity,
            )
            log_trade(
                ticker=proposal.ticker,
                side=proposal.side,
                quantity=proposal.quantity,
                price=order.price,
                strategy="agent",
                reasoning=proposal.reasoning,
                status="executed",
            )
            self._state.trades_count += 1
            self._state.save()
            return ExecutionResult(
                proposal, True,
                order_id=order.id,
                price=order.price,
            )
        except Exception as e:
            log_trade(
                ticker=proposal.ticker,
                side=proposal.side,
                quantity=proposal.quantity,
                price=proposal.estimated_price,
                strategy="agent",
                reasoning=f"EXECUTION ERROR: {e}. {proposal.reasoning}",
                status="error",
            )
            return ExecutionResult(proposal, False, rejection_reason=str(e))

    def record_trade_pl(self, pl: float) -> None:
        """Record realized P&L from a completed trade for daily tracking."""
        self._state.realized_pl += pl
        cfg = self._cfg.risk

        # Check for cooldown trigger
        if self._state.starting_equity > 0:
            loss_pct = abs(pl) / self._state.starting_equity
            if pl < 0 and loss_pct >= cfg.loss_cooldown_trigger:
                self._state.cooldown_remaining = cfg.loss_cooldown_cycles

        self._state.save()

    def tick_cooldown(self) -> None:
        """Decrement cooldown counter at the start of each cycle."""
        if self._state.cooldown_remaining > 0:
            self._state.cooldown_remaining -= 1
            self._state.save()

    def init_day(self, equity: float) -> None:
        """Initialize or reset daily state."""
        self._state.reset_if_new_day(equity)
        self._state.save()
