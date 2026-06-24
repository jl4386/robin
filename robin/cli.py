"""CLI interface — Typer-based commands for controlling the Robin agent."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from robin.config import get_config, load_config, reload_config
from robin.executor import DailyState
from robin.journal import (
    JOURNAL_FILE,
    NOTES_FILE,
    STRATEGY_FILE,
    TRADES_FILE,
    append_note,
    read_strategy,
    read_watchlist,
    update_watchlist,
)

app = typer.Typer(
    name="robin",
    help="Robin — AI Trading Agent for Robinhood Agentic Trading",
    no_args_is_help=True,
)
console = Console()


# ---------------------------------------------------------------------------
# start / stop / status
# ---------------------------------------------------------------------------


@app.command()
def start(
    daemon: bool = typer.Option(False, "--daemon", "-d", help="Run in background as daemon"),
    log_file: str = typer.Option("robin.log", "--log", "-l", help="Log file path (daemon mode)"),
):
    """Start the polling loop (runs during market hours)."""
    cfg = load_config()

    if daemon:
        # Fork to background
        pid_file = Path(".robin_pid")
        if pid_file.exists():
            old_pid = int(pid_file.read_text().strip())
            try:
                os.kill(old_pid, 0)  # check if alive
                console.print(f"[red]Agent already running (PID {old_pid}). Use 'robin stop' first.[/red]")
                raise typer.Exit(1)
            except ProcessLookupError:
                pid_file.unlink()

        console.print(f"[bold green]Starting Robin agent (daemon)[/bold green]")
        console.print(f"  Mode: {cfg.execution.mode}")
        console.print(f"  Model: {cfg.llm.model}")
        console.print(f"  Log: {log_file}")

        # Spawn detached subprocess (-u = unbuffered stdout so logs appear immediately)
        log_fh = open(log_file, "a")
        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "robin.cli", "start"],
            stdout=log_fh,
            stderr=log_fh,
            start_new_session=True,
        )
        # Don't write the PID file here — the subprocess writes its own PID
        # at startup (foreground path). Writing it here races with the subprocess
        # check and causes it to see its own PID and exit as "already running".
        console.print(f"  PID: {proc.pid}")
        # Wait for child to write .robin_pid so status doesn't race
        import time as _time
        for _ in range(50):  # up to 5s
            if pid_file.exists():
                break
            _time.sleep(0.1)
        if pid_file.exists():
            console.print(f"[green]Agent running in background.[/green]")
        else:
            console.print(f"[yellow]Agent started (PID {proc.pid}), PID file pending...[/yellow]")
        console.print(f"  Use 'robin status' to check, 'robin stop' to stop.")
        console.print(f"  Use 'tail -f {log_file}' to watch logs.")
        return

    # Foreground mode — check for existing instance first
    pid_file = Path(".robin_pid")
    if pid_file.exists():
        try:
            old_pid = int(pid_file.read_text().strip())
            os.kill(old_pid, 0)
            console.print(f"[red]Agent already running (PID {old_pid}). Use 'robin stop' first.[/red]")
            raise typer.Exit(1)
        except ProcessLookupError:
            pid_file.unlink()

    from robin.scheduler import Scheduler

    # Emit DEBUG logs to stdout so they land in the daemon log file
    logging.basicConfig(level=logging.DEBUG, stream=sys.stdout, format="%(message)s")

    # Write PID for stop command
    pid_file.write_text(str(os.getpid()))

    console.print(f"[bold green]Starting Robin agent[/bold green]")
    console.print(f"  Mode: {cfg.execution.mode}")
    console.print(f"  Model: {cfg.llm.model}")
    console.print(f"  Poll interval: {cfg.polling.interval_minutes}m")
    console.print(f"  Daily loss limit: {cfg.risk.max_daily_loss * 100:.0f}%")

    try:
        while True:
            cfg = get_config()
            scheduler = Scheduler(cfg=cfg)
            asyncio.run(scheduler.run())
            if scheduler.stopped_intentionally:
                break
            # Unexpected exit — restart so market open is never missed
            print("[daemon] Scheduler exited unexpectedly, restarting in 10s...")
            time.sleep(10)
    finally:
        pid_file = Path(".robin_pid")
        if pid_file.exists():
            pid_file.unlink()


@app.command()
def auth():
    """Authenticate with Robinhood (opens browser for OAuth login)."""
    from robin.broker import RobinhoodMCP

    cfg = load_config()
    broker = RobinhoodMCP(cfg=cfg)

    console.print("[bold]Connecting to Robinhood...[/bold]")
    console.print("Your browser should open for authorization.\n")

    try:
        asyncio.run(broker.connect())
        portfolio = asyncio.run(broker.get_portfolio())
        console.print(f"[bold green]Connected successfully![/bold green]")
        console.print(f"  Equity: ${portfolio.equity:,.2f}")
        console.print(f"  Buying Power: ${portfolio.buying_power:,.2f}")
        console.print(f"  Positions: {len(portfolio.positions)}")
        console.print(f"\nToken saved. Future runs will reuse this session.")
    except BaseException as e:
        # Unwrap TaskGroup / ExceptionGroup to show the real error
        cause = e
        while hasattr(cause, 'exceptions') and cause.exceptions:
            cause = cause.exceptions[0]
        console.print(f"[red]Connection failed: {cause}[/red]")
        import traceback
        traceback.print_exception(type(cause), cause, cause.__traceback__)
        raise typer.Exit(1)


@app.command("test-email")
def test_email():
    """Send a test email with instructions on how to interact with Robin."""
    from robin.email import EmailSender

    cfg = load_config()
    sender = EmailSender(cfg=cfg)

    if not sender.enabled:
        console.print("[red]Email not configured. Set EMAIL_USER, EMAIL_APP_PASSWORD, EMAIL_TO in .env[/red]")
        raise typer.Exit(1)

    subject = "[Robin] Test Email — Setup Confirmed"
    body = """Robin Trading Agent — Email Setup Confirmed
============================================

Your email notifications are working. Here's how Robin will communicate with you:

NOTIFICATIONS YOU'LL RECEIVE
-----------------------------

1. Daily Summary (after market close)
   - Today's trades, P&L, and portfolio snapshot

2. Trade Approval Requests
   - Sent when a trade exceeds 30% of your account balance
   - Reply YES to approve, NO to reject
   - Robin checks for your reply on the next poll cycle (within 15 min)

3. Agent Halted
   - Sent if the daily loss limit (12%) is hit
   - Agent auto-switches to dry_run mode until next trading day

4. Retrospective Reports (bi-weekly)
   - Deep review of all trades, patterns, and lessons learned
   - Includes both English and Chinese versions

5. Model Swap
   - Sent when you change the LLM model in config
   - A baseline review is triggered automatically

HOW TO REPLY TO APPROVAL EMAILS
---------------------------------

When Robin asks for trade approval:

  Subject: [Robin] Approval: BUY 5 AAPL

Just reply with:
  YES  — to approve the trade
  NO   — to reject it

Robin checks your inbox every 15 minutes during market hours.

CLI QUICK REFERENCE
--------------------

  robin start              Start the agent (polls during market hours)
  robin start --daemon     Run in background
  robin stop               Stop the agent
  robin status             Current positions and P&L
  robin journal            View recent journal entries
  robin journal "AAPL"     Search journal for a ticker
  robin note "your text"   Leave a note for the agent
  robin mode set suggest   Require approval for every trade
  robin mode set auto      Auto-execute within safety limits
  robin mode set dry_run   Simulate only, no real trades
  robin retro              Run a deep review manually
  robin strategy show      View current strategy
  robin strategy review    Ask the agent to review strategy

Happy trading!
— Robin
"""

    zh_body = """
============================================
Robin 交易代理 — 邮件设置确认
============================================

邮件通知已配置成功。以下是 Robin 与你沟通的方式：

你会收到的通知
--------------

1. 每日摘要（收盘后）— 当天交易、盈亏和持仓快照
2. 交易审批请求 — 当交易超过账户余额的30%时发送，回复 YES 或 NO
3. 代理暂停通知 — 当日亏损达到12%限制时发送
4. 双周复盘报告 — 包含英文和中文版本
5. 模型切换通知 — 当你更换 LLM 模型时发送

如何回复审批邮件
-----------------

收到审批请求时，直接回复：
  YES — 批准交易
  NO  — 拒绝交易

Robin 在交易时段每15分钟检查一次收件箱。
"""

    combined = body + "\n" + zh_body
    ok = sender._send(subject, combined)

    if ok:
        console.print("[bold green]Test email sent successfully![/bold green]")
        console.print(f"  Check your inbox at: {cfg.notifications.channels['email'].host}")
    else:
        console.print("[red]Failed to send test email. Check your .env credentials.[/red]")
        raise typer.Exit(1)


@app.command()
def stop():
    """Stop the running agent (sends SIGTERM to background process)."""
    pid_file = Path(".robin_pid")
    if pid_file.exists():
        pid = int(pid_file.read_text().strip())
        try:
            os.kill(pid, 15)  # SIGTERM
            console.print(f"[yellow]Sent stop signal to PID {pid}[/yellow]")
            pid_file.unlink()
        except ProcessLookupError:
            console.print("[red]Agent not running (stale PID file removed)[/red]")
            pid_file.unlink()
    else:
        console.print("[yellow]No running agent found. Use Ctrl+C if running in foreground.[/yellow]")


def _agent_process_status() -> tuple[bool, str]:
    """Check if agent is running. Returns (is_running, mode_label)."""
    pid_file = Path(".robin_pid")
    if not pid_file.exists():
        return False, ""
    try:
        pid = int(pid_file.read_text().strip())
        os.kill(pid, 0)  # 0 = just check existence
        # If our own PID matches, it's foreground; otherwise daemon
        mode_label = "foreground" if pid == os.getpid() else "daemon"
        return True, f"running (pid={pid}, {mode_label})"
    except (ProcessLookupError, ValueError):
        return False, ""


@app.command()
def status():
    """Show agent status: running state, P&L, and recent journal entries."""
    cfg = load_config()
    state = DailyState.load()

    # Agent process status
    is_running, run_label = _agent_process_status()
    run_display = f"[green]{run_label}[/green]" if is_running else "[yellow]stopped[/yellow]"

    table = Table(title="Robin Agent Status")
    table.add_column("Setting", style="cyan")
    table.add_column("Value", style="white")

    table.add_row("Agent", run_display)
    table.add_row("Mode", cfg.execution.mode)
    table.add_row("Model", cfg.llm.model)
    table.add_row("Date", state.date or "(not started)")
    table.add_row("Starting Equity", f"${state.starting_equity:,.2f}" if state.starting_equity else "—")
    table.add_row(
        "Today's P&L",
        f"${state.realized_pl:+,.2f}" if state.date else "—",
    )
    table.add_row("Trades Today", str(state.trades_count))
    table.add_row("Halted", "[red]YES[/red]" if state.halted else "no")
    table.add_row("Cooldown", f"{state.cooldown_remaining} cycles" if state.cooldown_remaining else "none")
    table.add_row("Approval Threshold", f"{cfg.execution.approval_threshold * 100:.0f}%")
    table.add_row("Max Daily Loss", f"{cfg.risk.max_daily_loss * 100:.0f}%")

    console.print(table)

    # Watchlist
    pinned, auto = read_watchlist()
    if pinned or auto:
        console.print(f"\n[bold]Watchlist[/bold]: pinned={pinned}, auto={auto}")

    # Last 2 journal entries
    if JOURNAL_FILE.exists():
        content = JOURNAL_FILE.read_text()
        # Split on entry separators and grab last 2 blocks
        blocks = [b.strip() for b in content.split("---") if b.strip() and not b.strip().startswith("#")]
        if blocks:
            console.print("\n[bold]Recent Journal[/bold]")
            for block in blocks[-2:]:
                console.print(f"[dim]---[/dim]\n{block}")


# ---------------------------------------------------------------------------
# journal
# ---------------------------------------------------------------------------


@app.command()
def journal(
    search: str = typer.Argument(None, help="Search term to filter journal entries"),
    lines: int = typer.Option(30, "--lines", "-n", help="Number of lines to show"),
):
    """View recent journal entries, optionally filtered by search term."""
    if not JOURNAL_FILE.exists():
        console.print("[yellow]No journal entries yet.[/yellow]")
        return

    content = JOURNAL_FILE.read_text()
    if search:
        matching = []
        current_block: list[str] = []
        for line in content.splitlines():
            if line.startswith("## "):
                if current_block and any(search.lower() in l.lower() for l in current_block):
                    matching.extend(current_block)
                current_block = [line]
            else:
                current_block.append(line)
        # Check last block
        if current_block and any(search.lower() in l.lower() for l in current_block):
            matching.extend(current_block)

        if matching:
            console.print("\n".join(matching[-lines:]))
        else:
            console.print(f"[yellow]No journal entries matching '{search}'[/yellow]")
    else:
        all_lines = content.splitlines()
        console.print("\n".join(all_lines[-lines:]))


# ---------------------------------------------------------------------------
# strategy
# ---------------------------------------------------------------------------

strategy_app = typer.Typer(help="Manage trading strategy")
app.add_typer(strategy_app, name="strategy")


@strategy_app.command("show")
def strategy_show():
    """Show current strategy."""
    console.print(read_strategy())


@strategy_app.command("edit")
def strategy_edit():
    """Open strategy.md in $EDITOR."""
    editor = os.environ.get("EDITOR", "vim")
    subprocess.run([editor, str(STRATEGY_FILE)])


@strategy_app.command("review")
def strategy_review():
    """Ask the LLM to review and suggest strategy improvements."""
    from robin.llm import build_system_prompt, chat

    cfg = load_config()
    strategy = read_strategy()
    state = DailyState.load()

    console.print("[bold]Asking agent to review strategy...[/bold]\n")

    messages = [
        {
            "role": "user",
            "content": (
                f"Here is my current trading strategy:\n\n{strategy}\n\n"
                "Please review it and suggest specific improvements. "
                "Explain each suggestion in plain English. "
                "Consider risk management, diversification, and whether "
                "the rules are clear enough for automated execution."
            ),
        }
    ]
    response = chat(messages, role="reasoning", cfg=cfg, system=build_system_prompt(cfg))
    console.print(response)


@strategy_app.command("apply")
def strategy_apply(
    retro_file: str = typer.Argument(..., help="Path to retro file with approved suggestions"),
):
    """Apply approved suggestions from a retrospective file."""
    from robin.journal import update_strategy
    from robin.llm import chat

    cfg = load_config()
    retro_content = Path(retro_file).read_text()
    current_strategy = read_strategy()

    messages = [
        {
            "role": "user",
            "content": (
                f"Current strategy:\n{current_strategy}\n\n"
                f"Retrospective with suggestions:\n{retro_content}\n\n"
                "Apply ALL suggestions from the retrospective to the strategy. "
                "Return the complete updated strategy.md content."
            ),
        }
    ]
    new_strategy = chat(messages, role="reasoning", cfg=cfg)
    update_strategy(new_strategy)
    console.print("[green]Strategy updated. Previous version saved to strategy_history/.[/green]")


# ---------------------------------------------------------------------------
# snap
# ---------------------------------------------------------------------------


@app.command()
def snap():
    """Show current equity, buying power, and all holdings."""
    from robin.broker import RobinhoodMCP

    cfg = load_config()
    broker = RobinhoodMCP(cfg=cfg)

    async def _fetch():
        return await broker.get_portfolio()

    portfolio = asyncio.run(_fetch())

    table = Table(title="Portfolio Snapshot")
    table.add_column("", style="cyan")
    table.add_column("", style="white", justify="right")

    table.add_row("Equity", f"${portfolio.equity:,.2f}")
    table.add_row("Buying Power", f"${portfolio.buying_power:,.2f}")

    if portfolio.positions:
        table.add_section()
        for pos in sorted(portfolio.positions, key=lambda p: p.market_value, reverse=True):
            table.add_row(pos.ticker, f"${pos.market_value:,.2f}")

    console.print(table)


# ---------------------------------------------------------------------------
# note
# ---------------------------------------------------------------------------


@app.command()
def note(text: str = typer.Argument(..., help="Note text to add")):
    """Add a quick note to notes.md."""
    append_note(text, author="human")
    console.print(f"[green]Note added.[/green]")


# ---------------------------------------------------------------------------
# mode
# ---------------------------------------------------------------------------

mode_app = typer.Typer(help="Get or set execution mode")
app.add_typer(mode_app, name="mode")


@mode_app.command("show")
def mode_show():
    """Show current execution mode."""
    cfg = load_config()
    console.print(f"Current mode: [bold]{cfg.execution.mode}[/bold]")


@mode_app.command("set")
def mode_set(
    new_mode: str = typer.Argument(..., help="auto, suggest, or dry_run"),
):
    """Change execution mode."""
    import yaml

    valid = ("auto", "suggest", "dry_run")
    if new_mode not in valid:
        console.print(f"[red]Invalid mode. Choose from: {', '.join(valid)}[/red]")
        raise typer.Exit(1)

    config_path = Path("config.yaml")
    raw = yaml.safe_load(config_path.read_text())
    raw.setdefault("execution", {})["mode"] = new_mode
    config_path.write_text(yaml.dump(raw, default_flow_style=False, sort_keys=False))
    reload_config()
    console.print(f"[green]Mode set to: {new_mode}[/green]")


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------


@app.command("config")
def config_set(
    key: str = typer.Argument(..., help="Dot-separated config key (e.g., risk.max_daily_loss)"),
    value: str = typer.Argument(..., help="New value"),
):
    """Update a config value."""
    import yaml

    config_path = Path("config.yaml")
    raw = yaml.safe_load(config_path.read_text())

    # Navigate dot-separated key
    parts = key.split(".")
    target = raw
    for part in parts[:-1]:
        target = target.setdefault(part, {})

    # Try to parse value as number/bool
    try:
        parsed = float(value)
        if parsed == int(parsed):
            parsed = int(parsed)
        target[parts[-1]] = parsed
    except ValueError:
        if value.lower() in ("true", "false"):
            target[parts[-1]] = value.lower() == "true"
        else:
            target[parts[-1]] = value

    config_path.write_text(yaml.dump(raw, default_flow_style=False, sort_keys=False))
    reload_config()
    console.print(f"[green]{key} = {value}[/green]")


# ---------------------------------------------------------------------------
# trade (one-off manual instruction)
# ---------------------------------------------------------------------------


@app.command()
def trade(instruction: str = typer.Argument(..., help='e.g., "buy 3 AAPL"')):
    """Send a one-off trade instruction to the agent."""
    from robin.llm import build_system_prompt, chat

    cfg = load_config()
    console.print(f"[bold]Processing: {instruction}[/bold]\n")

    messages = [
        {
            "role": "user",
            "content": (
                f"The user wants to execute this trade: {instruction}\n\n"
                "Parse this into a trade proposal and respond with JSON:\n"
                '{"ticker": "...", "side": "buy|sell", "quantity": N, '
                '"reasoning": "manual user request"}\n'
                "If the instruction is unclear, explain what you need."
            ),
        }
    ]
    response = chat(messages, role="reasoning", cfg=cfg, system=build_system_prompt(cfg))
    console.print(response)
    console.print("\n[yellow]Note: This is a preview. Actual execution coming in a future update.[/yellow]")


# ---------------------------------------------------------------------------
# retro
# ---------------------------------------------------------------------------


@app.command()
def compact():
    """Compact today's journal entries into a summary + archive."""
    from robin.journal import compact_journal

    console.print("[bold]Compacting journal...[/bold]")
    if compact_journal():
        console.print("[green]Journal compacted. Raw entries archived to journal/archive/[/green]")
    else:
        console.print("[yellow]Nothing to compact.[/yellow]")


@app.command()
def retro(
    weeks: int = typer.Option(2, "--weeks", "-w", help="Lookback period in weeks"),
):
    """Run a deep retrospective review."""
    console.print(f"[bold]Running retrospective (lookback: {weeks} weeks)...[/bold]\n")

    from robin.retro import run_retrospective

    asyncio.run(run_retrospective(trigger="manual", lookback_weeks=weeks))
    console.print("[green]Retrospective complete. Check journal/retro/[/green]")


if __name__ == "__main__":
    app()
