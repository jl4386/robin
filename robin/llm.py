"""Multi-provider LLM client.

Supports OpenRouter, Anthropic, and OpenAI.
Both OpenRouter and OpenAI use the openai-compatible client.
Anthropic uses the native SDK.
"""

from __future__ import annotations

from typing import Literal

import anthropic
from openai import OpenAI

from robin.config import AppConfig, Secrets, get_config, get_secrets


ModelRole = Literal["reasoning", "scan"]


def _openai_client(base_url: str, api_key: str) -> OpenAI:
    return OpenAI(base_url=base_url, api_key=api_key)


def _get_model(cfg: AppConfig, role: ModelRole) -> str:
    if role == "scan" and cfg.llm.scan_model:
        return cfg.llm.scan_model
    return cfg.llm.model


def chat(
    messages: list[dict],
    role: ModelRole = "reasoning",
    cfg: AppConfig | None = None,
    secrets: Secrets | None = None,
    system: str | None = None,
) -> str:
    """Send messages to the configured LLM and return the text response."""
    cfg = cfg or get_config()
    secrets = secrets or get_secrets()
    model = _get_model(cfg, role)

    if cfg.llm.provider == "anthropic":
        client = anthropic.Anthropic(api_key=secrets.anthropic_api_key)
        kwargs: dict = dict(model=model, max_tokens=4096, messages=messages)
        if system:
            kwargs["system"] = system
        response = client.messages.create(**kwargs)
        return response.content[0].text

    # OpenRouter or OpenAI — both use openai-compatible API
    if cfg.llm.provider == "openrouter":
        client = _openai_client(
            base_url="https://openrouter.ai/api/v1",
            api_key=secrets.openrouter_api_key,
        )
    else:  # openai
        client = _openai_client(
            base_url="https://api.openai.com/v1",
            api_key=secrets.openai_api_key,
        )

    all_messages = messages
    if system:
        all_messages = [{"role": "system", "content": system}] + messages

    response = client.chat.completions.create(
        model=model,
        messages=all_messages,
        max_tokens=4096,
    )
    return response.choices[0].message.content or ""


def build_system_prompt(cfg: AppConfig | None = None) -> str:
    cfg = cfg or get_config()
    return (
        "You are Robin, a personal AI trading agent. "
        "You help a beginner investor manage a small high-risk allocation on Robinhood. "
        "Always explain your reasoning in plain English — never assume financial expertise. "
        "Be proactive: suggest strategy improvements, flag risks, and explain every trade decision in detail. "
        "When uncertain, say so explicitly rather than projecting false confidence. "
        f"Current execution mode: {cfg.execution.mode}. "
        f"Max daily loss limit: {cfg.risk.max_daily_loss * 100:.0f}% of account balance."
    )
