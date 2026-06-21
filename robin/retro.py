"""Retrospective engine.

Generates deep review reports triggered by schedule, model swap, or manual CLI.
Produces bilingual (EN + ZH) markdown files and auto-applies strategy updates.
"""

from __future__ import annotations

from datetime import datetime

from robin.config import AppConfig, get_config
from robin.email import EmailSender
from robin.journal import (
    read_journal_range,
    read_strategy,
    save_retro,
    update_strategy,
)
from robin.llm import chat


RETRO_PROMPT_EN = """\
You are Robin, an AI trading agent conducting a deep retrospective review.

Below is the complete trading journal, trade log, strategy, and human notes
for the review period. Analyze everything and produce a structured retrospective.

{context}

---

Write a retrospective report in Markdown with these sections:

# Retrospective: {date_range}

## Summary
- Total trades, wins, losses, win rate
- Net P&L (dollar and percentage)
- Strategy adherence assessment

## What Worked
- Best trades with explanation of why they succeeded
- Effective signals or patterns

## What Didn't Work
- Worst trades with honest analysis of what went wrong
- Pattern in mistakes (if any)

## Patterns & Lessons
- Numbered list of actionable insights
- Data-driven observations (win rates by signal type, time of day, etc.)

## Strategy Updates
Write the COMPLETE updated strategy.md content that incorporates lessons learned.
Include all original rules plus new/modified rules based on this review.
Wrap the updated strategy in a code block tagged ```strategy ... ```

## Next Period Focus
- What to watch for in the coming weeks
- Suggested adjustments based on market conditions

Be specific, honest, and use plain English. The user is a beginner investor.
If the agent made mistakes, own them clearly.
"""

RETRO_PROMPT_ZH = """\
你是 Robin，一个 AI 交易代理，正在进行深度复盘。

以下是审查期间的完整交易日志、交易记录、策略和用户备注。
分析所有内容并生成结构化的复盘报告。

{context}

---

用中文撰写复盘报告（Markdown 格式），包含以下部分：

# 深度复盘：{date_range}

## 摘要
- 总交易数、胜/负、胜率
- 净盈亏（美元和百分比）
- 策略执行情况评估

## 本期亮点
- 最佳交易及成功原因分析
- 有效的信号或模式

## 需要改进
- 最差交易及诚实的失误分析
- 错误模式（如有）

## 经验教训
- 编号的可操作洞察列表
- 数据驱动的观察

## 下期关注
- 未来几周需要关注的事项
- 基于市场状况的建议调整

请具体、诚实，使用通俗易懂的中文。用户是投资新手。
使用恰当的中文金融术语（止损、多头、回撤等）。
"""


async def run_retrospective(
    trigger: str = "manual",
    lookback_weeks: int | None = None,
    old_model: str = "",
    cfg: AppConfig | None = None,
) -> tuple[str, str]:
    """Run a deep retrospective review.

    Returns (en_path, zh_path) of the saved retro files.
    """
    cfg = cfg or get_config()
    lookback = lookback_weeks or cfg.retrospective.lookback_weeks

    # Build context
    context = read_journal_range(weeks=lookback)
    today = datetime.now().strftime("%Y-%m-%d")
    date_range = f"past {lookback} weeks ending {today}"

    # Add trigger-specific context
    trigger_note = ""
    if trigger == "model_swap":
        trigger_note = (
            f"\n\n**Trigger**: Model swap detected. Previous model: {old_model}. "
            f"New model: {cfg.llm.model}. "
            "This review establishes a baseline for comparing model performance.\n"
        )

    full_context = context + trigger_note

    # Generate English report
    print("[retro] Generating English report...")
    en_prompt = RETRO_PROMPT_EN.format(context=full_context, date_range=date_range)
    en_report = chat(
        [{"role": "user", "content": en_prompt}],
        role="reasoning",
        cfg=cfg,
    )

    # Generate Chinese report
    print("[retro] Generating Chinese report...")
    zh_prompt = RETRO_PROMPT_ZH.format(context=full_context, date_range=date_range)
    zh_report = chat(
        [{"role": "user", "content": zh_prompt}],
        role="reasoning",
        cfg=cfg,
    )

    # Save retro files
    en_path, zh_path = save_retro(today, en_report, zh_report)
    print(f"[retro] Saved: {en_path}, {zh_path}")

    # Auto-apply strategy if enabled
    if cfg.retrospective.auto_apply_strategy:
        _auto_apply_strategy(en_report, cfg)

    # Send email
    sender = EmailSender(cfg=cfg)
    if trigger == "model_swap":
        sender.send_model_swap(old_model, cfg.llm.model)
    sender.send_retro_report(en_report, zh_report)

    return str(en_path), str(zh_path)


def _auto_apply_strategy(report: str, cfg: AppConfig) -> None:
    """Extract and apply strategy updates from the retro report."""
    # Look for strategy block in the report
    if "```strategy" not in report:
        print("[retro] No strategy update block found in report.")
        return

    # Extract strategy content between ```strategy and ```
    start = report.index("```strategy") + len("```strategy")
    end = report.index("```", start)
    new_strategy = report[start:end].strip()

    if not new_strategy:
        print("[retro] Empty strategy block — skipping update.")
        return

    current = read_strategy()
    if new_strategy == current:
        print("[retro] Strategy unchanged.")
        return

    update_strategy(new_strategy)
    print("[retro] Strategy auto-updated from retrospective. Previous version saved to strategy_history/.")
