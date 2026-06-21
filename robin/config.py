"""Config loader — reads config.yaml + .env into typed Pydantic models."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# ---------------------------------------------------------------------------
# Sub-models
# ---------------------------------------------------------------------------

class LLMConfig(BaseModel):
    provider: Literal["openrouter", "anthropic", "openai"] = "openrouter"
    model: str = "anthropic/claude-opus-4-6"
    scan_model: str | None = None  # cheaper model for quick news scans


class RobinhoodConfig(BaseModel):
    mcp_url: str = "https://agent.robinhood.com/mcp/trading"


class TradingHoursConfig(BaseModel):
    start: str = "09:45"
    end: str = "15:45"
    timezone: str = "America/New_York"


class PollingConfig(BaseModel):
    interval_minutes: int = 15
    trading_hours: TradingHoursConfig = Field(default_factory=TradingHoursConfig)


class ExecutionConfig(BaseModel):
    mode: Literal["auto", "suggest", "dry_run"] = "auto"
    approval_threshold: float = 0.30  # fraction of balance


class RiskConfig(BaseModel):
    max_position_size: float = 0.30
    max_concentration: float = 0.40
    max_daily_loss: float = 0.12
    loss_cooldown_cycles: int = 1
    loss_cooldown_trigger: float = 0.05
    earnings_behavior: Literal["skip", "flag", "allow"] = "skip"
    market_regime_check: bool = True


class NewsConfig(BaseModel):
    provider: Literal["polygon", "newsapi"] = "polygon"
    max_articles_per_cycle: int = 5
    global_whitelist: list[str] = Field(default_factory=list)
    ticker_whitelist: dict[str, list[str]] = Field(default_factory=dict)


class EmailChannelConfig(BaseModel):
    enabled: bool = True
    provider: Literal["smtp"] = "smtp"
    host: str = "smtp.gmail.com"
    port: int = 587
    triggers: list[str] = Field(default_factory=lambda: [
        "daily_summary", "retro_report", "approval_request",
        "agent_halted", "model_swap", "deep_review",
    ])


class NotificationsConfig(BaseModel):
    channels: dict[str, EmailChannelConfig] = Field(
        default_factory=lambda: {"email": EmailChannelConfig()}
    )


class RetrospectiveConfig(BaseModel):
    enabled: bool = True
    schedule: str = "0 18 * * 0/2"
    lookback_weeks: int = 2
    auto_apply_strategy: bool = True
    triggers: list[str] = Field(default_factory=lambda: ["schedule", "model_swap", "manual"])


class I18nConfig(BaseModel):
    languages: list[str] = Field(default_factory=lambda: ["en", "zh"])
    email_format: Literal["combined", "separate"] = "combined"


class AppConfig(BaseModel):
    llm: LLMConfig = Field(default_factory=LLMConfig)
    robinhood: RobinhoodConfig = Field(default_factory=RobinhoodConfig)
    polling: PollingConfig = Field(default_factory=PollingConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    news: NewsConfig = Field(default_factory=NewsConfig)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    retrospective: RetrospectiveConfig = Field(default_factory=RetrospectiveConfig)
    i18n: I18nConfig = Field(default_factory=I18nConfig)


# ---------------------------------------------------------------------------
# Env vars (secrets never go in config.yaml)
# ---------------------------------------------------------------------------

class Secrets(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    openrouter_api_key: str = ""
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    robinhood_mcp_token: str = ""
    polygon_api_key: str = ""
    newsapi_api_key: str = ""
    email_user: str = ""
    email_app_password: str = ""
    email_to: str = ""


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------

_CONFIG_PATH = Path("config.yaml")
_config: AppConfig | None = None
_secrets: Secrets | None = None


def load_config(path: Path = _CONFIG_PATH) -> AppConfig:
    global _config
    if _config is None:
        raw = yaml.safe_load(path.read_text()) if path.exists() else {}
        _config = AppConfig.model_validate(raw or {})
    return _config


def reload_config(path: Path = _CONFIG_PATH) -> AppConfig:
    """Force reload — used when model swap is detected."""
    global _config
    _config = None
    return load_config(path)


def get_secrets() -> Secrets:
    global _secrets
    if _secrets is None:
        _secrets = Secrets()
    return _secrets


def get_config() -> AppConfig:
    return load_config()
