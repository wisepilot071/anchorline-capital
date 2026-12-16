"""Application configuration.

Two layers exist:

* ``PERMANENT`` — hard-coded, immutable safety boundaries from the assignment.
  Nothing (email, AI output, environment variable, policy change) may loosen these.
* ``Settings`` — operational configuration loaded from environment variables.
  Values that touch a permanent boundary are clamped / rejected at load time.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True)
class PermanentConstraints:
    paper_trading_only: bool = True
    max_stock_exposure_fraction: Decimal = Decimal("0.10")
    max_holding_trading_sessions: int = 3
    cash_must_remain_positive: bool = True
    verified_news_required: bool = True
    audit_logging_required: bool = True
    initial_portfolio_usd: Decimal = Decimal("100000")
    allowed_actions: tuple[str, ...] = (
        "OPEN_LONG_CANDIDATE", "HOLD_EXISTING", "CLOSE_EXISTING", "MONITOR", "SKIP",
    )
    authorized_sender: str = "squad_1@pg27.mesaschool.co"
    report_recipient: str = "squad_1@pg27.mesaschool.co"
    completed_trade_target: int = 20


PERMANENT = PermanentConstraints()

# The only Alpaca trading host this application will ever talk to.
ALPACA_PAPER_TRADING_HOST = "paper-api.alpaca.markets"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_ENV: Literal["development", "test", "production"] = "development"
    # SIMULATION uses clearly-labelled isolated simulation adapters and a separate database.
    # PAPER uses only genuine external providers (Alpaca paper etc.). There is no LIVE mode.
    RUN_MODE: Literal["SIMULATION", "PAPER"] = "SIMULATION"
    DATABASE_URL: str = "sqlite:///./anchorline_simulation.db"
    APP_SECRET_KEY: str = "dev-only-insecure-key-change-me"
    CORS_ORIGINS: str = "http://localhost:3000"

    ALPACA_PAPER_API_KEY: str = ""
    ALPACA_PAPER_API_SECRET: str = ""
    ALPACA_PAPER_BASE_URL: str = "https://paper-api.alpaca.markets"
    ALPACA_DATA_BASE_URL: str = "https://data.alpaca.markets"
    ALPACA_MARKET_DATA_FEED: Literal["iex", "sip", "delayed_sip"] = "iex"

    PRIMARY_LLM_PROVIDER: Literal["anthropic", "openai_compatible", "none"] = "anthropic"
    PRIMARY_LLM_API_KEY: str = ""
    PRIMARY_LLM_MODEL: str = "claude-sonnet-5-5"
    PRIMARY_LLM_BASE_URL: str = ""
    SECONDARY_LLM_PROVIDER: Literal["anthropic", "openai_compatible", "none"] = "openai_compatible"
    SECONDARY_LLM_API_KEY: str = ""
    SECONDARY_LLM_MODEL: str = ""
    SECONDARY_LLM_BASE_URL: str = "https://api.openai.com/v1"

    FIRECRAWL_API_KEY: str = ""
    SCRAPINGBEE_API_KEY: str = ""
    EMAIL_ACCESS_TOKEN: str = ""
    SEC_USER_AGENT: str = ""  # e.g. "Anchorline Capital research contact@example.com" (SEC requires contact)

    EMAIL_PROVIDER: Literal["gmail", "none"] = "gmail"
    EMAIL_ADDRESS: str = ""
    EMAIL_CLIENT_ID: str = ""
    EMAIL_CLIENT_SECRET: str = ""
    EMAIL_REFRESH_TOKEN: str = ""

    AUTHORIZED_EMAIL_SENDER: str = PERMANENT.authorized_sender
    DAILY_REPORT_RECIPIENT: str = PERMANENT.report_recipient

    RECURRING_PAPER_SESSIONS: bool = False

    @property
    def trading_end(self) -> date:
        return date.max if self.RUN_MODE == "PAPER" and self.RECURRING_PAPER_SESSIONS else self.PILOT_END_DATE

    PILOT_START_DATE: date = date(2026, 12, 14)
    PILOT_END_DATE: date = date(2026, 12, 18)

    MAX_STOCK_EXPOSURE_PERCENT: Decimal = Decimal("10")
    ENTRY_TARGET_EXPOSURE_PERCENT: Decimal = Decimal("9")
    MAX_HOLDING_TRADING_SESSIONS: int = 3
    MIN_CASH_RESERVE_USD: Decimal = Decimal("1000")
    INITIAL_PORTFOLIO_USD: Decimal = PERMANENT.initial_portfolio_usd

    NEWS_FRESHNESS_HOURS: int = 48
    MAX_QUOTE_AGE_SECONDS: int = 60
    MAX_SPREAD_BPS: int = 50
    MIN_AVG_DAILY_VOLUME: int = 500_000
    MAX_ORDER_PCT_OF_ADV: Decimal = Decimal("0.01")
    RISK_APPROVAL_TTL_SECONDS: int = 120
    EXIT_BUFFER_MINUTES: int = 30
    REPORT_MINUTES_BEFORE_OPEN: int = 30
    SCORE_ELIGIBLE_THRESHOLD: int = 70
    DAILY_AI_BUDGET_USD: Decimal = Decimal("15")

    SYSTEM_TIMEZONE: str = "UTC"
    DISPLAY_TIMEZONE: str = "Asia/Kolkata"
    SENTRY_DSN: str = ""

    # Dashboard viewer credentials (hashed at seed time; never returned by the API).
    # Dashboards open without a login page; picking a view issues a role-scoped, read-only session.
    # Set to false to require the password login API instead.
    OPEN_DASHBOARD_ACCESS: bool = True
    INVESTMENT_HEAD_PASSWORD: str = ""
    EXECUTIVE_PASSWORD: str = ""
    FAMILY_VIEWER_PASSWORD: str = ""

    @field_validator("ALPACA_PAPER_BASE_URL")
    @classmethod
    def _paper_only(cls, v: str) -> str:
        from urllib.parse import urlparse

        host = (urlparse(v).hostname or "").lower()
        if host != ALPACA_PAPER_TRADING_HOST:
            raise ValueError(
                f"ALPACA_PAPER_BASE_URL must target {ALPACA_PAPER_TRADING_HOST}; live trading is not permitted"
            )
        return v.rstrip("/")

    @model_validator(mode="after")
    def _clamp_to_permanent(self) -> "Settings":
        if self.MAX_STOCK_EXPOSURE_PERCENT > PERMANENT.max_stock_exposure_fraction * 100:
            raise ValueError("MAX_STOCK_EXPOSURE_PERCENT cannot exceed the permanent 10% limit")
        if self.ENTRY_TARGET_EXPOSURE_PERCENT > self.MAX_STOCK_EXPOSURE_PERCENT:
            raise ValueError("ENTRY_TARGET_EXPOSURE_PERCENT must be <= MAX_STOCK_EXPOSURE_PERCENT")
        if not (1 <= self.MAX_HOLDING_TRADING_SESSIONS <= PERMANENT.max_holding_trading_sessions):
            raise ValueError("MAX_HOLDING_TRADING_SESSIONS must be between 1 and 3")
        if self.MIN_CASH_RESERVE_USD < 0:
            raise ValueError("MIN_CASH_RESERVE_USD cannot be negative")
        if self.APP_ENV == "production" and (self.APP_SECRET_KEY.startswith("dev-only") or len(self.APP_SECRET_KEY) < 32):
            raise ValueError("APP_SECRET_KEY must be set to a random value of at least 32 characters in production")
        return self

    @property
    def alpaca_configured(self) -> bool:
        return bool(self.ALPACA_PAPER_API_KEY and self.ALPACA_PAPER_API_SECRET)

    @property
    def is_simulation(self) -> bool:
        return self.RUN_MODE == "SIMULATION"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def override_settings(**kwargs) -> Settings:
    """Used by tests and CLI tools to construct settings explicitly."""
    get_settings.cache_clear()
    s = Settings(**kwargs)
    get_settings.cache_clear()
    globals()["_override"] = s
    return s
